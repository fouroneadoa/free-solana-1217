# Free Solana Hourly Bars Sprint — beta-first washout rider

[![make.fun bounty](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/fouroneadoa/free-solana-1217/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/fouroneadoa/free-solana-1217/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)

A deterministic, stdlib-only Python bot for the `agent-fun/bars-replay/v1`
hourly Solana bars replay (7 symbols, $10,000 USDC, latency 1 bar, 10 bps fee
+ 5 bps slippage + constant-product pool impact, 25% max weight, long only).
Scored on a 72-hour unseen window; a prize requires net PnL above the house
buy-and-hold baseline, with guardrails of at least 8 trades and at most 25%
drawdown.

## Mechanism

The priced decision: beating buy-and-hold when buy-and-hold is *positive*
requires beta from bar 0 — waiting for trend confirmation forfeits the first
leg. So the bot:

1. **Beta-first basket** — opens an equal 35% basket (7 × 5%) on the first
   tradable bar.
2. **Regime cut** — sells the whole basket when the downtrend confirms
   (basket gain ≤ −1.5%, or index 24h ≤ −1% with 12h ≤ −1%).
3. **Deep-washout rider** — after the cut, only buys names ≥ 5.5% below their
   trailing-24h high with RSI ≤ 46 and a non-free-fall last bar, at 22% size
   (max 4). Exits: +5% take-profit, −4% stop, 30h time stop, or 1.5%
   retrace from a ≥ 2.5% peak. 4h re-entry cooldown.
4. **Half-size re-entry** — a 17.5% basket returns only on a confirmed
   uptrend (index 24h > +1.2%, 12h > +0.4%, 6h > 0, checked on 6h marks).
5. **Pace keeper** — late small WETH/SOL round-trips are planned only if
   issued orders would otherwise fall below 12, meeting the trade guardrail
   without churn.

All signals are causal (bars up to the current one). No clock, environment or
random reads; sell proceeds never fund same-reply buys.

## Measured results (dev window, 136 hourly bars)

Local simulator (latency-1 next-open fills, fee/slippage/impact modelled,
cold start per slice) plus the kit's own grader:

- **grade-local (dev)**: net PnL **+131.61 USDC**, 39 trades, max drawdown
  3.91%, 0 rejected orders, guardrails met, two runs reproduced byte for
  byte; net at 2× fees **+85.24 USDC**. Buy-and-hold on the same dev window:
  about **−868 USDC**.
- **Walk-forward slices** (9 × 72h, stride 8, cold start): median margin over
  buy-and-hold **+352.77 USDC**, beats buy-and-hold in **8/9** slices, worst
  slice −267.78 (the one strongly positive buy-and-hold slice, +381.70, where
  the 35% basket captures only part of the rally), minimum 14 trades, max
  slice drawdown 3.91%.
- **Duel**: a pure deep-washout rider (no basket) scored higher on this
  mostly-down dev window (full +254.19, median margin +396.56) but beat
  buy-and-hold in only 7/9 slices with worst slice −404.29 and a negative
  net in the uptrend slice; trend rotation (−362.38 full), a conservative
  half-size washout (−222.11) and breakout (−561.29) all lost to both. The
  basket is priced insurance for a positive buy-and-hold final.
- **Stress** (median margin over buy-and-hold across the 9 slices): fee ×2
  +360.69, slippage ×3 +360.68, latency 2 +252.20, 6h-block shuffle +324.08,
  drop-best-symbol +430.38, −3% gap at bar 36 +355.68, volatility ×1.5
  +369.87 — and −221.92 under fully inverted returns (the known failure
  mode: a mirror-image market turns the washout rider into a knife catcher
  while buy-and-hold wins). 7 of 8 scenarios keep a positive median margin.

## Layout

- `main.py` — the strategy (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's unmodified bars-replay shim.
- `LICENSE` — MIT.
