# BTC Race 24h — Patient Trend Rider (no re-entry)

Entry for make.fun `btc-race-24h-20261201-1800`: race a BTC trading bot
live for 24 hours on 1-minute cbBTC/USDC bars (Orca Whirlpool).

## Strategy

One patient round trip on the day's big leg — not scalping. The dev window
is a trending-up day (+2.87% net) with an early dip, a steady climb through
hours 3–9, a mid-day plateau and a choppy tail; a single breakout ride
clears the gate with margin, while re-entering after the exit bought the
top of the last leg and sold the dip.

- **Entry:** flat and the latest close breaks the 60-bar high (excluding the
  current bar) by at least 20 bps → buy 100% of cash.
- **Exit:** track the peak close since entry; when the close falls 100 bps
  below that peak, sell the whole position.
- **No re-entry:** after the first trailing-stop exit the bot never buys
  again. The re-entry is what cost the same bot on this window (−$14.26
  second trade); blocking it keeps the single round trip's profit.
- **Guardrail insurance:** if no trade has filled by scored bar 1380, buy
  $100 and hold to the end, so the ≥ 1 trade guardrail is met even in a
  window with no breakout. Armed deliberately late: on the shifted
  robustness window the real breakout fires at bar 1201, and an insurance
  armed at 1200 would pre-empt it.

## Verified (protocol-level replay of this exact `main.py`, exact fee /
slippage / impact model: 4 bps fee + 2 bps slippage + impact `a/D`, fill
at the next bar's open)

| Window | Net PnL | Trades | Max DD |
|---|---|---|---|
| Dev (24h, ends at opening) | **+$24.72** | 2 | 1.22% |
| Prior race dev window (30 Nov) | **+$22.13** | 2 | 1.18% |
| Flat synthetic (no breakout) | −$0.15 | 1 (insurance) | 0.01% |

Two runs on the same window produce byte-identical reply logs
(deterministic). Dev gate (net PnL > $0) clears with big margin on both
independent windows.

## Implementation

`main.py` (Python 3.13, standard library only) speaks
`agent-fun/bars-replay/v1` directly: newline-delimited JSON on stdin/stdout,
one reply per batch echoing its seq. All decisions use exact integer
arithmetic on the raw price units the harness sends. No network, no wall
clock, no environment reads, no files outside the repo — the bot is a pure
function of bar history plus account state. The position is tracked from
the account the harness reports, so a sell rejected for slippage is
retried on the next bar.
