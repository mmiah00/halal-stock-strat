"""Order planning for the 50/50 momentum blend (LIVE_SETUP_PLAN.md, Step 3).

Pure functions: targets + the blend's ledger + prices + cash budget in, orders out. Nothing here
talks to a broker. The rules mirror the backtest engine (strategy_comparison/engine.py,
run_target_weights) so live trading behaves like the backtest:

Rebalance day (first trading day of the month):
  1. sell every ledger position that's not in the targets;
  2. trim any position more than 25% above its target value back to target;
  3. buy any target more than 25% below its target value, up to the full target, biggest target
     weight first, spending only settled cash; the first buy that doesn't fit gets what's left and
     the rest wait in the queue.
Top-up days (2nd and 3rd trading day): never sell, never re-rank; work through the queue with
newly settled cash.

Differences from the old rotation's build_orders, on purpose:
  - only the ledger's positions and cash count (personal holdings are invisible);
  - buys are sized at the LIMIT price (reference + 100 bps) and capped by settled cash, so a full
    fill can never take settled cash below zero (the old code could, and did);
  - share quantities are rounded DOWN to Webull's 5 decimals, so a full sale never asks for more
    shares than are held;
  - a position worth under $1 is still sold in full when it leaves the targets (the old $1 minimum
    stranded crumbs like GE and AVGO).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

INVESTABLE_FRACTION = 0.98         # 2% cash buffer, as in the rotation scripts
BAND = 0.25                        # rebalance band, as in the backtest
MAX_ORDER_FRACTION_OF_NAV = 0.15   # refuse any single buy above this (bad price/NAV data guard)
MIN_TRADE_NOTIONAL = 1.00          # Webull's fractional minimum
LIMIT_OFFSET_BPS = 100             # must match webull_common.LIMIT_OFFSET_BPS
SHARE_DECIMALS = 5                 # Webull's fractional quantity limit


def floor_shares(x: float) -> float:
    q = 10 ** SHARE_DECIMALS
    return math.floor(x * q + 1e-9) / q


def buy_limit(ref_price: float) -> float:
    return ref_price * (1 + LIMIT_OFFSET_BPS / 10_000)


@dataclass
class Order:
    ticker: str
    side: str            # 'BUY' / 'SELL'
    shares: float
    ref_price: float
    notional: float      # shares x reference price
    reason: str

    def spec(self) -> dict:
        """The dict webull_common.place_order expects."""
        return {'ticker': self.ticker, 'side': self.side, 'shares': self.shares,
                'ref_price': self.ref_price, 'notional': self.notional}


@dataclass
class Plan:
    mode: str
    nav: float
    budget: float                                       # settled cash available for buys at the start
    sells: list = field(default_factory=list)
    buys: list = field(default_factory=list)
    queue: dict = field(default_factory=dict)          # ticker -> target weight, still under target after this plan
    skipped: list = field(default_factory=list)        # human-readable reasons

    @property
    def spend(self) -> float:
        return sum(o.shares * buy_limit(o.ref_price) for o in self.buys)

    def table(self) -> pd.DataFrame:
        rows = [o.__dict__ for o in self.sells + self.buys]
        return pd.DataFrame(rows, columns=['ticker', 'side', 'shares', 'ref_price', 'notional', 'reason'])


def _price(prices, t):
    p = prices.get(t) if hasattr(prices, 'get') else None
    return float(p) if p is not None and pd.notna(p) and float(p) > 0 else None


def _buy(plan: Plan, ticker: str, weight: float, need: float, price: float, budget: float) -> float:
    """Append the buy (or as much as the budget allows). Returns the budget left."""
    shares = floor_shares(min(need / price, max(budget, 0.0) / buy_limit(price)))
    notional = shares * price
    if notional < MIN_TRADE_NOTIONAL:
        plan.queue[ticker] = weight
        if budget / buy_limit(price) * price < MIN_TRADE_NOTIONAL:
            plan.skipped.append(f'{ticker}: waiting for settled cash (need ${need:.2f})')
        else:
            plan.skipped.append(f'{ticker}: top-up of ${need:.2f} below the $1 minimum')
            plan.queue.pop(ticker)
        return budget
    if notional > MAX_ORDER_FRACTION_OF_NAV * plan.nav:
        plan.skipped.append(f'{ticker}: REFUSED ${notional:.2f} buy, above {MAX_ORDER_FRACTION_OF_NAV:.0%} of NAV '
                            f'(${plan.nav:.2f}); check prices/NAV')
        return budget
    partial = notional < need - MIN_TRADE_NOTIONAL
    plan.buys.append(Order(ticker, 'BUY', shares, price, round(notional, 4),
                           'partial: cash ran out' if partial else 'to target'))
    if partial:
        plan.queue[ticker] = weight
    return budget - shares * buy_limit(price)


def plan_rebalance(targets: pd.Series, positions: dict, prices, cash: float, buy_budget: float) -> Plan:
    """targets: ticker -> weight (sums to 1). positions/cash: the ledger's. buy_budget: settled
    cash the blend may spend now (min of the ledger's and the account's settled cash)."""
    held_value = {t: sh * _price(prices, t) for t, sh in positions.items() if _price(prices, t)}
    nav = cash + sum(held_value.values())
    plan = Plan('rebalance', nav, max(buy_budget, 0.0))
    tv = {t: nav * INVESTABLE_FRACTION * w for t, w in targets.items()}

    for t, sh in sorted(positions.items()):
        p = _price(prices, t)
        if p is None:
            plan.skipped.append(f'{t}: no price; position left as is this run')
            continue
        if t not in tv:
            qty = floor_shares(sh)
            if qty > 0:
                plan.sells.append(Order(t, 'SELL', qty, p, round(qty * p, 4), 'not in targets'))
        elif held_value[t] > tv[t] * (1 + BAND):
            qty = floor_shares((held_value[t] - tv[t]) / p)
            if qty * p >= MIN_TRADE_NOTIONAL:
                plan.sells.append(Order(t, 'SELL', qty, p, round(qty * p, 4), 'trim to target'))

    budget = plan.budget
    for t, w in sorted(targets.items(), key=lambda kv: -kv[1]):    # stable: keeps signal order within a weight
        p = _price(prices, t)
        if p is None:
            plan.skipped.append(f'{t}: no price; not bought this run')
            plan.queue[t] = w
            continue
        have = held_value.get(t, 0.0)
        if have >= tv[t] * (1 - BAND):
            continue
        budget = _buy(plan, t, w, tv[t] - have, p, budget)
    return plan


def plan_topup(targets: pd.Series, queue: dict, positions: dict, prices, cash: float, buy_budget: float) -> Plan:
    """Top-up day: buy queued names toward the month's targets with newly settled cash. No sells."""
    held_value = {t: sh * _price(prices, t) for t, sh in positions.items() if _price(prices, t)}
    nav = cash + sum(held_value.values())
    plan = Plan('topup', nav, max(buy_budget, 0.0))
    budget = plan.budget
    for t in sorted(queue, key=lambda k: -targets.get(k, queue[k])):
        if t not in targets.index:
            continue                         # no longer a target (shouldn't happen mid-month)
        w = float(targets[t])
        p = _price(prices, t)
        if p is None:
            plan.skipped.append(f'{t}: no price; still queued')
            plan.queue[t] = w
            continue
        need = nav * INVESTABLE_FRACTION * w - held_value.get(t, 0.0)
        if need < MIN_TRADE_NOTIONAL:
            continue                         # filled (or close enough): leaves the queue
        budget = _buy(plan, t, w, need, p, budget)
    return plan
