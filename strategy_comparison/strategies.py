"""Every strategy the repo has tested, re-expressed for the shared engine (engine.py).

Each function takes the data panels plus cost/settlement settings and returns an engine.Result.
Rules follow the original notebooks' specs (cited per function); the differences are deliberate
and the same for all strategies: daily bars instead of hourly for the daily-horizon strategies,
next-open execution, costs, T+1 settled cash, and long-only/no-margin enforcement.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from engine import Result, run_event_driven, run_target_weights


# ---------------------------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------------------------
class Daily:
    """Daily panels plus the derived series the strategies share."""

    def __init__(self, panels: dict, min_dollar_volume: float | None = None):
        self.O, self.H, self.L, self.C = (panels[k] for k in ['open', 'high', 'low', 'close'])
        # Point-in-time eligibility: a stock can only be *selected* by the monthly strategies on a
        # day when its trailing 60-day median dollar volume was at least `min_dollar_volume`. This
        # stops a universe chosen on today's liquidity from buying companies back when they were
        # small (a look-ahead bias). Held positions are still marked and sold normally.
        self.eligible = None
        if min_dollar_volume is not None and 'volume' in panels:
            dv = (panels['close'] * panels['volume']).rolling(60, min_periods=40).median()
            self.eligible = (dv >= min_dollar_volume).shift(1, fill_value=False)
        self.dates = self.C.index
        self.tickers = list(self.C.columns)
        self.Cf = self.C.ffill(limit=5)
        self.Of = self.O.where(self.O.notna(), self.Cf.shift(1))   # fallback only for marking
        self.session = np.arange(len(self.dates))
        month = self.dates.to_period('M')
        self.first_of_month = np.r_[True, month[1:] != month[:-1]]
        # Month-end closes. me_before[t] = position in ME of the last month-end strictly before day
        # t, so a rebalance on the first day of a month only sees completed months.
        is_last = np.r_[month[1:] != month[:-1], True]
        self.ME = self.Cf[is_last]
        last_me_idx = np.where(is_last)[0]
        self.me_before = np.searchsorted(last_me_idx, np.arange(len(self.dates)), side='left') - 1
        self.sma200 = self.Cf.rolling(200, min_periods=200).mean()
        self.sma20 = self.Cf.rolling(20, min_periods=20).mean()
        self.std20 = self.Cf.rolling(20, min_periods=20).std()
        self.ret = self.Cf.pct_change(fill_method=None)

    def me_return(self, t: int, back_end: int, back_start: int) -> pd.Series:
        """Return between month-ends (j - back_start) and (j - back_end), where j is the last
        month-end completed before day t. NaN where either price is missing."""
        j = self.me_before[t]
        if j - back_start < 0:
            return pd.Series(dtype=float)
        a, b = self.ME.iloc[j - back_start], self.ME.iloc[j - back_end]
        out = (b / a - 1).dropna()
        if self.eligible is not None:
            ok = self.eligible.iloc[t].reindex(out.index).fillna(False).astype(bool)
            out = out[ok]
        return out


def _ordered_weights(names: list[str], tickers: list[str], weight: float) -> dict:
    pos = {t: i for i, t in enumerate(tickers)}
    return {pos[n]: weight for n in names}


def _run_monthly(name, d: Daily, fn, cost, settle, start):
    return run_target_weights(name, d.Of, d.Cf, d.session, d.first_of_month, fn, cost, settle, start=start)


# ---------------------------------------------------------------------------------------------
# Monthly cross-sectional strategies
# ---------------------------------------------------------------------------------------------
def equal_weight_universe(d: Daily, cost=5.0, settle=1, start=0) -> Result:
    """Benchmark: every stock in the list, equal weight, rebalanced monthly (25% band)."""
    def fn(t, prev):
        names = d.Cf.iloc[t - 1].dropna().index.tolist() if t else []
        return _ordered_weights(names, d.tickers, 1 / len(names)) if names else None
    return _run_monthly('Equal-weight universe (monthly)', d, fn, cost, settle, start)


def momentum_12_1(d: Daily, cost=5.0, settle=1, start=0, top_n: int | None = None,
                  hold_n: int | None = None, name: str | None = None) -> Result:
    """momentum_strategy_ibkr_backtest.ipynb: rank by 12-1 momentum, buy the top 20%, keep holding
    while in the top 30%, equal weight, monthly. top_n/hold_n replace the percentages with fixed
    counts (for size-matched comparisons on a larger universe)."""
    def fn(t, prev):
        score = d.me_return(t, back_end=1, back_start=13).sort_values(ascending=False)
        if len(score) < 20:
            return {}
        n_buy = top_n or int(np.ceil(len(score) * 0.20))
        n_hold = hold_n or int(np.ceil(len(score) * 0.30))
        held = {d.tickers[k] for k in prev}
        keep = [n for n in score.index[:n_hold] if n in held]
        names = list(dict.fromkeys(list(score.index[:n_buy]) + keep))
        return _ordered_weights(names, d.tickers, 1 / len(names))
    return _run_monthly(name or '12-1 momentum (top 20%/hold 30%)', d, fn, cost, settle, start)


def momentum_trend_filter(d: Daily, cost=5.0, settle=1, start=0, short_pct=0.30, top_n=15) -> Result:
    """momentum_trend_filter_ibkr_backtest.ipynb: top 30% by 12-1 momentum, keep names above their
    200-day SMA, buy the top 15 at 1/15 each (unfilled slots stay in cash), monthly."""
    def fn(t, prev):
        score = d.me_return(t, back_end=1, back_start=13).sort_values(ascending=False)
        if len(score) < 20:
            return {}
        short = score.index[:int(np.ceil(len(score) * short_pct))]
        px, sma = d.Cf.iloc[t - 1], d.sma200.iloc[t - 1]
        names = [n for n in short if px[n] > sma[n]][:top_n]
        return _ordered_weights(names, d.tickers, 1 / top_n)
    return _run_monthly(f'Momentum + 200d trend filter (top {top_n})', d, fn, cost, settle, start)


def vol_adjusted_momentum(d: Daily, cost=5.0, settle=1, start=0, top_pct=0.20, vol_days=60,
                          top_n: int | None = None, exposure: np.ndarray | None = None,
                          daily_overlay: bool = False, vol_power: np.ndarray | None = None,
                          name: str | None = None) -> Result:
    """volatility_adjusted_momentum_ibkr_backtest.ipynb: score = 12-month return / 60-day realized
    vol, buy the top 20% equal weight, full monthly reset.

    Extensions (vix_and_universe.ipynb):
      top_n          hold a fixed number of names instead of a percentage of the universe.
      exposure[t]    fraction of NAV to invest at day t (0..1, known before t's open); the rest stays
                     in cash. Never above 1: no leverage.
      daily_overlay  re-apply `exposure` every day (default: only at the monthly rebalance).
      vol_power[t]   score = return / vol**p at a rebalance on day t (default p = 1). p = 0 is raw
                     12-month momentum; p = 2 penalizes volatile names harder.
    """
    vol60 = d.ret.rolling(vol_days, min_periods=vol_days).std() * np.sqrt(252)
    picks: dict = {}

    def fn(t, prev):
        e = 1.0 if exposure is None else float(np.clip(exposure[t], 0.0, 1.0))
        if d.first_of_month[t] or not picks:
            r12 = d.me_return(t, back_end=0, back_start=12)
            v = vol60.iloc[t - 1].reindex(r12.index)
            p = 1.0 if vol_power is None else float(vol_power[t])
            score = (r12 / v ** p).replace([np.inf, -np.inf], np.nan).dropna().sort_values(ascending=False)
            if len(score) < 20:
                return {}
            n = top_n if top_n else int(np.ceil(len(score) * top_pct))
            picks.clear()
            picks.update(_ordered_weights(list(score.index[:n]), d.tickers, 1 / n))
            picks['_e'] = None
        if picks.get('_e') == e and not d.first_of_month[t]:
            return None                         # nothing changed since the last call
        picks['_e'] = e
        return {k: w * e for k, w in picks.items() if k != '_e'}

    label = name or f'Volatility-adjusted momentum (top {top_n if top_n else f"{top_pct:.0%}"})'
    rebalance = np.ones(len(d.dates), bool) if daily_overlay else d.first_of_month
    return run_target_weights(label, d.Of, d.Cf, d.session, rebalance, fn, cost, settle, start=start)


def rs_rotation_monthly(d: Daily, cost=5.0, settle=1, start=0, lookback=3, top_n=10) -> Result:
    """relative_strength_rotation_ibkr_backtest.ipynb: top 10 by trailing 3-month return, equal
    weight, rebuilt monthly."""
    def fn(t, prev):
        score = d.me_return(t, back_end=0, back_start=lookback).sort_values(ascending=False)
        if len(score) < 15:
            return {}
        return _ordered_weights(list(score.index[:top_n]), d.tickers, 1 / top_n)
    return _run_monthly(f'Relative strength rotation, monthly (top {top_n}, {lookback}m)', d, fn, cost, settle, start)


# ---------------------------------------------------------------------------------------------
# Event-driven strategies (daily bars)
# ---------------------------------------------------------------------------------------------
def _arr(df):
    return df.to_numpy(float)


def breakout(d: Daily, cost=5.0, settle=1, start=0) -> Result:
    """breakout_trend_following_ibkr_backtest.ipynb: buy a close above the prior 55-day high, stop
    3x ATR(20) below entry (fixed), exit on a close below the prior 20-day low, max 15 positions,
    strongest breakouts first."""
    H, L, C = d.H.ffill(limit=5), d.L.ffill(limit=5), d.Cf
    dh55 = H.rolling(55, min_periods=55).max().shift(1)
    dl20 = L.rolling(20, min_periods=20).min().shift(1)
    prev_c = C.shift(1)
    tr = pd.concat([H - L, (H - prev_c).abs(), (L - prev_c).abs()]).groupby(level=0).max()
    atr = tr.rolling(20, min_periods=20).mean()
    strength = (C / dh55 - 1).where(C > dh55)
    entry_rank = _arr(strength.shift(1))
    exit_sig = (C < dl20).shift(1, fill_value=False).to_numpy(bool)
    atr_v = _arr(atr.shift(1))

    def stop_fn(t, k, px):
        a = atr_v[t, k]
        return px - 3 * a if np.isfinite(a) else np.nan
    return run_event_driven('Breakout / trend following (55/20, 3 ATR)', _arr(d.O), _arr(d.H), _arr(d.L), _arr(d.C),
                            d.dates, entry_rank, exit_sig, stop_fn, None, 15, cost, settle, start)


def wilder_rsi(C: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    ch = C.diff()
    gain = ch.clip(lower=0).ewm(alpha=1 / n, min_periods=n, adjust=False).mean()
    loss = (-ch.clip(upper=0)).ewm(alpha=1 / n, min_periods=n, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss)
    return rsi.where(loss != 0, 100.0).where(gain.notna())


def rsi_pullback(d: Daily, cost=5.0, settle=1, start=0) -> Result:
    """rsi_pullback_ibkr_backtest.ipynb: in a 200-day uptrend, arm when RSI(14) < 35; buy when price
    closes back above its 20-day SMA while armed (lowest RSI first); exit when RSI > 60 or +10%;
    the setup is cancelled if price closes below the 200-day SMA. Max 15 positions."""
    C = d.Cf
    rsi = wilder_rsi(C)
    up = (C > d.sma200).to_numpy()
    above20 = (C > d.sma20).to_numpy()
    rv = rsi.to_numpy()
    T, K = C.shape
    armed = np.zeros(K, bool)
    confirm = np.zeros((T, K), bool)
    for t in range(T):
        armed &= up[t]
        fire = armed & above20[t]
        confirm[t] = fire
        armed &= ~fire
        armed |= up[t] & (rv[t] < 35)
    entry_rank = np.where(confirm, -rv, np.nan)
    entry_rank = np.vstack([np.full((1, K), np.nan), entry_rank[:-1]])
    exit_sig = (rsi > 60).shift(1, fill_value=False).to_numpy(bool)
    return run_event_driven('RSI pullback in uptrend', _arr(d.O), _arr(d.H), _arr(d.L), _arr(d.C), d.dates,
                            entry_rank, exit_sig, None, 1.10, 15, cost, settle, start)


def zscore_reversion(d: Daily, cost=5.0, settle=1, start=0) -> Result:
    """zscore_mean_reversion_ibkr_backtest.ipynb: in a 200-day uptrend, buy when the 20-day Z-score
    is below -2 (most negative first); sell when Z > 0 (back at the 20-day mean). No stop. Max 15."""
    C = d.Cf
    z = (C - d.sma20) / d.std20
    sig = (C > d.sma200) & (z < -2)
    entry_rank = _arr((-z).where(sig).shift(1))
    exit_sig = (z > 0).shift(1, fill_value=False).to_numpy(bool)
    return run_event_driven('Z-score mean reversion in uptrend', _arr(d.O), _arr(d.H), _arr(d.L), _arr(d.C), d.dates,
                            entry_rank, exit_sig, None, None, 15, cost, settle, start)


# ---------------------------------------------------------------------------------------------
# Intraday strategies (hourly bars)
# ---------------------------------------------------------------------------------------------
def _hourly_setup(HC: pd.DataFrame):
    P = HC.ffill(limit=7)
    ny = P.index.tz_convert('America/New_York').tz_localize(None).normalize()
    session = pd.factorize(ny)[0]
    return P, session


def rs_rotation_intraday(HC: pd.DataFrame, cost=5.0, settle=1, start=0, lookback=6, every=2) -> Result:
    """relative_strength_rotation_intraday_backtest.ipynb / the live Webull script: top 10 by
    trailing 6-hourly-bar return, equal weight, re-ranked every 2 hourly bars."""
    P, session = _hourly_setup(HC)
    score = (P / P.shift(lookback) - 1).to_numpy()
    T = len(P)
    rebalance = (np.arange(T) % every == 0)
    tickers = list(P.columns)

    def fn(t, prev):
        s = score[t]
        ok = np.flatnonzero(np.isfinite(s))
        if len(ok) < 15:
            return None
        top = ok[np.argsort(-s[ok], kind='stable')][:10]
        return {int(k): 0.1 for k in top}
    return run_target_weights('Relative strength rotation, 2-hour (LIVE)', P, P, session, rebalance, fn,
                              cost, settle, start=start)


def momentum_trend_intraday(HC: pd.DataFrame, cost=5.0, settle=1, start=0) -> Result:
    """momentum_trend_filter_intraday_backtest.ipynb, chosen config: 96-bar momentum skipping the
    last 8 bars, top 30%, above the 200-trading-day SMA (1,400 bars), top 15 at 1/15, every 8 bars."""
    P, session = _hourly_setup(HC)
    score = (P.shift(8) / P.shift(104) - 1).to_numpy()
    above = (P > P.rolling(1400, min_periods=1400).mean()).to_numpy()
    T = len(P)
    rebalance = (np.arange(T) % 8 == 0)

    def fn(t, prev):
        s = score[t]
        ok = np.flatnonzero(np.isfinite(s))
        if len(ok) < 20:
            return {}
        ranked = ok[np.argsort(-s[ok], kind='stable')][:int(np.ceil(len(ok) * 0.30))]
        picks = [int(k) for k in ranked if above[t, k]][:15]
        return {k: 1 / 15 for k in picks}
    return run_target_weights('Momentum + trend filter, 8-hour', P, P, session, rebalance, fn,
                              cost, settle, start=start)


# ---------------------------------------------------------------------------------------------
# Buy and hold
# ---------------------------------------------------------------------------------------------
def buy_and_hold(price: pd.Series, name: str, cost=5.0, start_date=None) -> Result:
    p = price.dropna()
    if start_date is not None:
        p = p[p.index >= pd.Timestamp(start_date)]
    nav = p / p.iloc[0] * (1 - cost / 1e4)
    z = pd.Series(0.0, index=p.index)
    traded = z.copy(); traded.iloc[0] = 1.0
    return Result(name, nav, traded, z + 1, z + 1, z)


# ---------------------------------------------------------------------------------------------
# The live candidate: 50/50 momentum blend (momentum_blend/README.md)
# ---------------------------------------------------------------------------------------------
def blend_targets(d: Daily, t: int, vol60: pd.DataFrame, vam_top_n: int = 26, rs_top_n: int = 10,
                  rs_lookback: int = 3, w_vam: float = 0.5, exclude: set | None = None) -> tuple[dict, pd.Series, pd.Series]:
    """Target weights for a rebalance on day t, plus the two score series (for reporting).

    Sleeve A (w_vam of the account): volatility-adjusted momentum, 12-month return / 60-day vol, top vam_top_n.
    Sleeve B (1 - w_vam): relative strength rotation, trailing rs_lookback-month return, top rs_top_n.
    Each sleeve is equal weight inside itself; a stock picked by both gets both weights."""
    exclude = exclude or set()
    r12 = d.me_return(t, back_end=0, back_start=12)
    vam = (r12 / vol60.iloc[t - 1].reindex(r12.index)).replace([np.inf, -np.inf], np.nan).dropna()
    rs = d.me_return(t, back_end=0, back_start=rs_lookback)
    vam = vam.drop([x for x in exclude if x in vam.index]).sort_values(ascending=False)
    rs = rs.drop([x for x in exclude if x in rs.index]).sort_values(ascending=False)
    if len(vam) < 20 or len(rs) < 15:
        return {}, vam, rs
    pos = {tk: i for i, tk in enumerate(d.tickers)}
    w: dict = {}
    for tk in vam.index[:vam_top_n]:
        w[pos[tk]] = w.get(pos[tk], 0.0) + w_vam / vam_top_n
    for tk in rs.index[:rs_top_n]:
        w[pos[tk]] = w.get(pos[tk], 0.0) + (1 - w_vam) / rs_top_n
    w = dict(sorted(w.items(), key=lambda kv: -kv[1]))      # biggest targets get cash first
    return w, vam, rs


def momentum_blend(d: Daily, cost=5.0, settle=1, start=0, vam_top_n=26, rs_top_n=10, rs_lookback=3,
                   w_vam=0.5, name: str | None = None) -> Result:
    """One account, one combined target per month: 50% volatility-adjusted momentum (top 26) +
    50% relative strength rotation (top 10, 3-month return). Monthly, first trading day."""
    vol60 = d.ret.rolling(60, min_periods=60).std() * np.sqrt(252)

    def fn(t, prev):
        w, _, _ = blend_targets(d, t, vol60, vam_top_n, rs_top_n, rs_lookback, w_vam)
        return w
    return _run_monthly(name or f'Momentum blend ({w_vam:.0%} VAM top {vam_top_n} + {1 - w_vam:.0%} RS top {rs_top_n})',
                        d, fn, cost, settle, start)
