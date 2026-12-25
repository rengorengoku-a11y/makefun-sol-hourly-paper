# Strategy design notes

## Problem shape

72 hourly bars, unseen forward window, 7 correlated Solana-ecosystem symbols,
10,000 USDC, 25% max weight per symbol, long-only, orders fill at the next
bar's open with 10bps fee + 5bps slippage + constant-product price impact
against pool depth (a $2,500 trade in the shallowest pool pays roughly
15-20bps of impact alone). At least 8 trades, max drawdown 25%, and a prize
only if net PnL beats the buy-and-hold baseline. Round-trip cost on a
full-size position is roughly 50-70bps, so turnover is the enemy: every
rotation must clear that hurdle within at most 72 hours.

## What the dev data said

The kit's dev window (136 hourly bars, a downtrend: symbols -3% to -15%)
showed negative cross-sectional momentum at every horizon tested: the
correlation between a symbol's past 3-24h return (relative to the median)
and its forward 3-24h return was negative throughout (about -0.04 to -0.23),
and market-level past returns also negatively predicted forward returns.
One 136-hour sample is weak evidence and overlapping windows inflate it, so
this was treated as a prior for *mild* contrarianism plus mechanical
rebalancing — both of which are defensible without the sample — not as a
signal to fit aggressively.

## Alternatives tried and rejected (own backtest harness)

1. **Momentum ensemble, top-5 concentration, breadth-scaled exposure.**
   34-66 trades per window; churn and whipsaw ate the edge; badly lagged
   V-recoveries (sold the bottom, re-bought late). Beat buy-and-hold in
   5/9 rolling windows with worse mean excess.
2. **Rank-tilted momentum core (22%→5% by score).** Worse: concentrated into
   recent winners that mean-reverted. 3/9 rolling windows.
3. **Equal-weight rebalancer + contrarian tilt (shipped).** 11-13 trades,
   tracks buy-and-hold closely in every regime, edges it in declines/chop,
   lags melt-ups slightly. 5-6/9 rolling windows, small positive mean excess,
   worst rolling drawdown about 10.5%.

Parameter sweeps (tilt 0-0.7, band 3-8%, rebalance every 2-12 bars) showed a
broad plateau rather than a spike; shipped values (tilt 0.25, band 6%, every
6 bars) sit in the middle of it. Base weight was kept at 14% (98% invested)
despite a lower weight scoring better on the downtrend dev tape — fitting
exposure to a down tape would hand buy-and-hold a free edge in a rally,
which is exactly the regime where beating it is hardest.

## Risk controls

- Targets clamped to 7%..20% of equity (harness cap 25%).
- Exposure cuts only on deep + persistent decline or >12% portfolio
  drawdown; quick restoration. Worst synthetic crash (-0.30%/h for 72h)
  drawdown was 16.07%, inside the 25% guardrail.
- Never add to a name down >5% in 3h (falling-knife guard).
- No buys after bar 64; hold to the harness flatten rather than pay impact
  twice. Sells are of held quantity only; buys sized on current cash only.
- Trade-count floor guarantees ≥9 orders even in a flat window (verified
  synthetically: 9 trades, -31.17 USDC of pure cost in a flat tape).

## Determinism

No clock, environment, or randomness; sorted iteration everywhere; client
ids are a plain counter. Two executions produce byte-identical replies
(verified in-process and via subprocess).
