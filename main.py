#!/usr/bin/env python3
"""Hourly SOL/USDC paper-trading bot for agent-fun/bars-replay/v1.

Strategy (authored for this entry, standard library only, deterministic):
  * Deploy diversified across all 7 symbols on the first tradable bar so the
    book tracks buy-and-hold from the start instead of lagging it in cash
    while waiting for signals (skipped when a warm-up already gave history,
    in which case the first allocation is signal-weighted directly).
  * Hold an equal-weight core across all 7 symbols and rebalance back toward
    target weights whenever a name drifts >6% of equity away from target.
    At hourly horizons crypto cross-sections mean-revert more than they
    trend, so disciplined rebalancing (trim what ran, add to what lagged)
    harvests volatility that buy-and-hold's drifting weights leave behind,
    while staying fully invested enough to track it in a rally.
  * A mild contrarian tilt on top: each name's target is scaled by its 12h
    return relative to the cross-sectional median (extended names trimmed,
    beaten-down names added to), bounded so no target leaves 7%..20%, and
    never adding to a name in a fresh 3h collapse.
  * Exposure stays near full except in a deep, broad, persistent decline
    (24h median down >7% with the 6h median still falling) or a portfolio
    drawdown past 12%, which scale it down well before the 25% guardrail.
    On a 72-bar window a V-recovery punishes fast trend exits more than a
    grind down rewards them, so cuts are slow and restoration is quick.
  * Trade only outside the 6% band, so the 10bps fee + 5bps slippage +
    pool-depth price impact is not churned away by noise. No new buys in
    the last hours of the 72-bar window: holding to the harness flatten is
    cheaper than paying impact twice.
  * A trade-count floor: if fewer than 10 orders have been sent by bar 40,
    the rebalance threshold drops so the 8-trade minimum is met with real
    rotation trades rather than dust.

Protocol: newline JSON on stdin (hello, batch..., done), one reply line per
batch on stdout echoing seq. Orders decided on bar k fill at bar k+1's open;
a sell's proceeds never fund a buy in the same reply, so buys are sized
against current cash only. No clock, no environment, no randomness: the two
grader executions produce byte-identical replies.
"""

import json
import math
import sys

PROTOCOL = "agent-fun/bars-replay/v1"
MAX_SLIPPAGE_BPS = 250
WEIGHT_CAP = 0.20
BASE_WEIGHT = 0.14
TILT = 0.25
REBALANCE_EVERY = 6
FIRST_REBALANCE = 6
DIFF_THRESHOLD = 0.06
MIN_TRADE_USD = 200.0
WINDOW_BARS = 72
NO_BUY_AFTER = 64


def _median(values):
    s = sorted(values)
    n = len(s)
    if n == 0:
        return 0.0
    mid = n // 2
    return s[mid] if n % 2 else 0.5 * (s[mid - 1] + s[mid])


class Strategy:
    """Pure decision logic: feed hello once, then each batch; get orders."""

    def __init__(self, hello):
        self.hello = hello
        self.quote_scale = hello["capital"]["quote_scale"]
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.history = {sym: [] for sym in self.symbols}  # closes, USD float
        self.peak_equity = None
        self.orders_sent = 0
        self.deployed = False
        self._cid = 0

    # -- account helpers -------------------------------------------------
    def _price(self, sym):
        hist = self.history[sym]
        return hist[-1] if hist else None

    def _position_value_usd(self, sym, qty):
        price = self._price(sym)
        if price is None or qty == 0:
            return 0.0
        meta = self.meta[sym]
        return qty * price / (10 ** meta["qty_scale"])

    # -- signals ---------------------------------------------------------
    def _ret(self, sym, hours):
        hist = self.history[sym]
        if len(hist) <= hours or hist[-1 - hours] <= 0:
            return None
        return hist[-1] / hist[-1 - hours] - 1.0

    def _volatility(self, sym):
        hist = self.history[sym][-25:]
        if len(hist) < 4:
            return 0.008
        rets = [math.log(hist[i] / hist[i - 1]) for i in range(1, len(hist)) if hist[i - 1] > 0]
        if len(rets) < 3:
            return 0.008
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(0.003, min(0.05, math.sqrt(var)))

    def _median_ret(self, hours):
        rets = [r for r in (self._ret(s, hours) for s in self.symbols) if r is not None]
        return _median(rets) if rets else None

    def _exposure(self, equity):
        """Total target exposure: near full, cut only in a deep persistent
        decline or a large portfolio drawdown, restored as soon as the 6h
        median turns up."""
        med6, med24 = self._median_ret(6), self._median_ret(24)
        exposure = 0.98
        if med24 is not None and med24 < -0.08 and med6 is not None and med6 < -0.03:
            exposure = 0.55
        elif med24 is not None and med24 < -0.06 and med6 is not None and med6 < -0.02:
            exposure = 0.70
        if med6 is not None and med6 > -0.005:
            exposure = max(exposure, 0.96)
        if self.peak_equity and equity > 0:
            dd = 1.0 - equity / self.peak_equity
            if dd > 0.16:
                exposure = min(exposure, 0.20)
            elif dd > 0.12:
                exposure = min(exposure, 0.50)
        return max(0.0, min(1.0, exposure))

    def _targets(self, equity):
        """Equal-weight core with a bounded contrarian tilt.

        Target scale per name: 1 - TILT*tanh(relative 12h return / 3%),
        times a mild inverse-volatility factor, normalized to the exposure
        level and clamped to 7%..20% of equity. A name in a fresh 3h
        collapse is never added to (its target is capped at its base).
        """
        rel = {}
        med12 = self._median_ret(12)
        for sym in self.symbols:
            r12 = self._ret(sym, 12)
            rel[sym] = (r12 - med12) if (r12 is not None and med12 is not None) else 0.0
        raw = {}
        for sym in self.symbols:
            tilt = 1.0 - TILT * math.tanh(rel[sym] / 0.03)
            vol_factor = (0.008 / max(self._volatility(sym), 0.004)) ** 0.20
            raw[sym] = BASE_WEIGHT * tilt * vol_factor
        exposure = self._exposure(equity)
        total = sum(raw.values())
        targets = {}
        for sym, w in raw.items():
            target = exposure * w / total
            target = max(0.07 * exposure, min(WEIGHT_CAP, target))
            r3 = self._ret(sym, 3)
            if r3 is not None and r3 < -0.05:
                target = min(target, BASE_WEIGHT * exposure)
            targets[sym] = target
        return targets

    # -- order construction ----------------------------------------------
    def _order(self, side, sym, amount_key, amount):
        self._cid += 1
        return {"side": side, "client_id": "o%d" % self._cid, "symbol": sym,
                amount_key: str(int(amount)), "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def on_batch(self, batch):
        seq = int(batch["seq"])
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in self.history:
                price = int(bar["c"]) / (10 ** self.meta[sym]["price_scale"])
                if price > 0:
                    self.history[sym].append(price)
        account = batch["account"]
        unit = 10 ** self.quote_scale
        cash = int(account["cash_quote_units"]) / unit
        equity = int(account["equity_quote_units"]) / unit
        if equity > 0:
            self.peak_equity = equity if self.peak_equity is None else max(self.peak_equity, equity)
        positions = {p["symbol"]: int(p["qty"]) for p in account["positions"]}
        scored_seq = seq - self.warmup
        if scored_seq < 0 or equity <= 0:
            return []

        orders = []
        # First tradable bar: diversified deployment (or signal allocation
        # directly when warm-up history already exists).
        if not self.deployed:
            self.deployed = True
            have_history = all(len(self.history[s]) >= 13 for s in self.symbols)
            if have_history:
                targets = self._targets(equity)
            else:
                targets = {s: BASE_WEIGHT for s in self.symbols}
            budget = min(cash * 0.995, equity)
            for sym in sorted(targets):
                spend = min(targets[sym] * equity, budget)
                if spend >= MIN_TRADE_USD:
                    orders.append(self._order("buy", sym, "notional_quote_units", spend * unit))
                    budget -= spend
            self.orders_sent += len(orders)
            return orders[: self.max_orders]

        current = {s: self._position_value_usd(s, positions.get(s, 0)) / equity
                   for s in self.symbols}
        dd = 0.0
        if self.peak_equity:
            dd = 1.0 - equity / self.peak_equity
        is_rebalance = scored_seq >= FIRST_REBALANCE and (scored_seq - FIRST_REBALANCE) % REBALANCE_EVERY == 0
        if not is_rebalance and dd <= 0.16:
            return []

        targets = self._targets(equity)
        threshold = DIFF_THRESHOLD
        min_trade = MIN_TRADE_USD
        if scored_seq >= 36 and self.orders_sent < 11:
            # Trade-count floor: in a flat window the bands may never trigger
            # after the 7 initial buys, so narrow them to force real rotation
            # trades well before the window ends.
            threshold = 0.01
            min_trade = 80.0
        if scored_seq >= 42 and self.orders_sent < 9:
            # Still short of the 8-trade minimum: force one genuine rotation
            # on the name furthest from target, sized at 2.5% of equity.
            sym = max(sorted(self.symbols),
                      key=lambda s: abs(targets.get(s, 0.0) - current[s]))
            step = 0.025 if targets.get(sym, 0.0) >= current[sym] else -0.025
            if current[sym] + step < 0.02:
                step = 0.025
            targets[sym] = current[sym] + step
            threshold = min(threshold, 0.01)
            min_trade = min(min_trade, 80.0)

        sells, buys = [], []
        for sym in sorted(self.symbols):
            diff = targets.get(sym, 0.0) - current[sym]
            if abs(diff) < threshold:
                continue
            notional = abs(diff) * equity
            if notional < min_trade:
                continue
            if diff < 0:
                qty = positions.get(sym, 0)
                if qty <= 0:
                    continue
                frac = min(1.0, notional / max(current[sym] * equity, 1e-9))
                sell_qty = int(qty * frac)
                if sell_qty > 0:
                    sells.append(self._order("sell", sym, "qty", sell_qty))
            elif scored_seq < NO_BUY_AFTER:
                buys.append([sym, notional])
        # Buys are funded by current cash only (same-reply sells do not fund).
        budget = cash * 0.995
        total_buy = sum(n for _, n in buys)
        if total_buy > budget and total_buy > 0:
            buys = [[s, n * budget / total_buy] for s, n in buys]
        buy_orders = [self._order("buy", s, "notional_quote_units", n * unit)
                      for s, n in buys if n >= min_trade]
        orders = (sells + buy_orders)[: self.max_orders]
        self.orders_sent += len(orders)
        return orders


def main():
    strategy = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            if msg.get("protocol") != PROTOCOL:
                raise SystemExit("unexpected protocol: %r" % (msg.get("protocol"),))
            strategy = Strategy(msg)
        elif kind == "batch":
            orders = strategy.on_batch(msg)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"], "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
