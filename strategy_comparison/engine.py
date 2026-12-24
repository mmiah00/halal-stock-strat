"""One backtest engine for every strategy in the repo, so they're compared on identical terms.

Rules applied to every strategy (this is what "realistic" and "halal" mean here):

- **Cash account, long only.** No shorting, no margin/leverage, buys can never exceed cash.
  Idle cash earns nothing (no interest), so time spent in cash is a real drag.
- **T+1 settlement.** Sale proceeds can't be spent until the next session, which matches the live
  Webull script's settled-cash-only rule (it avoids good-faith violations). Buys that can't be
  funded yet wait as "pending" and fill once cash settles.
- **Costs per side.** Every buy and every sell pays `bps_per_side` on the traded notional. That
  stands in for half the bid/ask spread, slippage against the quote, and regulatory fees
  (Webull charges no commission). Stops gapping through their price fill at the open, not the stop.
- **No look-ahead.** Daily strategies decide on the previous session's close and trade at today's
  open. Intraday strategies decide on a bar's close and trade at that bar's close (the live
  script ranks on ~16-minute-old bars and fills immediately, which this approximates).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------------------------
class CashAccount:
    def __init__(self, n_assets: int, bps_per_side: float, settle_lag: int = 1):
        self.shares = np.zeros(n_assets)
        self.settled = 1.0
        self.pending: dict[int, float] = {}   # session index -> proceeds settling that session
        self.c = bps_per_side / 1e4
        self.lag = settle_lag
        self.session = -1
        self.traded = 0.0                     # notional traded since last reset (both sides)
        self.costs_paid = 0.0

    def new_session(self, s: int) -> None:
        self.session = s
        for k in [k for k in self.pending if k <= s]:
            self.settled += self.pending.pop(k)

    def unsettled(self) -> float:
        return sum(self.pending.values())

    def holdings_value(self, px: np.ndarray) -> np.ndarray:
        return np.where(self.shares > 0, self.shares * np.nan_to_num(px), 0.0)

    def nav(self, px: np.ndarray) -> float:
        return self.settled + self.unsettled() + self.holdings_value(px).sum()

    def sell(self, k: int, px: float, frac: float = 1.0) -> None:
        q = self.shares[k] * frac
        if q <= 0 or not np.isfinite(px):
            return
        gross = q * px
        self.shares[k] -= q
        if frac >= 1.0:
            self.shares[k] = 0.0
        fee = gross * self.c
        self.traded += gross
        self.costs_paid += fee
        if self.lag == 0:
            self.settled += gross - fee
        else:
            due = self.session + self.lag
            self.pending[due] = self.pending.get(due, 0.0) + gross - fee

    def buy(self, k: int, dollars: float, px: float) -> float:
        spend = min(dollars, self.settled)
        if spend <= 1e-9 or not np.isfinite(px) or px <= 0:
            return 0.0
        self.settled -= spend
        fee = spend * self.c
        self.shares[k] += (spend - fee) / px
        self.traded += spend
        self.costs_paid += fee
        return spend


@dataclass
class Result:
    name: str
    nav: pd.Series                         # end-of-session NAV, starts at 1
    traded: pd.Series                      # notional traded per session / NAV
    n_held: pd.Series                      # positions held at session end
    invested: pd.Series                    # fraction of NAV in stocks at session end
    costs: pd.Series                       # costs paid per session / NAV
    trades: list = field(default_factory=list)


# ---------------------------------------------------------------------------------------------
# Target-weight strategies (cross-sectional, calendar rebalanced)
# ---------------------------------------------------------------------------------------------
def run_target_weights(name: str, exec_px: pd.DataFrame, mark_px: pd.DataFrame, session: np.ndarray,
                       rebalance: np.ndarray, target_fn, bps_per_side: float, settle_lag: int = 1,
                       band: float = 0.25, start: int = 0) -> Result:
    """Generic calendar-rebalanced, target-weight simulation.

    target_fn(t, prev_target) -> dict {asset index: weight} in priority order (best first), or None
    to keep the previous target. Called only on rebalance bars, using information available before
    trading at bar t. Weights may sum to less than 1 (the rest stays in cash).

    On a rebalance bar: sell names that left the target, trim names more than `band` (relative)
    over target, and queue buys for names more than `band` under target. Queued buys execute as
    settled cash allows, on that bar or later ones, until the next rebalance replaces the queue.
    """
    E = exec_px.to_numpy(float)
    M = mark_px.to_numpy(float)
    T, K = E.shape
    acct = CashAccount(K, bps_per_side, settle_lag)
    target: dict[int, float] = {}
    queue: dict[int, float] = {}
    nav = np.full(T, np.nan); traded = np.zeros(T); n_held = np.zeros(T); invested = np.zeros(T); costs = np.zeros(T)
    for t in range(start, T):
        acct.new_session(session[t])
        px = E[t]
        acct.traded = 0.0; acct.costs_paid = 0.0
        if rebalance[t]:
            new = target_fn(t, target)
            if new is not None:
                target = new
                nav_now = acct.nav(px)
                hv = acct.holdings_value(px)
                for k in np.flatnonzero(acct.shares > 0):
                    if not np.isfinite(px[k]):
                        continue
                    tgt = target.get(k, 0.0)
                    w = hv[k] / nav_now
                    if tgt == 0.0:
                        acct.sell(k, px[k])
                    elif w > tgt * (1 + band):
                        acct.sell(k, px[k], frac=1 - tgt / w)
                queue = {}
                hv = acct.holdings_value(px)
                for k, tgt in target.items():
                    if hv[k] / nav_now < tgt * (1 - band):
                        queue[k] = tgt
        if queue and acct.settled > 1e-9:
            nav_now = acct.nav(px)
            hv = acct.holdings_value(px)
            for k in list(queue):
                if not np.isfinite(px[k]):
                    continue
                need = queue[k] * nav_now - hv[k]
                spent = acct.buy(k, need, px[k]) if need > 0 else 0.0
                if spent >= need - 1e-9:
                    queue.pop(k)
                if acct.settled <= 1e-9:
                    break
        m = acct.nav(M[t])
        nav[t] = m
        traded[t] = acct.traded / m
        costs[t] = acct.costs_paid / m
        n_held[t] = (acct.shares > 0).sum()
        invested[t] = acct.holdings_value(M[t]).sum() / m
    idx = mark_px.index
    return Result(name, pd.Series(nav, idx), pd.Series(traded, idx), pd.Series(n_held, idx),
                  pd.Series(invested, idx), pd.Series(costs, idx))


# ---------------------------------------------------------------------------------------------
# Event-driven strategies (per-stock entry/exit rules, daily bars)
# ---------------------------------------------------------------------------------------------
def run_event_driven(name: str, o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, index,
                     entry_rank: np.ndarray, exit_signal: np.ndarray, stop_level_fn=None,
                     target_mult: float | None = None, max_positions: int = 15,
                     bps_per_side: float = 5.0, settle_lag: int = 1, start: int = 0,
                     on_entry=None) -> Result:
    """Daily event-driven simulation.

    entry_rank[t, k]: finite score if stock k signalled an entry on the close of t-1 (higher =
        better, gets slots first); NaN otherwise. Already shifted so row t is actionable at t's open.
    exit_signal[t, k]: True if a held stock should be sold at t's open (signal from t-1's close).
    stop_level_fn(t, k, entry_px) -> protective stop price set at entry (or None).
    target_mult: resting take-profit at entry_px * target_mult, filled during the day.
    Each entry is sized at NAV / max_positions, limited by settled cash.
    """
    T, K = c.shape
    acct = CashAccount(K, bps_per_side, settle_lag)
    stop = np.full(K, np.nan); tp = np.full(K, np.nan); entry_px = np.full(K, np.nan); entry_t = np.zeros(K, int)
    nav = np.full(T, np.nan); traded = np.zeros(T); n_held = np.zeros(T); invested = np.zeros(T); costs = np.zeros(T)
    trades = []
    mark = pd.DataFrame(c).ffill().to_numpy()
    for t in range(start, T):
        acct.new_session(t)
        acct.traded = 0.0; acct.costs_paid = 0.0
        held = acct.shares > 0

        def close_out(k, px, why):
            trades.append((index[entry_t[k]], index[t], k, entry_px[k], px, why))
            acct.sell(k, px)
            stop[k] = tp[k] = entry_px[k] = np.nan

        # 1. Exits signalled by yesterday's close, at today's open.
        for k in np.flatnonzero(held & exit_signal[t]):
            if np.isfinite(o[t, k]):
                close_out(k, o[t, k], 'signal')
        # 2. Entries at today's open, best-ranked first, NAV/max_positions each.
        held = acct.shares > 0
        free = max_positions - held.sum()
        if free > 0:
            cand = np.flatnonzero(np.isfinite(entry_rank[t]) & ~held & np.isfinite(o[t]))
            cand = cand[np.argsort(-entry_rank[t, cand], kind='stable')][:free]
            if len(cand):
                size = acct.nav(np.where(np.isfinite(o[t]), o[t], mark[t - 1] if t else o[t])) / max_positions
                for k in cand:
                    spent = acct.buy(k, size, o[t, k])
                    if spent <= 0:
                        break
                    entry_px[k] = o[t, k]; entry_t[k] = t
                    stop[k] = stop_level_fn(t, k, o[t, k]) if stop_level_fn else np.nan
                    tp[k] = o[t, k] * target_mult if target_mult else np.nan
                    if on_entry:
                        on_entry(t, k)
        # 3. Resting stop / take-profit orders during the session.
        held = acct.shares > 0
        for k in np.flatnonzero(held):
            if not np.isfinite(o[t, k]):
                continue
            if np.isfinite(stop[k]) and l[t, k] <= stop[k]:
                close_out(k, min(o[t, k], stop[k]), 'stop')
            elif np.isfinite(tp[k]) and h[t, k] >= tp[k]:
                close_out(k, max(o[t, k], tp[k]), 'target')
        m = acct.nav(mark[t])
        nav[t] = m
        traded[t] = acct.traded / m
        costs[t] = acct.costs_paid / m
        n_held[t] = (acct.shares > 0).sum()
        invested[t] = acct.holdings_value(mark[t]).sum() / m
    idx = pd.Index(index)
    return Result(name, pd.Series(nav, idx), pd.Series(traded, idx), pd.Series(n_held, idx),
                  pd.Series(invested, idx), pd.Series(costs, idx), trades)


# ---------------------------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------------------------
def daily_nav(res: Result) -> pd.Series:
    """End-of-session NAV (collapses intraday bars to one value per date)."""
    s = res.nav.dropna()
    if isinstance(s.index, pd.DatetimeIndex) and s.index.tz is not None:
        d = s.index.tz_convert('America/New_York').tz_localize(None).normalize()
        s = s.groupby(d).last()
    return s


def daily_series(res: Result, attr: str, how: str = 'sum') -> pd.Series:
    s = getattr(res, attr).loc[res.nav.dropna().index]
    if isinstance(s.index, pd.DatetimeIndex) and s.index.tz is not None:
        d = s.index.tz_convert('America/New_York').tz_localize(None).normalize()
        s = getattr(s.groupby(d), how)()
    return s


def stats(nav: pd.Series, start=None, end=None, traded: pd.Series | None = None,
          invested: pd.Series | None = None) -> dict:
    nav = nav.dropna()
    if start is not None:
        nav = nav[nav.index >= pd.Timestamp(start)]
    if end is not None:
        nav = nav[nav.index <= pd.Timestamp(end)]
    if len(nav) < 5:
        return {}
    r = nav.pct_change().dropna()
    years = len(r) / 252
    total = nav.iloc[-1] / nav.iloc[0] - 1
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 else np.nan
    vol = r.std() * np.sqrt(252)
    downside = r[r < 0].std() * np.sqrt(252)
    dd = nav / nav.cummax() - 1
    out = {
        'CAGR %': cagr * 100,
        'total %': total * 100,
        'vol %': vol * 100,
        'Sharpe': r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else np.nan,
        'Sortino': r.mean() * 252 / downside if downside > 0 else np.nan,
        'max DD %': dd.min() * 100,
    }
    out['Calmar'] = cagr * 100 / abs(out['max DD %']) if out['max DD %'] < 0 else np.nan
    if traded is not None:
        tr = traded.reindex(r.index).fillna(0)
        out['turnover/yr'] = tr.sum() / years / 2      # one-sided: 1.0 = whole book replaced once
    if invested is not None:
        out['avg invested %'] = invested.reindex(r.index).mean() * 100
    return out
