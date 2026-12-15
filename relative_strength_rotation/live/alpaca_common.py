"""Alpaca Market Data integration — replaces IBKR/TWS as the data source for the intraday
rotation script's ranking data. Chosen specifically because it needs no desktop app, no
persistent login session, and no 2FA: every request carries a static API key/secret pair as
HTTP headers, generated once from the Alpaca dashboard. No funded (or even opened) brokerage
account is required for market-data-only access — see alpaca_credentials.env.example.

DATA FEED: SIP, the full consolidated tape. The free plan serves it as long as the requested
data is more than ~15 minutes old, so every request ends SIP_DELAY_MINUTES before now. (This
ran on IEX until 2026-12-15 because only the `delayed_sip` feed value had been tried, and that
one is rejected. Plain `sip` with a lagged end time works.) IEX sees only ~2-3% of volume and
almost no extended-hours trading. A 15-minute lag doesn't matter for hourly bars.

SIP also returns bars for all 23 hours of the 23/5 schedule (live since 2026-12-06), so
fetch_recent_intraday_closes keeps only bars whose close falls in a regular NYSE session, which
is what the strategy was designed and backtested on.
"""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

try:
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    from alpaca.data.enums import DataFeed
except ImportError as exc:
    raise ImportError('Install the SDK first: pip install alpaca-py') from exc

try:
    import pandas_market_calendars as mcal
except ImportError as exc:
    raise ImportError('Install pandas_market_calendars first: pip install pandas_market_calendars') from exc

HERE = Path(__file__).resolve().parent
CREDENTIALS_PATH = HERE / 'alpaca_credentials.env'

DEFAULT_FEED = DataFeed.SIP
SIP_DELAY_MINUTES = 16  # free-plan SIP rejects requests for the most recent ~15 minutes


# --------------------------------------------------------------------------------------
# Credentials
# --------------------------------------------------------------------------------------
def load_alpaca_credentials() -> dict | None:
    """Returns {'api_key', 'api_secret'}, or None if not configured. Checks OS environment
    variables first (ALPACA_API_KEY, ALPACA_API_SECRET), then a local KEY=VALUE file at
    CREDENTIALS_PATH, so this can be set up without touching the crontab environment — same
    pattern as load_webull_credentials() in webull_common.py."""
    values = {
        'api_key': os.environ.get('ALPACA_API_KEY'),
        'api_secret': os.environ.get('ALPACA_API_SECRET'),
    }
    if not (values['api_key'] and values['api_secret']) and CREDENTIALS_PATH.exists():
        file_values = {}
        for line in CREDENTIALS_PATH.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, _, val = line.partition('=')
            file_values[key.strip()] = val.strip()
        values['api_key'] = values['api_key'] or file_values.get('ALPACA_API_KEY')
        values['api_secret'] = values['api_secret'] or file_values.get('ALPACA_API_SECRET')
    if not (values['api_key'] and values['api_secret']):
        return None
    return values


def build_data_client() -> StockHistoricalDataClient:
    creds = load_alpaca_credentials()
    if creds is None:
        raise RuntimeError('Alpaca credentials not configured — see alpaca_credentials.env.example')
    return StockHistoricalDataClient(creds['api_key'], creds['api_secret'])


# --------------------------------------------------------------------------------------
# Bars
# --------------------------------------------------------------------------------------
def fetch_recent_intraday_closes(client: StockHistoricalDataClient, universe: list[str],
                                  lookback_days: int = 2, bar_minutes: int = 60,
                                  feed: DataFeed = DEFAULT_FEED) -> dict[str, pd.Series]:
    """Drop-in replacement for rotation_common.fetch_recent_intraday_closes's return shape
    (dict[ticker] -> pd.Series of close prices, tz-aware UTC index) but sourced from Alpaca
    instead of IBKR, and fetched for the WHOLE universe in a single request instead of one
    ticker at a time — IBKR's one-ticker-per-call loop was the slow part of every cycle
    (131 tickers, ~4-5 minutes). compute_target_basket_intraday only needs this exact shape;
    nothing else about the ranking/ordering logic changes."""
    if bar_minutes % 60 != 0:
        raise ValueError(f'bar_minutes={bar_minutes} must be a whole number of hours (Alpaca TimeFrame granularity used here)')

    now = pd.Timestamp.now(tz='UTC')
    end = now - pd.Timedelta(minutes=SIP_DELAY_MINUTES)
    request = StockBarsRequest(
        symbol_or_symbols=universe,
        timeframe=TimeFrame(bar_minutes // 60, TimeFrameUnit.Hour),
        start=now - pd.Timedelta(days=lookback_days),
        end=end,
        feed=feed,
        limit=100_000,  # SIP returns ~23 bars/ticker/day; 10_000 silently truncated a 5-day window
    )
    df = client.get_stock_bars(request).df
    if df.empty:
        return {}

    df = df.reset_index()
    df['timestamp'] = pd.to_datetime(df['timestamp'], utc=True)
    bar_ends = df['timestamp'] + pd.Timedelta(minutes=bar_minutes)
    # Only bars that are complete as of `end` (data lags real time by SIP_DELAY_MINUTES, so a bar
    # can look finished by wall clock while its last minutes aren't in the data yet), and whose
    # close falls inside a regular session — see _closes_in_regular_session.
    df = df[(bar_ends <= end) & _closes_in_regular_session(df['timestamp'], bar_minutes)]
    return {ticker: g.set_index('timestamp')['close'] for ticker, g in df.groupby('symbol')}


def _closes_in_regular_session(bar_starts: pd.Series, bar_minutes: int) -> pd.Series:
    """True for bars whose close is a regular-session price. SIP returns bars for all 23 hours
    of the 23/5 schedule, but this strategy was designed and backtested on regular-session
    closes only (the IBKR fetch it replaced used useRTH=True). Bars are labeled by start time,
    and a bar's close is the last trade before start + bar_minutes. So the 9:00 ET bar (close
    ~10:00) is kept and the 8:00 ET one (close ~9:00, pre-market) isn't. That lines up with the
    backtest's 7 bars/session, which closed at 10:00, 11:00, ..., 16:00. Uses the NYSE calendar,
    so half-day closes and holidays are handled too."""
    bar_ends = bar_starts + pd.Timedelta(minutes=bar_minutes)
    schedule = mcal.get_calendar('NYSE').schedule(start_date=bar_starts.min().date(),
                                                  end_date=bar_ends.max().date())
    keep = pd.Series(False, index=bar_starts.index)
    for _, session in schedule.iterrows():
        keep |= (bar_ends > session['market_open']) & (bar_ends <= session['market_close'])
    return keep
