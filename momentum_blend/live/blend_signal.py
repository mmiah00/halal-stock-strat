"""Signal module for the 50/50 momentum blend (LIVE_SETUP_PLAN.md, Step 2).

Pure functions, no broker access. Given daily bars, it returns the month's target portfolio:
  - sleeve A (50%): top 26 by 12-month return / 60-day annualized volatility, 1/52 each;
  - sleeve B (50%): top 10 by 3-month return, 1/20 each;
  - a stock in both gets both weights; only stocks whose 60-day median dollar volume is
    >= $100M can be picked; tickers in EXCLUDE.txt are dropped before ranking, so the
    next-ranked stock takes the slot.

Parity with the backtest is by construction: the scores and weights come from the very same
code the backtest runs (`strategies.Daily` + `strategies.blend_targets`), fed the same kind of
data (Alpaca SIP daily bars, adjustment='all', cleaned by `data_loader.clean_corporate_actions`).
The live-specific part is only the data window and a placeholder row for the rebalance day, and
tests/test_blend_signal.py checks that this reproduces the backtest's picks exactly.

Usage:
    python momentum_blend/live/blend_signal.py                 # picks for the next rebalance
    python momentum_blend/live/blend_signal.py --date 2027-01-04
    python momentum_blend/live/blend_signal.py --save          # also write picks/blend_picks_YYYY-MM.csv
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
BLEND_DIR = HERE.parent
REPO = BLEND_DIR.parent
sys.path.insert(0, str(REPO / 'strategy_comparison'))
import data_loader as dl          # noqa: E402  (Alpaca fetch + corporate-action cleaning)
import strategies as S            # noqa: E402  (Daily, blend_targets: the backtest's own code)

UNIVERSE_PATH = BLEND_DIR / 'universe.csv'
EXCLUDE_PATH = BLEND_DIR / 'EXCLUDE.txt'
PICKS_DIR = HERE / 'picks'

# Strategy parameters: identical to the backtest (momentum_blend_backtest.ipynb).
VAM_TOP_N = 26
RS_TOP_N = 10
RS_LOOKBACK_MONTHS = 3
W_VAM = 0.5
VOL_DAYS = 60
MIN_DOLLAR_VOLUME = 100e6

# Calendar days of history to fetch: 12 month-ends back from the last month-end, plus the
# 60-day volatility and liquidity windows, plus slack. Tested in tests/test_blend_signal.py.
HISTORY_DAYS = 460

# One-day moves beyond these are flagged for a human look before money follows them (a data
# error such as a reused ticker, or a real event such as a biotech trial result).
JUMP_UP, JUMP_DOWN = 1.00, -0.55


# ---------------------------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------------------------
def load_universe(path: Path = UNIVERSE_PATH) -> list[str]:
    return pd.read_csv(path)['Ticker'].astype(str).str.strip().tolist()


def load_exclude(path: Path = EXCLUDE_PATH) -> set[str]:
    """One ticker per line; anything after '#' is a comment."""
    out = set()
    if path.exists():
        for line in path.read_text().splitlines():
            t = line.split('#', 1)[0].strip().upper()
            if t:
                out.add(t)
    return out


def nyse_sessions(start, end) -> pd.DatetimeIndex:
    import pandas_market_calendars as mcal
    sched = mcal.get_calendar('NYSE').schedule(start_date=pd.Timestamp(start), end_date=pd.Timestamp(end))
    return pd.DatetimeIndex(sched.index).normalize()


def previous_session(day) -> pd.Timestamp:
    """The NYSE session immediately before `day`."""
    day = pd.Timestamp(day).normalize()
    s = nyse_sessions(day - pd.Timedelta(days=10), day - pd.Timedelta(days=1))
    return s[-1]


def next_session(day) -> pd.Timestamp:
    """The first NYSE session strictly after `day`."""
    day = pd.Timestamp(day).normalize()
    s = nyse_sessions(day + pd.Timedelta(days=1), day + pd.Timedelta(days=10))
    return s[0]


def fetch_daily_bars(tickers: list[str], data_through, history_days: int = HISTORY_DAYS) -> dict:
    """Alpaca SIP daily bars ending at `data_through` (a completed session), adjusted for splits,
    dividends and spin-offs, cleaned like the backtest's data. Returns OHLCV panels."""
    data_through = pd.Timestamp(data_through).normalize()
    start = (data_through - pd.Timedelta(days=history_days)).strftime('%Y-%m-%d')
    end = (data_through + pd.Timedelta(days=1)).tz_localize('America/New_York')
    bars = dl._fetch_alpaca_daily(sorted(set(tickers)), start, end, adjustment='all')
    if not bars:
        raise RuntimeError('Alpaca returned no bars')
    long = pd.concat([df.assign(ticker=t).reset_index() for t, df in bars.items()], ignore_index=True)
    long = dl.clean_corporate_actions(long)
    return panels_from_long(long)


def panels_from_long(long: pd.DataFrame) -> dict:
    return {f: long.pivot(index='date', columns='ticker', values=f).sort_index()
            for f in ['open', 'high', 'low', 'close', 'volume']}


def window(panels: dict, rebalance_date, history_days: int = HISTORY_DAYS) -> dict:
    """The slice of `panels` the live script would have on the morning of `rebalance_date`:
    bars strictly before it, going back `history_days` calendar days."""
    reb = pd.Timestamp(rebalance_date).normalize()
    lo = reb - pd.Timedelta(days=history_days + 1)
    return {k: v[(v.index < reb) & (v.index >= lo)] for k, v in panels.items()}


# ---------------------------------------------------------------------------------------------
# Signal
# ---------------------------------------------------------------------------------------------
@dataclass
class BlendSignal:
    rebalance_date: pd.Timestamp
    data_through: pd.Timestamp | None
    ok: bool
    reason: str = ''
    targets: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))   # ticker -> weight
    sleeve_a: pd.DataFrame = field(default_factory=pd.DataFrame)                   # ranked, top N + reserves
    sleeve_b: pd.DataFrame = field(default_factory=pd.DataFrame)
    n_eligible: int = 0
    excluded_hits: list = field(default_factory=list)   # vetoed tickers that would have been picked
    flags: pd.DataFrame = field(default_factory=pd.DataFrame)
    stale_tickers: list = field(default_factory=list)   # picked names whose last bar is older than data_through

    def picks_table(self) -> pd.DataFrame:
        """One row per target stock: weight, sleeve(s), both scores and ranks."""
        if not self.ok:
            return pd.DataFrame()
        a = self.sleeve_a.set_index('ticker'); b = self.sleeve_b.set_index('ticker')
        rows = []
        for tk, w in self.targets.items():
            in_a = tk in a.index and a.loc[tk, 'rank'] <= VAM_TOP_N
            in_b = tk in b.index and b.loc[tk, 'rank'] <= RS_TOP_N
            rows.append({'ticker': tk, 'weight': w,
                         'sleeve': 'both' if in_a and in_b else 'A' if in_a else 'B',
                         'A_rank': a.loc[tk, 'rank'] if tk in a.index else np.nan,
                         'A_score': a.loc[tk, 'score'] if tk in a.index else np.nan,
                         'ret_12m': a.loc[tk, 'ret_12m'] if tk in a.index else np.nan,
                         'vol_60d': a.loc[tk, 'vol_60d'] if tk in a.index else np.nan,
                         'B_rank': b.loc[tk, 'rank'] if tk in b.index else np.nan,
                         'ret_3m': b.loc[tk, 'ret_3m'] if tk in b.index else np.nan})
        return pd.DataFrame(rows)


def sanity_flags(panels: dict, since=None) -> pd.DataFrame:
    """Every one-day close-to-close move above JUMP_UP or below JUMP_DOWN (since `since`)."""
    r = panels['close'].pct_change(fill_method=None)
    if since is not None:
        r = r[r.index >= pd.Timestamp(since)]
    s = r.stack()
    s = s[(s > JUMP_UP) | (s < JUMP_DOWN)]
    return s.rename('one_day_return').reset_index().rename(columns={'level_0': 'date', 'level_1': 'ticker'})


def check_fresh(panels: dict, rebalance_date) -> tuple[bool, str]:
    """The data must end on the last NYSE session before the rebalance day."""
    reb = pd.Timestamp(rebalance_date).normalize()
    have = panels['close'].index.max()
    want = previous_session(reb)
    if pd.isna(have) or have.normalize() != want:
        return False, f'stale data: bars end {have.date() if not pd.isna(have) else None}, need {want.date()}'
    return True, ''


def _ranked(series: pd.Series, extra: dict) -> pd.DataFrame:
    out = series.rename('score').reset_index().rename(columns={'index': 'ticker'})
    out.insert(0, 'rank', np.arange(1, len(out) + 1))
    for name, s in extra.items():
        out[name] = out['ticker'].map(s)
    return out


def compute_signal(panels: dict, rebalance_date, exclude: set[str] | None = None,
                   require_fresh: bool = True, n_reserves: int = 5) -> BlendSignal:
    """Targets for a rebalance on `rebalance_date`, from bars that end before it."""
    exclude = {t.upper() for t in (exclude or set())}
    reb = pd.Timestamp(rebalance_date).normalize()
    panels = {k: v[v.index < reb] for k, v in panels.items()}
    if panels['close'].empty:
        return BlendSignal(reb, None, False, 'no data before the rebalance date')
    data_through = panels['close'].index.max()
    if require_fresh:
        ok, why = check_fresh(panels, reb)
        if not ok:
            return BlendSignal(reb, data_through, False, why)

    # Placeholder row for the rebalance day, so `t` is that day exactly as in the backtest:
    # Daily only ever reads information from before t (month-ends before t, vol through t-1,
    # liquidity shifted by one day).
    with_t = {k: pd.concat([v, pd.DataFrame(np.nan, index=[reb], columns=v.columns)]) for k, v in panels.items()}
    d = S.Daily(with_t, min_dollar_volume=MIN_DOLLAR_VOLUME)
    t = len(d.dates) - 1
    vol60 = d.ret.rolling(VOL_DAYS, min_periods=VOL_DAYS).std() * np.sqrt(252)

    w, vam, rs = S.blend_targets(d, t, vol60, VAM_TOP_N, RS_TOP_N, RS_LOOKBACK_MONTHS, W_VAM, exclude)
    n_elig = int(d.eligible.iloc[t].sum()) if d.eligible is not None else len(d.tickers)
    if not w:
        return BlendSignal(reb, data_through, False,
                           f'too few scoreable stocks (sleeve A {len(vam)}, sleeve B {len(rs)})', n_eligible=n_elig)

    targets = pd.Series({d.tickers[k]: v for k, v in w.items()}).sort_values(ascending=False)
    r12 = d.me_return(t, back_end=0, back_start=12)
    sleeve_a = _ranked(vam.iloc[:VAM_TOP_N + n_reserves], {'ret_12m': r12, 'vol_60d': vol60.iloc[t - 1]})
    sleeve_b = _ranked(rs.iloc[:RS_TOP_N + n_reserves], {'ret_3m': rs})

    hits = []
    if exclude:
        _, vam_all, rs_all = S.blend_targets(d, t, vol60, VAM_TOP_N, RS_TOP_N, RS_LOOKBACK_MONTHS, W_VAM, None)
        hits = sorted((set(vam_all.index[:VAM_TOP_N]) | set(rs_all.index[:RS_TOP_N])) & exclude)

    last_bar = panels['close'].apply(lambda s: s.last_valid_index())
    stale = sorted(tk for tk in targets.index if last_bar.get(tk) is not None and last_bar[tk] < data_through)
    flags = sanity_flags(panels, since=data_through - pd.DateOffset(months=13))
    return BlendSignal(reb, data_through, True, '', targets, sleeve_a, sleeve_b, n_elig, hits, flags, stale)


def run(rebalance_date=None, exclude: set[str] | None = None, panels: dict | None = None) -> BlendSignal:
    """Fetch fresh Alpaca data and compute the signal. Default rebalance date: the next NYSE
    session after the last completed one (the first trading day of a month on a real run)."""
    data_through = dl.last_completed_session().normalize()
    reb = pd.Timestamp(rebalance_date).normalize() if rebalance_date is not None else next_session(data_through)
    if reb <= data_through:
        data_through = previous_session(reb)
    if panels is None:
        panels = fetch_daily_bars(load_universe(), data_through)
    return compute_signal(panels, reb, load_exclude() if exclude is None else exclude)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--date', help='rebalance date YYYY-MM-DD (default: next NYSE session)')
    ap.add_argument('--save', action='store_true', help='write picks/blend_picks_YYYY-MM.csv')
    args = ap.parse_args()

    sig = run(args.date)
    print(f'rebalance {sig.rebalance_date.date()}, data through '
          f'{sig.data_through.date() if sig.data_through is not None else None}')
    if not sig.ok:
        print(f'NO SIGNAL: {sig.reason}')
        return 1
    print(f'{sig.n_eligible} stocks pass the liquidity filter; {len(sig.targets)} positions; '
          f'weights sum to {sig.targets.sum():.4f}')
    if sig.excluded_hits:
        print(f'vetoed by EXCLUDE.txt (slot given to the next-ranked stock): {sig.excluded_hits}')
    if sig.stale_tickers:
        print(f'WARNING picks with no bar on the last session: {sig.stale_tickers}')
    pt = sig.picks_table()
    with pd.option_context('display.width', 200, 'display.max_rows', 100):
        print(pt.assign(weight=lambda x: (x.weight * 100).round(2)).round(3).to_string(index=False))
    if len(sig.flags):
        print('\nOne-day moves to eyeball before trading (data error or real event?):')
        print(sig.flags.round(3).to_string(index=False))
    if args.save:
        PICKS_DIR.mkdir(exist_ok=True)
        out = PICKS_DIR / f'blend_picks_{sig.rebalance_date:%Y-%m}.csv'
        pt.to_csv(out, index=False)
        print(f'saved {out.relative_to(REPO)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
