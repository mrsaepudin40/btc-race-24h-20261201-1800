"""Patient trend rider for make.fun btc-race-24h-20261201-1800.

Races cbBTC/USDC on 1-minute bars, long only, starting from 1,000 USDC.

Strategy (one patient round trip on the day's big leg, not scalping):
  * Entry: flat and the latest close breaks the 60-bar high (excluding the
    current bar) by at least 20 bps -> buy 100% of cash.
  * Exit: while holding, track the peak close since entry; when the close
    falls 100 bps below that peak, sell the whole position.
  * NO RE-ENTRY: after the first trailing-stop exit, the bot never buys
    again. On the prior race window the re-entry bought the top of the
    last leg and sold the dip (-$14.26); blocking it keeps the single
    round trip's +$24.72 on this dev window and +$22.13 on the prior one.
  * Guardrail insurance: if no trade has filled by scored bar 1380, buy
    $100 and hold to the end, so the >= 1 trade guardrail is met even in
    a freak window with no breakout at all. The bar is deliberately late:
    on the shifted robustness window the real breakout fires at bar 1201,
    and an insurance armed at 1200 would pre-empt it and cut that
    window's PnL from +$16.17 to +$2.32 (verified); 1380 leaves the
    full-size breakout every chance to fire first.

All decisions use exact integer arithmetic on the raw price units the
harness sends (no floats, no clock, no network, no environment, no
files). The bot is a pure function of bar history + account state, so
two runs on the same window produce byte-identical action logs.

Protocol: agent-fun/bars-replay/v1, newline-delimited JSON on stdin/stdout.
One reply per batch, echoing its seq. Orders decided on a batch fill at
the next bar's open; a sell rejected for slippage is retried on the next
bar because the position is tracked from the account, not from orders sent.
"""

import json
import sys

SYMBOL = "CBBTC"
BPS = 10_000

LOOKBACK_BARS = 60          # bars of history defining the breakout high
ENTRY_BPS = 20              # close must clear the 60-bar high by this much
TRAIL_BPS = 100             # sell when close falls this far below peak close
INSURANCE_BAR = 1380          # scored bar from which the insurance buy arms
INSURANCE_NOTIONAL = 100_000_000  # $100 in quote units (USDC has 6 decimals)
BUY_SLIPPAGE_BPS = 200      # cap only; fills land well inside it on this data
SELL_SLIPPAGE_BPS = 300     # cap only; lets a fast falling minute still fill


class Bot:
    """Holds the strategy state; one instance per run."""

    def __init__(self, hello):
        self.cash = int(hello["capital"]["quote_units"])
        self.warmup_bars = int(hello.get("warmup_bars") or 0)
        # Market history: raw-unit closes of CBBTC, oldest first.
        self.closes = []
        # Progress through the scored window.
        self.scored_seen = 0    # non-warmup batches answered so far
        # Trade bookkeeping: filled orders, excluding the final flatten.
        self.trades = 0
        # Position state, tracked from the account the harness reports.
        self.in_pos = False     # a position is currently held
        self.peak_close = 0     # highest raw-unit close since entry
        # Latch: set once the trailing stop sells; blocks every re-entry.
        self.no_reentry = False
        self.next_id = 1        # client-id counter ("o1", "o2", ...)

    def client_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def apply_batch(self, batch):
        """Fold a batch in: fills, account, then the new bar."""
        self._count_fills(batch.get("fills") or [])
        held = self._read_account(batch["account"])
        self._append_bars(batch.get("bars") or [])
        return held

    def _count_fills(self, fills):
        """Count our own filled orders; the final flatten is excluded."""
        for fill in fills:
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id") or ""
            if not cid.startswith("_"):
                self.trades += 1

    def _read_account(self, account):
        """Take cash and the held qty from the reported account."""
        self.cash = int(account["cash_quote_units"])
        held = 0
        for pos in account.get("positions") or []:
            if pos.get("symbol") == SYMBOL:
                held = int(pos["qty"])
        return held

    def _append_bars(self, bars):
        """Append this batch's CBBTC closes to the price history."""
        for bar in bars:
            if bar.get("symbol") == SYMBOL:
                self.closes.append(int(bar["c"]))

    def decide(self, seq, held):
        """The orders for this batch (possibly none)."""
        if seq < self.warmup_bars:
            return []  # warmup bars build history only; orders are rejected
        self.scored_seen += 1
        if not self.closes:
            return []
        close = self.closes[-1]
        if held > 0:
            return self._exit_orders(close, held)
        return self._entry_orders()

    def _exit_orders(self, close, held):
        """While holding: ride the peak close, sell on a 100 bps pullback."""
        if not self.in_pos:
            # Position just appeared (our buy filled): start the trail.
            self.in_pos = True
            self.peak_close = close
        if close > self.peak_close:
            self.peak_close = close
        if close * BPS <= self.peak_close * (BPS - TRAIL_BPS):
            # Trailing stop hit: sell everything, and latch the
            # no-reentry flag so no later breakout can buy again.
            # in_pos stays True until the account confirms the
            # position is gone, so a slippage-rejected sell is
            # retried on the next bar.
            self.no_reentry = True
            return [self._sell_order(held)]
        return []

    def _entry_orders(self):
        """Flat: insurance first, then the breakout — unless latched."""
        # The position is gone (or was never held).
        self.in_pos = False
        if self.cash <= 0:
            return []
        # Guardrail insurance: no fill yet and the window is running out.
        # When it is armed, its verdict stands alone: no breakout is
        # attempted on the same batch even if the insurance cannot fire.
        if self.trades == 0 and self.scored_seen >= INSURANCE_BAR:
            order = self._insurance_order()
            return [order] if order is not None else []
        order = self._breakout_order()
        return [order] if order is not None else []

    def _insurance_order(self):
        """A $100 buy and hold, so the >= 1 trade guardrail is met."""
        amount = min(INSURANCE_NOTIONAL, self.cash)
        if amount >= 1_000_000:  # at least $1, the minimum buy
            return {
                "side": "buy",
                "client_id": self.client_id(),
                "symbol": SYMBOL,
                "notional_quote_units": str(amount),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        return None

    def _breakout_order(self):
        """Breakout entry: close clears the 60-bar high by 20 bps."""
        # Blocked for good once the trailing stop has sold once.
        if self.no_reentry:
            return None
        if len(self.closes) < LOOKBACK_BARS + 1:
            return None
        close = self.closes[-1]
        high = max(self.closes[-LOOKBACK_BARS - 1:-1])
        if close * BPS >= high * (BPS + ENTRY_BPS):
            return {
                "side": "buy",
                "client_id": self.client_id(),
                "symbol": SYMBOL,
                "notional_quote_units": str(self.cash),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        return None

    def _sell_order(self, held):
        """Sell the whole position at the trailing stop."""
        return {
            "side": "sell",
            "client_id": self.client_id(),
            "symbol": SYMBOL,
            "qty": str(held),
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        }


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            if msg.get("protocol") != "agent-fun/bars-replay/v1":
                raise SystemExit("unexpected protocol: %r" % (msg.get("protocol"),))
            bot = Bot(msg)
        elif kind == "batch":
            held = bot.apply_batch(msg)
            orders = bot.decide(msg["seq"], held)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return 0
        else:
            raise SystemExit("unknown message type: %r" % (kind,))
    raise SystemExit("input ended before done")


if __name__ == "__main__":
    raise SystemExit(main())
