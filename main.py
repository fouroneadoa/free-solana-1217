#!/usr/bin/env python3
"""Free Solana Hourly Bars Sprint (72h net PnL) - causal hybrid rider.

Mechanism (priced decision first): beating buy-and-hold when BH is positive
requires beta from bar 0, so the bot opens a 35% equal basket (7 x 5%) on the
first tradable bar and cuts it whole when the downtrend confirms (basket
-1.5%, or index 24h <= -1% with 12h <= -1%). After the cut it rides only deep
washouts (close >= 5.5% below the trailing-24h high, RSI <= 46, last bar not
in free-fall) at 22% size, exiting on +5% take-profit, -4% stop, 30h time,
or a 1.5% retrace from a >= 2.5% peak. A half-size basket re-enters only on a
confirmed uptrend (index 24h > +1.2%, 12h > +0.4%, 6h > 0). A pace keeper
plans small WETH/SOL round-trips late only if issued orders would otherwise
fall below 12, so the >= 8-trade guardrail is met without churn.

Deterministic, stdlib only, no clock/environment/random reads. Sell proceeds
never fund same-reply buys (buys are budgeted from cash on hand only).
Horizon assumption: the scored window is 72 hourly bars from the first
tradable bar; past that the rider simply keeps trading washouts.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BASKET = ["SOL", "WETH", "JITOSOL", "RAY", "WIF", "POPCAT", "FARTCOIN"]
PACE_SYMS = ["WETH", "SOL"]
BASKET_SIZE = 0.05
REENTER_FACTOR = 0.5
CUT_GAIN = -0.015
WASH_DD = -0.055
WASH_SIZE = 0.22
WASH_TP = 0.05
WASH_STOP = -0.04
WASH_HOLD = 30
PACE_SIZE = 0.07
MAX_SLIPPAGE_BPS = 300
HORIZON = 72


def ret(closes, k):
    if len(closes) < 2:
        return 0.0
    j = max(0, len(closes) - 1 - k)
    return closes[-1] / closes[j] - 1.0 if closes[j] > 0 else 0.0


def drawdown(closes, k=24):
    window = closes[-k:]
    return closes[-1] / max(window) - 1.0


def rsi(closes, k=14):
    if len(closes) < 3:
        return 50.0
    diffs = [closes[i] / closes[i - 1] - 1.0
             for i in range(max(1, len(closes) - k), len(closes))]
    gain = sum(d for d in diffs if d > 0)
    loss = -sum(d for d in diffs if d < 0)
    if loss == 0:
        return 100.0 if gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + gain / loss)


def clamp_notional(amount, cap):
    """A buy notional as an int clamped to [0, cap]; 0 on unusable input.

    The sizing math already keeps amounts inside the cap, so this only
    guards the boundary (negative room, odd types) without ever changing
    a well-formed amount.
    """
    try:
        amount = int(amount)
        cap = int(cap)
    except (TypeError, ValueError):
        return 0
    if cap < 0:
        cap = 0
    return max(0, min(amount, cap))


def validated_orders(orders, limit=16):
    """The orders that are well-formed wire dicts, capped at ``limit``.

    Every order this bot builds already passes (uppercase ticker, int
    amount >= 0, slippage bps in range), so the list comes back unchanged;
    the check only stops a malformed dict from ever reaching the shim,
    where it would raise instead of being refused by the market.
    """
    out = []
    for order in orders:
        if not isinstance(order, dict):
            continue
        side = order.get("side")
        symbol = order.get("symbol")
        if side not in ("buy", "sell"):
            continue
        if not isinstance(symbol, str) or not symbol \
                or symbol != symbol.upper() or not symbol.isalnum():
            continue
        amount = order.get("notional_quote_units" if side == "buy" else "qty")
        if type(amount) is not int or amount < 0:
            continue
        bps = order.get("max_slippage_bps")
        if type(bps) is not int or not 0 <= bps <= 10_000:
            continue
        out.append(order)
        if len(out) >= limit:
            break
    return out


class Rider:
    def __init__(self):
        self.history = {}      # symbol -> [close, ...] causal, warmup included
        self.entry = {}        # symbol -> [decision_t, decision_close, peak_gain]
        self.kind = {}         # symbol -> "core" | "wash" | "pace"
        self.cooldown = {}     # symbol -> earliest t to re-enter
        self.orders_issued = 0
        self.basket_on = False
        self.pace_cycles = 0
        self.started = False

    def index_ret(self, k):
        vals = [ret(c, k) for c in self.history.values() if len(c) >= 2]
        return sum(vals) / len(vals) if vals else 0.0

    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            self.history.setdefault(bar["symbol"], []).append(int(bar["c"]))
        if state.warming_up:
            return []
        t = state.seq - state.warmup_bars
        remaining = (HORIZON - 1 - t) if t < HORIZON else 99
        equity = state.equity
        budget = state.cash  # sells this reply do not fund buys
        held = set(state.positions)
        orders = []

        # Reconcile tracked entries whose buy never filled.
        for sym in list(self.entry):
            if sym not in held and t - self.entry[sym][0] >= 2:
                self.entry.pop(sym, None)
                self.kind.pop(sym, None)

        def buy(sym, frac, kind):
            nonlocal budget
            if sym in held or sym not in self.history or not self.history[sym]:
                return False
            amount = clamp_notional(
                int(min(frac * equity, budget * 0.98, state.weight_room(sym))),
                budget)
            if amount < 50_000_000:  # $50 floor, well above the $1 minimum
                return False
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": amount,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            self.entry[sym] = [t, self.history[sym][-1], 0.0]
            self.kind[sym] = kind
            held.add(sym)
            budget -= amount
            self.orders_issued += 1
            return True

        def sell(sym, cool=4):
            if sym not in state.positions:
                return
            orders.append({"side": "sell", "symbol": sym,
                           "qty": state.positions[sym].qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            self.cooldown[sym] = t + cool
            self.entry.pop(sym, None)
            self.kind.pop(sym, None)
            held.discard(sym)
            self.orders_issued += 1

        # 1) Initial beta basket on the first tradable bar.
        if not self.started:
            self.started = True
            for sym in BASKET:
                buy(sym, BASKET_SIZE, "core")
            self.basket_on = True
            return validated_orders(orders)

        idx6 = self.index_ret(6)
        idx12 = self.index_ret(12)
        idx24 = self.index_ret(24)

        # 2) Cut the whole basket when the downtrend confirms.
        core = [s for s in sorted(state.positions) if self.kind.get(s) == "core"]
        if core and self.basket_on:
            gains = [self.history[s][-1] / self.entry[s][1] - 1.0
                     for s in core if s in self.entry and self.history.get(s)]
            basket_gain = sum(gains) / len(gains) if gains else 0.0
            if remaining <= 1 or basket_gain <= CUT_GAIN or \
                    (t >= 24 and idx24 <= -0.01 and idx12 <= -0.01):
                for sym in core:
                    sell(sym, cool=6)
                self.basket_on = False

        # 3) Washout / pace exits.
        for sym in sorted(list(state.positions)):
            if sym not in held:
                continue
            kind = self.kind.get(sym, "wash")
            if kind == "core":
                continue
            closes = self.history.get(sym) or []
            if not closes:
                continue
            entry = self.entry.get(sym, [t, closes[-1], 0.0])
            gain = closes[-1] / entry[1] - 1.0 if entry[1] > 0 else 0.0
            peak = max(entry[2], gain)
            self.entry[sym] = [entry[0], entry[1], peak]
            if kind == "wash" and (gain >= WASH_TP or gain <= WASH_STOP
                                   or t - entry[0] >= WASH_HOLD or remaining <= 1
                                   or (peak >= 0.025 and gain <= peak - 0.015)):
                sell(sym)
            elif kind == "pace" and (t - entry[0] >= 4 or remaining <= 1):
                sell(sym, cool=1)

        # 4) Deep-washout entries, deepest first, at most 4 wash positions.
        if remaining >= 5:
            candidates = []
            for sym in sorted(self.history):
                if sym in held or t < self.cooldown.get(sym, -1):
                    continue
                closes = self.history[sym]
                if len(closes) < 5:
                    continue
                dd = drawdown(closes, 24)
                if dd <= WASH_DD and rsi(closes) <= 46 \
                        and closes[-1] >= closes[-2] * 0.998:
                    candidates.append((-dd + max(0.0, -ret(closes, 12)) * 0.5, sym))
            wash_held = len([s for s in held if self.kind.get(s) == "wash"])
            for _score, sym in sorted(candidates, reverse=True):
                if wash_held >= 4:
                    break
                if buy(sym, WASH_SIZE, "wash"):
                    wash_held += 1

        # 5) Half-size basket re-entry on a confirmed uptrend (6h marks).
        if not self.basket_on and 12 <= remaining < 90 and t % 6 == 0 and t >= 18:
            if idx24 > 0.012 and idx6 > 0 and idx12 > 0.004:
                for sym in BASKET:
                    if t >= self.cooldown.get(sym, -1):
                        buy(sym, BASKET_SIZE * REENTER_FACTOR, "core")
                self.basket_on = True

        # 6) Pace keeper: plan at remaining==30, cycles of 2 buys + 2 sells.
        if remaining == 30:
            need = max(0, 12 - self.orders_issued)
            self.pace_cycles = (need + 3) // 4
        if remaining in (30, 22, 14) and self.pace_cycles > 0:
            self.pace_cycles -= 1
            for sym in PACE_SYMS:
                buy(sym, PACE_SIZE, "pace")

        return validated_orders(orders)


_rider = Rider()
makefun_bars.run(_rider.on_batch)
