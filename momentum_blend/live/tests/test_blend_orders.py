"""Tests for blend_orders.py and blend_ledger.py (LIVE_SETUP_PLAN.md, Step 3).

Account states modelled on the real one (Dec 24 snapshot): ~$110 of 2-hour-strategy positions,
negative settled cash, personal holdings that must stay invisible.

    pytest momentum_blend/live/tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

LIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIVE))
import blend_orders as O    # noqa: E402
from blend_ledger import Ledger   # noqa: E402

pytestmark = pytest.mark.filterwarnings('ignore::DeprecationWarning')

A_W, B_W = 0.5 / 26, 0.5 / 10


def make_targets(n_a=26, n_b=10, overlap=1):
    """Ticker -> weight like blend_targets: `overlap` names in both sleeves."""
    a = [f'A{i:02d}' for i in range(n_a)]
    b = a[:overlap] + [f'B{i:02d}' for i in range(n_b - overlap)]
    w = {}
    for t in a:
        w[t] = w.get(t, 0) + A_W
    for t in b:
        w[t] = w.get(t, 0) + B_W
    return pd.Series(w).sort_values(ascending=False, kind='stable')


def prices_for(tickers, base=50.0):
    return {t: base + i for i, t in enumerate(sorted(tickers))}


def spend_ok(plan, budget):
    return plan.spend <= budget + 1e-9


# ---------------------------------------------------------------------------------------------
# Rebalance day
# ---------------------------------------------------------------------------------------------
def test_all_cash_account_spends_only_settled_cash_biggest_first():
    tg = make_targets()
    px = prices_for(tg.index)
    plan = O.plan_rebalance(tg, positions={}, prices=px, cash=170.0, buy_budget=170.0)
    assert not plan.sells
    assert spend_ok(plan, 170.0)
    assert abs(sum(o.notional for o in plan.buys) - 170 * O.INVESTABLE_FRACTION) < 0.5   # ~98% invested on day 1
    w_bought = [tg[o.ticker] for o in plan.buys]
    assert w_bought == sorted(w_bought, reverse=True)                 # biggest targets first
    for o in plan.buys:                                               # each ~= its target
        assert abs(o.notional - 170 * O.INVESTABLE_FRACTION * tg[o.ticker]) < 0.02
    assert all(abs(o.shares * 1e5 - round(o.shares * 1e5)) < 1e-6 for o in plan.buys)   # 5 decimals


def test_settled_cash_shortfall_queues_the_rest():
    tg = make_targets()
    px = prices_for(tg.index)
    plan = O.plan_rebalance(tg, positions={}, prices=px, cash=170.0, buy_budget=40.0)
    assert spend_ok(plan, 40.0)
    assert plan.buys and plan.buys[-1].reason.startswith('partial') or len(plan.queue) > 0
    bought = {o.ticker for o in plan.buys if o.reason == 'to target'}
    assert set(plan.queue) == set(tg.index) - bought                  # everything not fully bought waits
    assert min(tg[t] for t in bought) >= max(tg[t] for t in plan.queue if t not in {o.ticker for o in plan.buys})


def test_negative_settled_cash_means_no_buys():
    tg = make_targets()
    plan = O.plan_rebalance(tg, positions={}, prices=prices_for(tg.index), cash=58.54, buy_budget=-37.09)
    assert not plan.buys and plan.budget == 0
    assert set(plan.queue) == set(tg.index)


def test_leftover_rotation_positions_sold_unless_targeted():
    tg = make_targets()
    leftovers = {'URI': 0.00589, 'ORCL': 0.05623, 'NVDA': 0.11373, 'GE': 0.00128, 'A00': 0.2}
    px = prices_for(tg.index) | {'URI': 1138.35, 'ORCL': 119.15, 'NVDA': 140.44, 'GE': 360.39}
    plan = O.plan_rebalance(tg, leftovers, px, cash=58.54, buy_budget=58.54)
    sold = {o.ticker: o for o in plan.sells}
    assert set(sold) >= {'URI', 'ORCL', 'NVDA', 'GE'}
    assert sold['GE'].notional < 1 and sold['GE'].shares == 0.00128   # a $0.46 crumb is closed, not stranded
    assert 'A00' not in sold or sold['A00'].reason == 'trim to target'


def test_trim_only_beyond_band():
    tg = make_targets()
    px = prices_for(tg.index)
    nav_guess = 1000.0
    t0 = tg.index[0]
    target_val = nav_guess * O.INVESTABLE_FRACTION * tg[t0]
    pos_ok = {t0: target_val * 1.2 / px[t0]}       # 20% over: inside the band
    pos_big = {t0: target_val * 1.6 / px[t0]}      # 60% over: trim
    cash_ok = nav_guess - target_val * 1.2
    cash_big = nav_guess - target_val * 1.6
    p1 = O.plan_rebalance(tg, pos_ok, px, cash_ok, 0)
    p2 = O.plan_rebalance(tg, pos_big, px, cash_big, 0)
    assert not [o for o in p1.sells if o.ticker == t0]
    trim = [o for o in p2.sells if o.ticker == t0]
    assert trim and trim[0].reason == 'trim to target'
    left_val = (pos_big[t0] - trim[0].shares) * px[t0]
    assert abs(left_val - p2.nav * O.INVESTABLE_FRACTION * tg[t0]) < 0.05


def test_no_buy_inside_band():
    tg = make_targets()
    px = prices_for(tg.index)
    nav = 1000.0
    pos = {t: nav * O.INVESTABLE_FRACTION * w * 0.8 / px[t] for t, w in tg.items()}   # 20% under: inside band
    cash = nav - sum(sh * px[t] for t, sh in pos.items())
    plan = O.plan_rebalance(tg, pos, px, cash, cash)
    assert not plan.buys and not plan.sells and not plan.queue


def test_personal_holdings_are_invisible():
    """Personal shares never reach the planner: only ledger positions are passed in. Even when a
    target ticker is also held personally (UBER), the plan is sized from the ledger alone."""
    tg = make_targets(overlap=0)
    tg = tg.rename(index={tg.index[0]: 'UBER'})
    px = prices_for(tg.index) | {'UBER': 61.54, 'TEM': 66.49}
    broker = {'UBER': 1.0, 'TEM': 2.0}               # personal, not in the ledger
    led = Ledger(positions={}, cash=170.0)
    assert led.reconcile(broker) == []               # extra broker shares are ignored
    plan = O.plan_rebalance(tg, led.positions, px, led.cash, 170.0)
    assert not plan.sells                             # never sells TEM/UBER
    uber = [o for o in plan.buys if o.ticker == 'UBER'][0]
    assert abs(uber.notional - 170 * O.INVESTABLE_FRACTION * tg['UBER']) < 0.1   # full target, ignoring the personal share


def test_missing_price_never_trades_that_name():
    tg = make_targets()
    px = prices_for(tg.index)
    px.pop(tg.index[0])
    plan = O.plan_rebalance(tg, {'OLD': 1.0}, px, 100.0, 100.0)     # OLD has no price either
    assert tg.index[0] not in {o.ticker for o in plan.buys}
    assert 'OLD' not in {o.ticker for o in plan.sells}
    assert tg.index[0] in plan.queue


def test_oversized_buy_refused():
    tg = pd.Series({'BIG': 1.0})
    plan = O.plan_rebalance(tg, {}, {'BIG': 10.0}, cash=100.0, buy_budget=100.0)
    assert not plan.buys and any('REFUSED' in s for s in plan.skipped)


def test_rerun_after_full_fill_is_a_no_op():
    """Idempotency: plan, apply the fills to the ledger, plan again the same day -> nothing."""
    tg = make_targets()
    px = prices_for(tg.index)
    led = Ledger(positions={'URI': 0.1}, cash=150.0)
    px['URI'] = 1000.0
    p1 = O.plan_rebalance(tg, led.positions, px, led.cash, 150.0)
    day = pd.Timestamp('2027-01-04')
    for o in p1.sells:
        led.apply_sell(o.ticker, o.shares, o.ref_price, day)
    for o in p1.buys:                                 # worst case: every buy fills at its limit price
        led.apply_buy(o.ticker, o.shares, O.buy_limit(o.ref_price))
    assert led.settled_cash(day) >= -1e-9             # a full fill never takes settled cash negative
    p2 = O.plan_rebalance(tg, led.positions, px, led.cash, led.settled_cash(day))
    assert not p2.sells
    assert not p2.buys                                # nothing settled is left; the URI proceeds settle tomorrow
    assert set(p2.queue) == set(p1.queue)


# ---------------------------------------------------------------------------------------------
# Top-up days
# ---------------------------------------------------------------------------------------------
def test_topup_buys_queue_and_never_sells():
    tg = make_targets()
    px = prices_for(tg.index)
    p1 = O.plan_rebalance(tg, {}, px, cash=170.0, buy_budget=60.0)
    led = Ledger(positions={}, cash=170.0)
    for o in p1.buys:
        led.apply_buy(o.ticker, o.shares, o.ref_price)
    p2 = O.plan_topup(tg, p1.queue, led.positions | {'STRAY': 1.0}, px | {'STRAY': 5.0}, led.cash, buy_budget=led.cash)
    assert not p2.sells
    assert {o.ticker for o in p2.buys} <= set(p1.queue)
    assert spend_ok(p2, led.cash)
    for o in p2.buys:
        led.apply_buy(o.ticker, o.shares, o.ref_price)
    p3 = O.plan_topup(tg, p2.queue, led.positions, px, led.cash, buy_budget=max(led.cash, 0))
    assert not p3.buys                                # nothing left that's worth $1


def test_partial_fill_stays_queued_and_completes_next_day():
    tg = pd.Series({'X': 0.1, 'Y': 0.1, 'Z': 0.1})    # rest of the weight: cash
    px = {'X': 10.0, 'Y': 10.0, 'Z': 10.0}
    p1 = O.plan_rebalance(tg, {}, px, cash=100.0, buy_budget=12.0)
    assert [o.ticker for o in p1.buys] == ['X', 'Y']
    assert p1.buys[0].reason == 'to target' and p1.buys[1].reason.startswith('partial')
    assert set(p1.queue) == {'Y', 'Z'}
    led = Ledger(positions={}, cash=100.0)
    for o in p1.buys:
        led.apply_buy(o.ticker, o.shares, o.ref_price)
    p2 = O.plan_topup(tg, p1.queue, led.positions, px, led.cash, buy_budget=50.0)
    got = {o.ticker: o.notional for o in p2.buys}
    assert set(got) == {'Y', 'Z'}
    assert abs(got['Y'] + p1.buys[1].notional - 9.8) < 0.01 and abs(got['Z'] - 9.8) < 0.01


# ---------------------------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------------------------
def test_sale_settles_next_session_across_holiday():
    led = Ledger(positions={'URI': 0.1}, cash=0.0, cost_basis={'URI': 100.0})
    pnl = led.apply_sell('URI', 0.1, 1100.0, pd.Timestamp('2026-12-31'))
    assert abs(pnl - 10.0) < 1e-9 and 'URI' not in led.positions
    assert led.pending[0]['settles'] == '2027-01-04'               # Jan 1 holiday + weekend
    assert led.settled_cash('2026-12-31') == 0.0
    assert led.settled_cash('2027-01-04') == pytest.approx(110.0)
    led.settle('2027-01-04')
    assert led.pending == [] and led.cash == pytest.approx(110.0)


def test_never_sells_more_than_the_ledger_owns():
    led = Ledger(positions={'UBER': 0.3}, cash=0.0, cost_basis={'UBER': 18.0})
    led.apply_sell('UBER', 1.3, 60.0, pd.Timestamp('2027-01-04'))   # broker shows 1.3 incl. a personal share
    assert 'UBER' not in led.positions and led.cash == pytest.approx(18.0)


def test_reconcile_shrinks_but_never_grows():
    led = Ledger(positions={'AAA': 1.0, 'BBB': 2.0}, cost_basis={'AAA': 10.0, 'BBB': 20.0})
    msgs = led.reconcile({'AAA': 0.4, 'BBB': 5.0})                  # AAA partly sold by hand; BBB has personal extras
    assert led.positions == {'AAA': 0.4, 'BBB': 2.0}
    assert led.cost_basis['AAA'] == pytest.approx(4.0) and len(msgs) == 1


def test_init_from_real_snapshot_shape(tmp_path):
    snap = {'taken_at': '2026-12-24T19:42:00+00:00',
            'cash': {'settled_cash': -37.09, 'unsettled_cash': 95.63, 'cash_balance': 58.54},
            'positions': [{'symbol': 'URI', 'quantity': 0.00589, 'cost_price': 1142.95},
                          {'symbol': 'TEM', 'quantity': 2.0, 'cost_price': 68.19}]}
    led = Ledger.from_snapshot(snap, ['URI'], pd.Timestamp('2026-12-24'))
    assert led.positions == {'URI': 0.00589} and 'TEM' not in led.positions
    assert led.cash == pytest.approx(58.54)
    assert led.settled_cash('2026-12-24') == pytest.approx(-37.09)
    assert led.settled_cash('2026-12-28') == pytest.approx(58.54)  # next session after the Dec 24 half day
    with pytest.raises(ValueError):
        Ledger.from_snapshot(snap, ['NOPE'], pd.Timestamp('2026-12-24'))
    p = tmp_path / 'l.json'
    led.save(p)
    assert Ledger.load(p).positions == led.positions
