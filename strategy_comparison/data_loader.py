"""Data loading for the strategy comparison.

Daily bars:
  - The repo's IBKR daily cache (data/daily/, 2006-09 to 2026-09-11, split-adjusted, no dividends)
    for every stock in equities-list.csv.
  - Extended to the latest completed session with Alpaca daily bars (SIP feed,
    adjustment='split' so both sources are price-only). The two sources are joined by chaining
    returns: the Alpaca series is rescaled so its close matches IBKR's on the last overlapping
    day, which also absorbs any split that happened after the IBKR download.
  - Halal ETF benchmarks (SPUS, HLAL) and SPY (reference only, not Shariah-screened) come from
    Alpaca alone, since the IBKR cache has no ETFs. Alpaca's free history starts in 2016.

Hourly bars (only for the two intraday strategies):
  - The repo's IBKR hourly cache (data/hourly/, 2009 to late Sep 2026, 7 regular-session bars a day:
    09:30-10:00 then hourly to 16:00).
  - Extended with the 1-minute SIP cache that relative_strength_rotation_minute_backtest.ipynb
    builds, aggregated into the same 7 buckets.

Everything is cached under strategy_comparison/data/ so the notebook re-runs offline.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
CACHE = Path(__file__).resolve().parent / 'data'
OTC_TICKERS = {'NSRGY', 'RHHBY'}   # OTC ADRs: no Alpaca data, no Webull fractional trading
BENCHMARK_ETFS = ['SPUS', 'HLAL', 'SPY']


def load_universe() -> list[str]:
    df = pd.read_csv(REPO / 'equities-list.csv')
    return sorted(t for t in df.loc[df['Asset Type'] == 'Stock', 'Ticker'] if t not in OTC_TICKERS)


def _alpaca_client():
    sys.path.insert(0, str(REPO / 'relative_strength_rotation' / 'live'))
    from alpaca_common import build_data_client
    return build_data_client()


def _fetch_alpaca_daily(tickers: list[str], start: str, end: pd.Timestamp,
                        adjustment: str = 'split') -> dict[str, pd.DataFrame]:
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    client = _alpaca_client()
    out = {}
    # the free plan refuses SIP data from the last 15 minutes, so never ask past that
    req_end = min(end, pd.Timestamp.now(tz='America/New_York') - pd.Timedelta(minutes=20))
    for i in range(0, len(tickers), 50):
        req = StockBarsRequest(symbol_or_symbols=tickers[i:i + 50], timeframe=TimeFrame.Day,
                               start=pd.Timestamp(start, tz='America/New_York'), end=req_end,
                               feed=DataFeed.SIP, adjustment=Adjustment(adjustment), limit=1_000_000)
        df = client.get_stock_bars(req).df
        if df.empty:
            continue
        df = df.reset_index()
        df['date'] = pd.to_datetime(df['timestamp']).dt.tz_convert('America/New_York').dt.tz_localize(None).dt.normalize()
        for sym, g in df.groupby('symbol'):
            out[sym] = g.set_index('date')[['open', 'high', 'low', 'close', 'volume']].sort_index()
    # Alpaca stamps daily bars at 00:00 ET, so a bar for the (possibly still open) session on the
    # `end` date slips through an end-of-range filter; drop anything past the last final session.
    last = (end - pd.Timedelta(days=1)).tz_localize(None).normalize()
    return {s: df[df.index <= last] for s, df in out.items()}


def last_completed_session(now: pd.Timestamp | None = None) -> pd.Timestamp:
    """Free SIP data is delayed ~15 minutes, so today's bar counts only once the session is
    over. Returns the date of the most recent session whose daily bar is final."""
    import pandas_market_calendars as mcal
    now = now or pd.Timestamp.now(tz='America/New_York')
    sched = mcal.get_calendar('NYSE').schedule(start_date=now - pd.Timedelta(days=10), end_date=now)
    closed = sched[sched['market_close'] + pd.Timedelta(minutes=20) <= now]
    return closed.index[-1]


def load_daily(refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Returns {'open','high','low','close'} -> DataFrame (dates x tickers) for the stock universe,
    plus 'bench_close' for the benchmark ETFs."""
    CACHE.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE / 'daily_panel.parquet'
    bench_file = CACHE / 'benchmarks_daily.parquet'
    universe = load_universe()
    if cache_file.exists() and bench_file.exists() and not refresh:
        long = pd.read_parquet(cache_file)
        panels = {f: long.pivot(index='date', columns='ticker', values=f) for f in ['open', 'high', 'low', 'close']}
        panels['bench_close'] = pd.read_parquet(bench_file)
        return panels

    end_session = last_completed_session()
    end = (end_session + pd.Timedelta(days=1)).tz_localize('America/New_York')
    tail = _fetch_alpaca_daily(universe, '2026-08-01', end)

    frames = []
    for t in universe:
        ib = pd.read_csv(REPO / 'data' / 'daily' / f'{t}.csv', parse_dates=['date'])
        # IBKR stamps each daily bar 00:00 UTC on the session date, so keep the UTC calendar date
        # (converting to New York time would shift every bar to the previous day).
        ib['date'] = ib['date'].dt.tz_localize(None).dt.normalize()
        ib = ib.set_index('date')[['open', 'high', 'low', 'close']]
        if t in tail:
            al = tail[t]
            overlap = ib.index.intersection(al.index)
            if len(overlap):
                anchor = overlap[-1]
                scale = ib.loc[anchor, 'close'] / al.loc[anchor, 'close']
                al = al.loc[al.index > anchor, ['open', 'high', 'low', 'close']] * scale
                ib = pd.concat([ib, al])
        ib['ticker'] = t
        frames.append(ib.reset_index())
    long = pd.concat(frames, ignore_index=True)
    long.to_parquet(cache_file)

    bench = _fetch_alpaca_daily(BENCHMARK_ETFS, '2016-01-01', end)
    bench_close = pd.DataFrame({s: df['close'] for s, df in bench.items()}).sort_index()
    bench_close.to_parquet(bench_file)
    return load_daily(refresh=False)


# ---------------------------------------------------------------------------------------------
# Hourly
# ---------------------------------------------------------------------------------------------
def _bucket_start_et(ts_et: pd.Series) -> pd.Series:
    """Maps a regular-session minute (ET) to its IBKR-style bucket start: 09:30 for 09:30-09:59,
    else the top of the hour."""
    floor = ts_et.dt.floor('h')
    first = (ts_et.dt.hour == 9)
    return floor.where(~first, ts_et.dt.normalize() + pd.Timedelta(hours=9, minutes=30))


def load_hourly_close(refresh: bool = False) -> pd.DataFrame:
    cache_file = CACHE / 'hourly_close.parquet'
    if cache_file.exists() and not refresh:
        return pd.read_parquet(cache_file)
    universe = load_universe()
    ib = {}
    for t in universe:
        df = pd.read_csv(REPO / 'data' / 'hourly' / f'{t}.csv', usecols=['date', 'close'], parse_dates=['date'])
        ib[t] = df.set_index('date')['close']
    ib = pd.DataFrame(ib).sort_index()
    ib.index = ib.index.tz_convert('America/New_York')

    minute_dir = REPO / 'relative_strength_rotation' / 'data' / 'minute_sip'
    parts = []
    for f in sorted(minute_dir.glob('*.parquet')):
        m = pd.read_parquet(f)
        m['ts'] = pd.to_datetime(m['timestamp'], utc=True).dt.tz_convert('America/New_York')
        m = m[(m['ts'].dt.time >= pd.Timestamp('09:30').time()) & (m['ts'].dt.time < pd.Timestamp('16:00').time())]
        m['bucket'] = _bucket_start_et(m['ts'])
        parts.append(m.sort_values('ts').groupby(['bucket', 'symbol'])['close'].last().unstack())
    mh = pd.concat(parts).sort_index()

    # Chain at the last bucket both sources share, ticker by ticker.
    out = {}
    for t in universe:
        a = ib[t].dropna() if t in ib else pd.Series(dtype=float)
        b = mh[t].dropna() if t in mh else pd.Series(dtype=float)
        if len(a) and len(b):
            overlap = a.index.intersection(b.index)
            if len(overlap):
                anchor = overlap[-1]
                b = b[b.index > anchor] * (a.loc[anchor] / b.loc[anchor])
                a = pd.concat([a, b])
        out[t] = a
    hourly = pd.DataFrame(out).sort_index()
    hourly.index = hourly.index.tz_convert('UTC')
    hourly.to_parquet(cache_file)
    return hourly


# ---------------------------------------------------------------------------------------------
# VIX and Alpaca-only panels (vix_and_universe.ipynb)
# ---------------------------------------------------------------------------------------------
def load_vix(refresh: bool = False) -> pd.Series:
    """CBOE VIX daily close from FRED (series VIXCLS, free, no key). Index = session date."""
    cache_file = CACHE / 'vix.parquet'
    if cache_file.exists() and not refresh:
        return pd.read_parquet(cache_file)['vix']
    import io
    import urllib.request
    url = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id=VIXCLS'
    raw = urllib.request.urlopen(url, timeout=60).read().decode()
    df = pd.read_csv(io.StringIO(raw), parse_dates=['observation_date'], na_values='.')
    s = df.set_index('observation_date')['VIXCLS'].dropna().rename('vix')
    CACHE.mkdir(parents=True, exist_ok=True)
    s.to_frame().to_parquet(cache_file)
    return s


# Corporate-action problems in Alpaca's history that its adjustments don't fix (found by scanning
# the expanded universe for one-day moves above +100% / below -60% and checking each by hand).
# 'start': the rows before this date belong to a different security (a reused ticker, a SPAC
#          shell, a pre-spin-off parent, or bad prints), so they are dropped; the stock is scored
#          only once it has 12 months of its own history.
# 'scale': same company, but the share unit changed; prices before the date are multiplied by the
#          factor (volume divided by it).
CORPORATE_ACTION_FIXES = {
    'SN':   {'start': '2023-07-31'},   # SharkNinja listing; earlier rows are Sanchez Energy
    'CART': {'start': '2023-09-19'},   # Instacart IPO; earlier rows are stale quotes
    'SAIL': {'start': '2025-02-13'},   # SailPoint re-IPO; earlier rows are the pre-2022 company / stale
    'GRAB': {'start': '2021-12-02'},   # Grab listing; earlier rows are the SPAC (AGC)
    'SW':   {'start': '2024-07-08'},   # Smurfit Westrock; earlier rows are WestRock / another issuer
    'NVS':  {'start': '2019-04-09'},   # rows before the Alcon spin-off are mis-scaled (~$470, thin volume)
    'AA':   {'start': '2016-11-01'},   # new Alcoa after the Arconic separation
    'APTV': {'start': '2017-12-05'},   # Aptiv after the Delphi Technologies spin-off; earlier rows mis-scaled
    'EXE':  {'start': '2021-02-10'},   # post-bankruptcy Chesapeake equity (old equity was cancelled)
    'QXO':  {'start': '2024-07-30'},   # QXO after the recapitalization; earlier rows are SilverSun micro-cap
    'AZN':  {'scale': ('2026-02-02', 2.0)},   # ADRs (0.5 share each) replaced by ordinary shares on NYSE
    'SNX':  {'scale': ('2020-12-01', 0.4742)},  # Concentrix spin-off, which adjustment='all' misses
                                                # (factor assumes a flat return on the spin day)
}


def clean_corporate_actions(long: pd.DataFrame) -> pd.DataFrame:
    """Apply CORPORATE_ACTION_FIXES and drop zero-volume rows (stale quotes carried forward while a
    ticker wasn't trading) to a long frame with columns date, ticker, open/high/low/close/volume."""
    long = long[long['volume'] > 0].copy()
    for t, fix in CORPORATE_ACTION_FIXES.items():
        m = long['ticker'] == t
        if 'start' in fix:
            long = long[~(m & (long['date'] < pd.Timestamp(fix['start'])))]
        if 'scale' in fix:
            when, k = fix['scale']
            pre = m & (long['date'] < pd.Timestamp(when))
            long.loc[pre, ['open', 'high', 'low', 'close']] *= k
            long.loc[pre, 'volume'] /= k
    return long


def load_alpaca_panel(tickers: list[str], name: str, start: str = '2016-01-01', refresh: bool = False,
                      adjustment: str = 'split', clean: bool = True) -> dict:
    """Daily OHLC panels for `tickers` from Alpaca only (SIP, history from 2016).
    Used where the IBKR cache doesn't cover the tickers, e.g. the expanded universe.

    adjustment: 'split' (price only, matches the IBKR cache) or 'all' (splits + dividends +
                spin-offs, i.e. total return; spin-offs otherwise show up as fake crashes).
    clean:      apply clean_corporate_actions (recommended; see CORPORATE_ACTION_FIXES)."""
    cache_file = CACHE / f'alpaca_{name}.parquet'
    if not cache_file.exists() or refresh:
        end_session = last_completed_session()
        end = (end_session + pd.Timedelta(days=1)).tz_localize('America/New_York')
        bars = _fetch_alpaca_daily(sorted(set(tickers)), start, end, adjustment=adjustment)
        frames = [df.assign(ticker=t).reset_index() for t, df in bars.items()]
        CACHE.mkdir(parents=True, exist_ok=True)
        pd.concat(frames, ignore_index=True).to_parquet(cache_file)
    long = pd.read_parquet(cache_file)
    if clean:
        long = clean_corporate_actions(long)
    return {f: long.pivot(index='date', columns='ticker', values=f) for f in ['open', 'high', 'low', 'close', 'volume']}
