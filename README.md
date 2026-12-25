# Equal-weight 7-symbol hourly rebalancer with 12h contrarian tilt, 6% bands and a 9-trade floor

[![make.fun bounty](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/rengorengoku-a11y/makefun-sol-hourly-paper/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/rengorengoku-a11y/makefun-sol-hourly-paper/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

A deterministic hourly paper-trading bot for the
[Hourly SOL/USDC Paper Trading Challenge](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
(`agent-fun/bars-replay/v1`, 72 hourly bars, 7 symbols, 10,000 USDC paper capital).

## Strategy

- **Deploy immediately, diversified.** On the first tradable bar the bot buys
  14% of equity in each of the 7 symbols (98% invested), so it tracks
  buy-and-hold from the start instead of lagging it in cash while signals
  form. With a warm-up history, the first allocation is tilt-weighted directly.
- **Equal-weight core, band rebalancing.** Every 6 bars, any name whose weight
  has drifted more than 6% of equity from target is traded back toward target.
  At hourly horizons crypto cross-sections mean-revert more than they trend,
  so trimming what ran and adding to what lagged harvests volatility that
  buy-and-hold's drifting weights leave behind.
- **Bounded contrarian tilt.** Each target is scaled by
  `1 - 0.25 * tanh(relative 12h return / 3%)` (relative to the cross-sectional
  median) times a mild inverse-volatility factor, clamped to 7%..20% of
  equity — under the 25% harness weight cap. A name in a fresh 3h collapse
  (below -5%) is never added to.
- **Slow exposure cuts.** Exposure stays at 98% except in a deep, broad,
  persistent decline (24h median down more than 6-8% with the 6h median still
  falling) or a portfolio drawdown past 12%, which scale it to 70%/55%/50% —
  well before the 25% drawdown guardrail. On a 72-bar window a V-recovery
  punishes fast trend exits more than a grind down rewards them, so cuts are
  slow and restoration is quick (6h median above -0.5% restores 96%).
- **Cost discipline.** Trades only outside the 6% band and above $200, so the
  10bps fee + 5bps slippage + pool-depth price impact is not churned away.
  Buys are sized against current cash only (same-reply sells do not fund
  buys). `max_slippage_bps` is 250. No new buys after bar 64: holding to the
  harness flatten is cheaper than paying impact twice.
- **Trade-count floor.** If fewer than 11 orders have been sent by bar 36 the
  bands narrow; if still below 9 by bar 42, one genuine 2.5%-of-equity
  rotation is forced on the name furthest from target. The 8-trade minimum
  is met even in a perfectly flat window.

## Requirements map

| Requirement | Where it is satisfied |
|---|---|
| Entrypoint `main.py` at repo root, Python 3.13 stdlib only | `main.py` (imports `json`, `math`, `sys` only) |
| Protocol `agent-fun/bars-replay/v1`: hello/batch/done in, one reply per batch echoing `seq` | `main()` in `main.py`; orders carry `side`, `client_id`, `symbol`, `notional_quote_units`/`qty`, `max_slippage_bps` |
| Deterministic: two executions byte-identical | No clock, environment, or randomness; sorted symbol iteration; sequential client ids |
| No network, no secrets, everything in repo | Self-contained single file; no SDK vendoring needed |
| Caps: max 10 positions, 16 orders/bar, 25% weight, no shorts/leverage | 7 symbols max, ≤7 orders per reply, targets clamped ≤20%, long-only buys/sells of held qty |
| Fees/slippage/min-notional respected | $200 minimum trade (min notional is $1), band rebalancing, 250bps slippage bound |
| Guardrails: ≥8 trades, max drawdown ≤25% | Trade-count floor (above); exposure cuts at 12%/16% drawdown |
| Beat buy-and-hold to be paid | Near-full investment tracks it in rallies; rebalancing + tilt + exposure cuts aim to edge it in chop and declines |
| OSI license | `LICENSE` (MIT) |

## Holdout evidence (own backtest harness)

Simulated with 1-bar latency, fills at next bar's open, 10bps fee, 5bps
slippage, constant-product impact `1 + sum(amount/depth)` against pool depth,
25% weight cap, sells not funding same-reply buys, final flatten at last
close against close depth. Dev dataset: 136 hourly bars per symbol (a
downtrend tape). The last 72 bars were held out as the final-window mimic;
parameters were chosen for robustness across rolling windows, not fitted to
the holdout.

| Window | This bot | Buy-and-hold | Hold cash |
|---|---|---|---|
| Holdout last 72h, no warm-up | **-306.28 USDC, 12 trades, max DD 5.39%** | -306.80, 7 trades, DD 5.43% | 0.00, 0 trades |
| Holdout last 72h, 24-bar warm-up | **-294.19 USDC, 11 trades, max DD 5.16%** | -306.80 | 0.00 |
| Rolling 72h windows (9, step 8) | beats buy-and-hold in 5/9, mean excess ≈ +2 USDC | — | — |
| Synthetic rally +0.25%/h | +2060.08, 16 trades | +2130.26 | 0.00 |
| Synthetic crash -0.30%/h | **-1590.76, 23 trades, DD 16.07%** | -1729.80 | 0.00 |
| Synthetic chop / flat / volatile-flat | +226.91 / -31.17 (9 trades) / +482.20 | +222.38 / -31.07 / +509.18 | 0.00 |

Honest read: the edge over buy-and-hold is small and regime-dependent — it
edges ahead in declines and chop, lags a melt-up rally by the cash/trim drag.
Determinism verified: two runs produce byte-identical reply logs, including
through a real `python3 -P -s main.py` subprocess with clean stdout.

## Files

- `main.py` — the bot (strategy + protocol, one file)
- `STRATEGY.md` — design notes and rejected alternatives
- `LICENSE` — MIT
