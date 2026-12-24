"""Tests for blend_signal.py (LIVE_SETUP_PLAN.md, Step 2).

Offline tests use the backtest's cached panel (strategy_comparison/data/alpaca_expanded_tr.parquet,
built by momentum_blend_backtest.ipynb) and are skipped if it's missing. The online parity test
fetches fresh Alpaca data and runs only with BLEND_ONLINE_TESTS=1.

    pytest momentum_blend/live/tests -q
    BLEND_ONLINE_TESTS=1 pytest momentum_blend/live/tests -q -k online
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

LIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIVE))
import blend_signal as B   # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

S, dl = B.S, B.dl
CACHE = dl.CACHE / 'alpaca_expanded_tr.parquet'
needs_cache = pytest.mark.skipif(not CACHE.exists(), reason='backtest cache missing; run momentum_blend_backtest.ipynb')


@pytest.fixture(scope='module')
def panels():
    uni = B.load_universe()
    p = dl.load_alpaca_panel(uni, 'expanded_tr', adjustment='all')
    cols = [t for t in uni if t in p['close'].columns]
    return {k: v[cols] for k, v in p.items()}


@pytest.fixture(scope='module')
def backtest(panels):
    d = S.Daily(panels, min_dollar_volume=B.MIN_DOLLAR_VOLUME)
    vol60 = d.ret.rolling(B.VOL_DAYS, min_periods=B.VOL_DAYS).std() * np.sqrt(252)
    return d, vol60


def _rebalance_days(d, n):
    return [i for i in np.flatnonzero(d.first_of_month) if i > 300][-n:]


def _bt_targets(d, vol60, t, exclude=None):
    w, vam, rs = S.blend_targets(d, t, vol60, B.VAM_TOP_N, B.RS_TOP_N, B.RS_LOOKBACK_MONTHS, B.W_VAM, exclude)
    return pd.Series({d.tickers[k]: v for k, v in w.items()}), vam, rs


# ---------------------------------------------------------------------------------------------
# Parity: the live path (data window + placeholder row) must reproduce the backtest exactly
# ---------------------------------------------------------------------------------------------
@needs_cache
def test_parity_last_24_rebalances(panels, backtest):
    d, vol60 = backtest
    mismatches = []
    for t in _rebalance_days(d, 24):
        day = d.dates[t]
        bt, _, _ = _bt_targets(d, vol60, t)
        sig = B.compute_signal(B.window(panels, day), day)
        assert sig.ok, f'{day.date()}: {sig.reason}'
        live = sig.targets
        if set(bt.index) != set(live.index) or not np.allclose(bt.sort_index(), live.sort_index()):
            mismatches.append((day.date(), sorted(set(bt.index) ^ set(live.index))))
    assert not mismatches, f'live picks differ from the backtest: {mismatches}'


@needs_cache
def test_parity_with_exclusions(panels, backtest):
    d, vol60 = backtest
    t = _rebalance_days(d, 1)[0]
    day = d.dates[t]
    bt0, _, rs0 = _bt_targets(d, vol60, t)
    veto = {rs0.index[0], 'PLTR'}
    bt, _, _ = _bt_targets(d, vol60, t, veto)
    sig = B.compute_signal(B.window(panels, day), day, exclude=veto)
    assert set(bt.index) == set(sig.targets.index)
    assert np.allclose(bt.sort_index(), sig.targets.sort_index())


# ---------------------------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------------------------
@needs_cache
def test_weights_and_sleeve_sizes(panels, backtest):
    d, _ = backtest
    for t in _rebalance_days(d, 6):
        sig = B.compute_signal(B.window(panels, d.dates[t]), d.dates[t])
        assert abs(sig.targets.sum() - 1) < 1e-9
        pt = sig.picks_table()
        n_a = (pt.sleeve.isin(['A', 'both'])).sum(); n_b = (pt.sleeve.isin(['B', 'both'])).sum()
        assert (n_a, n_b) == (B.VAM_TOP_N, B.RS_TOP_N)
        both = pt[pt.sleeve == 'both']
        assert np.allclose(both.weight, B.W_VAM / B.VAM_TOP_N + (1 - B.W_VAM) / B.RS_TOP_N)
        assert np.allclose(pt[pt.sleeve == 'A'].weight, B.W_VAM / B.VAM_TOP_N)
        assert np.allclose(pt[pt.sleeve == 'B'].weight, (1 - B.W_VAM) / B.RS_TOP_N)


@needs_cache
def test_vetoed_pick_is_replaced_by_next_ranked(panels, backtest):
    d, _ = backtest
    day = d.dates[_rebalance_days(d, 1)[0]]
    base = B.compute_signal(B.window(panels, day), day)
    top_b = base.sleeve_b.ticker.iloc[0]
    eleventh_b = base.sleeve_b.ticker.iloc[B.RS_TOP_N]
    top_a = base.sleeve_a.ticker.iloc[0]
    twenty7th_a = base.sleeve_a.ticker.iloc[B.VAM_TOP_N]
    veto = {top_b, top_a}
    sig = B.compute_signal(B.window(panels, day), day, exclude=veto)
    assert sig.ok and not (veto & set(sig.targets.index))
    assert eleventh_b in set(sig.sleeve_b.ticker.iloc[:B.RS_TOP_N])
    assert twenty7th_a in set(sig.sleeve_a.ticker.iloc[:B.VAM_TOP_N])
    assert set(sig.excluded_hits) == veto
    assert abs(sig.targets.sum() - 1) < 1e-9          # fully invested: the slots were refilled


@needs_cache
def test_recent_listing_not_scored_by_12m_sleeve(panels, backtest):
    d, _ = backtest
    day = d.dates[_rebalance_days(d, 1)[0]]
    sig = B.compute_signal(B.window(panels, day), day, n_reserves=10_000)
    first = panels['close'].apply(lambda s: s.first_valid_index())
    base_me = sig.data_through - pd.DateOffset(months=12)
    young = set(first[first > base_me].index)
    assert young, 'expected some stocks listed within the last 12 months'
    assert not (young & set(sig.sleeve_a.ticker))


@needs_cache
def test_illiquid_stock_cannot_be_picked(panels, backtest):
    d, _ = backtest
    day = d.dates[_rebalance_days(d, 1)[0]]
    w = B.window(panels, day)
    target = B.compute_signal(w, day).targets.index[0]
    w2 = {k: v.copy() for k, v in w.items()}
    w2['volume'].loc[w2['volume'].index[-80]:, target] = 1.0     # dollar volume collapses
    assert target not in B.compute_signal(w2, day).targets.index


@needs_cache
def test_stale_data_refused(panels, backtest):
    d, _ = backtest
    day = d.dates[_rebalance_days(d, 1)[0]]
    w = B.window(panels, day)
    w = {k: v.iloc[:-3] for k, v in w.items()}        # data ends 3 sessions early
    sig = B.compute_signal(w, day)
    assert not sig.ok and 'stale' in sig.reason


@needs_cache
def test_thin_universe_refused(panels, backtest):
    d, _ = backtest
    day = d.dates[_rebalance_days(d, 1)[0]]
    w = {k: v.iloc[:, :12] for k, v in B.window(panels, day).items()}
    sig = B.compute_signal(w, day)
    assert not sig.ok and 'too few' in sig.reason


@needs_cache
def test_corporate_action_fixes_applied(panels):
    r = panels['close'].pct_change(fill_method=None)
    assert r.loc['2026-10-01', 'CTVA'] > -0.2            # spin-off, not a crash (adjustment='all')
    assert r.loc['2026-02-02', 'AZN'] < 0.2              # ADR -> ordinary share conversion
    assert panels['close']['SN'].first_valid_index() >= pd.Timestamp('2023-07-31')   # not Sanchez Energy


def test_sanity_flags_detects_jumps():
    idx = pd.bdate_range('2026-01-01', periods=5)
    close = pd.DataFrame({'AAA': [10, 10, 25, 25, 25], 'BBB': [10, 10, 10, 4, 4], 'CCC': [10, 11, 12, 13, 14]},
                         index=idx, dtype=float)
    f = B.sanity_flags({'close': close})
    assert set(f.ticker) == {'AAA', 'BBB'}


def test_load_exclude(tmp_path):
    p = tmp_path / 'EXCLUDE.txt'
    p.write_text('# header\nPLTR   # comment\n\n msft \n')
    assert B.load_exclude(p) == {'PLTR', 'MSFT'}


def test_universe_file():
    uni = B.load_universe()
    assert len(uni) == len(set(uni)) == 454
    assert 'PLTR' not in uni


# ---------------------------------------------------------------------------------------------
# Online: fresh Alpaca data through the live fetch path vs the backtest cache
# ---------------------------------------------------------------------------------------------
@pytest.mark.skipif(os.environ.get('BLEND_ONLINE_TESTS') != '1', reason='set BLEND_ONLINE_TESTS=1 to hit Alpaca')
@needs_cache
def test_online_fetch_matches_cache(panels):
    data_through = min(dl.last_completed_session().normalize(), panels['close'].index.max())
    reb = B.next_session(data_through)
    fresh = B.fetch_daily_bars(B.load_universe(), data_through)
    live = B.compute_signal(fresh, reb)
    cached = B.compute_signal(B.window(panels, reb), reb)
    assert live.ok and cached.ok
    diff = sorted(set(live.targets.index) ^ set(cached.targets.index))
    assert not diff, f'fresh-data picks differ from cache picks: {diff}'
