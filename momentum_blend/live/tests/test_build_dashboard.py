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
    start, fills, recs, divs = B.load_events(led, log)
    assert start['positions'] == {'OLD': 1.0} and start['cash'] == pytest.approx(50.0) and start['as_of'] == '2027-01-04'


def test_model_holds_targets_with_costs():
    tr = pd.DataFrame({'X': [10, 10, 11, 11.0], 'Y': [20, 20, 20, 22.0]}, index=DAYS)
    m = B.model_path({'2027-01': {'X': 0.5, 'Y': 0.5}}, tr, DAYS, 100.0, DAYS[0])
    assert m.iloc[0] == pytest.approx(100 * (1 - 0.0005))   # bought at the 1st close, 5 bps on 100% turnover
    assert m.iloc[3] / m.iloc[0] == pytest.approx(1.10)      # +10% on each half
