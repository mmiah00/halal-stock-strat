"""Alpaca Market Data integration — replaces IBKR/TWS as the data source for the intraday
rotation script's ranking data. Chosen specifically because it needs no desktop app, no
persistent login session, and no 2FA: every request carries a static API key/secret pair as
HTTP headers, generated once from the Alpaca dashboard. No funded (or even opened) brokerage
account is required for market-data-only access — see alpaca_credentials.env.example.

Free-tier plans are commonly described (e.g. in Alpaca's own docs/blog posts) as also getting
the full consolidated SIP tape delayed ~15 minutes, not just IEX — but confirmed by direct
testing against this account on 2026-11-28, the `delayed_sip` feed value is rejected outright
("invalid feed: delayed_sip"), so free-tier SIP access is either not actually available on this
account's plan or requires a step beyond just having an API key. DEFAULT_FEED is IEX, the one
confirmed working. IEX only sees ~2-3% of consolidated volume, which matters more for liquid
large caps occasionally pricing a bit off from the full tape; revisit DataFeed.DELAYED_SIP if
Alpaca's plan/docs change or a paid tier is ever added.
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

HERE = Path(__file__).resolve().parent
CREDENTIALS_PATH = HERE / 'alpaca_credentials.env'

DEFAULT_FEED = DataFeed.IEX  # see module docstring — delayed_sip is rejected on this account
SIP_DELAY_MINUTES = 16  # originally sized for the SIP feed's ~15min embargo; harmless as a
                         # small safety margin against an in-progress bar even on IEX, so left
                         # in place rather than removed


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
    request = StockBarsRequest(
        symbol_or_symbols=universe,
        timeframe=TimeFrame(bar_minutes // 60, TimeFrameUnit.Hour),
        start=now - pd.Timedelta(days=lookback_days),
        end=now - pd.Timedelta(minutes=SIP_DELAY_MINUTES),
        feed=feed,
        limit=10_000,
    )
    barset = client.get_stock_bars(request)

    df = barset.df
    if df.empty:
        return {}

    closes = {}
    for ticker in universe:
        if ticker not in df.index.get_level_values('symbol'):
            continue
        series = df.loc[ticker]['close']
        series.index = pd.to_datetime(series.index, utc=True)
        closes[ticker] = series
    return closes
