"""Tests for build_dashboard.py's history rebuild (no network)."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_dashboard as B   # noqa: E402
from blend_ledger import Ledger   # noqa: E402

pytestmark = pytest.mark.filterwarnings('ignore::DeprecationWarning')
DAYS = pd.DatetimeIndex(['2027-01-04', '2027-01-05', '2027-01-06', '2027-01-07'])


def _fills(rows):
    return pd.DataFrame(rows, columns=['date', 'ticker', 'side', 'qty', 'price', 'fee']).assign(date=lambda d: pd.to_datetime(d['date']))


def test_rebuild_ends_at_the_ledger_and_values_daily():
    start = {'as_of': '2027-01-04', 'positions': {'OLD': 1.0}, 'cash': 50.0}
    fills = _fills([('2027-01-05', 'OLD', 'SELL', 1.0, 100.0, 0.0), ('2027-01-05', 'NEW', 'BUY', 2.0, 70.0, 0.1)])
    px = pd.DataFrame({'OLD': [100, 101, 102, 103.0], 'NEW': [70, 70, 75, 80.0]}, index=DAYS)
    hist, pos, cash = B.rebuild(start, fills, [], [], px, DAYS)
    assert pos == {'NEW': 2.0} and cash == pytest.approx(50 + 100 - 140.1)
    assert list(hist['nav'].round(2)) == [150.0, 149.9, 159.9, 169.9]


def test_manual_sale_is_a_flow_not_a_loss():
    start = {'as_of': '2027-01-04', 'positions': {'A': 2.0}, 'cash': 0.0}
    recs = [{'date': pd.Timestamp('2027-01-05'), 'ticker': 'A', 'removed': 1.0}]   # you sold 1 share by hand
    px = pd.DataFrame({'A': [50, 50, 55, 55.0]}, index=DAYS)
    hist, pos, _ = B.rebuild(start, _fills([]), recs, [], px, DAYS)
    assert pos == {'A': 1.0}
    idx = B.twr_index(hist['nav'], hist['flow'])
    assert idx.iloc[1] == pytest.approx(1.0)            # NAV halved, but the return that day is 0%
    assert idx.iloc[2] == pytest.approx(1.1)            # then the stock's +10%


def test_back_out_matches_forward():
    led = Ledger(positions={'NEW': 2.0}, cash=9.9, notes=[])
    log = pd.DataFrame([{'mode': 'fill', 'date': '2027-01-05', 'ticker': 'OLD', 'side': 'SELL', 'filled_qty': 1.0, 'filled_price': 100.0, 'fee': 0.0},
                        {'mode': 'fill', 'date': '2027-01-05', 'ticker': 'NEW', 'side': 'BUY', 'filled_qty': 2.0, 'filled_price': 70.0, 'fee': 0.1}])
    start, fills, recs, divs, flows = B.load_events(led, log)
    assert start['positions'] == {'OLD': 1.0} and start['cash'] == pytest.approx(50.0) and start['as_of'] == '2027-01-04'


def test_model_holds_targets_with_costs():
    tr = pd.DataFrame({'X': [10, 10, 11, 11.0], 'Y': [20, 20, 20, 22.0]}, index=DAYS)
    m = B.model_path({'2027-01': {'X': 0.5, 'Y': 0.5}}, tr, DAYS, 100.0, DAYS[0])
    assert m.iloc[0] == pytest.approx(100 * (1 - 0.0005))   # bought at the 1st close, 5 bps on 100% turnover
    assert m.iloc[3] / m.iloc[0] == pytest.approx(1.10)      # +10% on each half


def test_public_view_leaks_no_amounts():
    """The Pages build must carry no dollar amounts, share counts or cash: only percentages and growth of 100."""
    secret = [1234.56, 7.25, 987.65, 4321.09, 55.5]       # NAV, shares, cash, P&L $, position value
    full = {
        'built': '2027-01-05 17:00 ET', 'data_through': '2027-01-05',
        'summary': {'start_date': '2027-01-04', 'since_start': 0.012, 'model': 0.015, 'spy': 0.01, 'spus': 0.009,
                    'max_dd': -0.02, 'invested': 0.97, 'n_positions': 1, 'month': '2027-01', 'queued': 0,
                    'last_trade': '2027-01-04', 'start_value': 1234.56, 'nav': 1249.37, 'cash': 987.65,
                    'pnl': 4321.09},
        'chart': {'dates': ['2027-01-04', '2027-01-05'],
                  'series': [{'name': 'Blend (live)', 'var': '--series-1', 'values': [1234.56, 1249.37]},
                             {'name': 'SPY', 'var': '--series-3', 'values': [1234.56, 1246.9]}]},
        'alloc': [{'name': 'Sleeve A', 'value': 987.65}, {'name': 'Cash', 'value': 55.5}],
        'positions': [{'ticker': 'AAA', 'sleeve': 'A', 'shares': 7.25, 'value': 55.5, 'weight': 0.0444,
                       'target': 0.0192, 'pnl': 4321.09, 'pnl_pct': 0.031, 'cost': 1234.56}],
        'trades': [{'date': '2027-01-04', 'mode': 'live', 'side': 'BUY', 'ticker': 'AAA', 'shares': 7.25,
                    'limit': 7.66, 'avg': 7.65, 'status': 'filled', 'reason': 'rebalance', 'value': 55.5}],
        'monthly': [], 'monthly_cols': [], 'notes': ['cash 987.65'], 'issues': ['NAV off by $4321.09'],
    }
    pub = B.public_view(full)
    text = __import__('json').dumps(pub)
    for v in secret + [1249.37]:
        assert str(v) not in text, v
    assert '$' not in text
    assert pub['chart']['series'][0]['values'][0] == 100.0
    assert set(pub['positions'][0]) == {'ticker', 'sleeve', 'held', 'weight', 'target', 'pnl_pct'}
    assert set(pub['trades'][0]) == {'date', 'mode', 'side', 'ticker', 'limit', 'avg', 'status', 'reason'}
    assert pytest.approx(sum(a['value'] for a in pub['alloc'])) == 1.0


def test_withdrawal_is_a_flow_not_a_loss_and_holidays_land_on_a_session():
    start = {'as_of': '2027-01-04', 'positions': {'A': 1.0}, 'cash': 100.0}
    px = pd.DataFrame({'A': [50, 50, 55, 55.0]}, index=DAYS)
    flows = [{'date': pd.Timestamp('2027-01-09'), 'amount': -10.0}]       # a Saturday: counts at Fri Jan 7's close
    hist, pos, cash = B.rebuild(start, _fills([]), [], [], px, DAYS, flows)
    assert cash == pytest.approx(90.0) and hist['flow'].iloc[-1] == pytest.approx(-10.0)
    idx = B.twr_index(hist['nav'], hist['flow'])
    assert idx.iloc[-1] == pytest.approx(idx.iloc[-2])                    # $10 out that day is not a loss
    assert B._on_session(pd.Timestamp('2027-01-04'), DAYS, pd.Timestamp('2027-01-04')) == DAYS[1]   # never the start day


def test_ledger_cash_flow_and_back_out():
    led = Ledger(positions={}, cash=20.0, notes=[])
    led.cash_flow(-3.86, note='bought 3 XRX personally', when='2027-01-05T21:00:00+00:00', as_of='2027-01-05')
    assert led.cash == pytest.approx(16.14) and led.notes[-1]['cash_flow'] == -3.86
    with pytest.raises(ValueError):
        led.cash_flow(-100.0, as_of='2027-01-05')                          # more than the settled cash
    log = pd.DataFrame(columns=['mode', 'date', 'ticker', 'side', 'filled_qty', 'filled_price', 'fee'])
    start, fills, recs, divs, flows = B.load_events(Ledger(positions={}, cash=16.14, notes=[led.notes[-1]],
                                                            created='2027-01-04T21:00:00+00:00'), log)
    assert start['cash'] == pytest.approx(20.0) and flows[0]['amount'] == -3.86
