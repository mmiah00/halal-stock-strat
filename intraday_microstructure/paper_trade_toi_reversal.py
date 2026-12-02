"""Live PAPER-TRADING test of the Phase 3 trade-imbalance/reversal signal from this folder's
research (see STRATEGY.md), on Alpaca's $100k paper account — not real money, but real current
market prices and a real (paper) order book.

WHY THIS EXISTS: the Phase 3 backtest (phase3_trade_imbalance.ipynb) found a combined
vwap_dist + relative_strength + TOI filter produced a +8.94bps long-short decile edge — but
on a sample concentrated in a few calendar days, explicitly flagged there as provisional. This
script is itself a way to gather more evidence, not a strategy already trusted to be real.

FAITHFULNESS TO THE BACKTEST, AND WHERE THIS DEPARTS FROM IT:
  - Same features, same formulas, same k=h=1 (1-minute) horizon, same combined-filter logic,
    same long-top-decile/short-bottom-decile construction — see compute_features() and
    select_basket() below, which mirror the notebook's logic as closely as live data allows.
  - TOI's tick-rule classification needs raw trade-level data; this account's Alpaca plan only
    has the IEX feed (SIP/delayed-SIP confirmed rejected — see alpaca_common.py in
    relative_strength_rotation/live/), which sees ~2-3% of consolidated volume. Whether that's
    enough trade density for a meaningful 1-minute TOI signal across this universe is an open
    question this script's own logs should help answer, not something assumed going in.
  - The backtest's "decision" is instantaneous (bar close to bar close); this script polls
    Alpaca's historical (not streaming) trades/bars once per minute after each minute closes,
    which adds real latency and order-fill slippage the backtest never modeled. Expect real
    results to be worse than the backtest number, possibly much worse — that gap IS the point
    of testing this way rather than trusting the backtest number directly.
  - Whole-share order quantities (not fractional/notional) for both legs: Alpaca's fractional
    order support is long-only (fractional shares can't be borrowed to short), so notional
    orders would work for the long leg but fail for the short leg. Using whole-share qty for
    both keeps the two legs' mechanics identical rather than having the long leg behave
    differently from the short leg for a platform reason unrelated to the signal.

SESSION LIFECYCLE: one process, started once near market open, loops internally once per
minute for the rest of the session — see the module docstring in
.github/workflows/paper-trade-toi.yml for why (GitHub Actions can't run 390 separate
scheduled invocations economically, and a single job has a hard 6-hour cap, short of a full
6.5-hour session — this exits cleanly ~35 minutes before the close rather than relying on that
cap to kill it mid-cycle).
"""
from __future__ import annotations

import csv
import logging
import os
import sys
import time as time_module
from pathlib import Path

import numpy as np
import pandas as pd

try:
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest, StockTradesRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    from alpaca.data.enums import DataFeed
    from alpaca.trading.client import TradingClient
    from alpaca.trading.requests import MarketOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce
except ImportError as exc:
    raise ImportError('Install the SDK first: pip install alpaca-py') from exc

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
EQUITIES_LIST_PATH = REPO_ROOT / 'equities-list.csv'
CREDENTIALS_PATH = HERE / 'alpaca_credentials.env'

LOG_PATH = HERE / 'paper_trade_toi_reversal.log'
STATE_PATH = HERE / 'paper_trade_toi_reversal_state.csv'  # one row per minute, for later analysis
KILL_SWITCH_PATH = HERE / 'KILL_SWITCH_PAPER_TOI'

FEED = DataFeed.IEX  # the only feed confirmed working on this account's plan — see module docstring
N_BUCKETS = 3
MIN_NAMES_AFTER_FILTER = 4  # Phase 3's own backtest sometimes ran as thin as ~5 names/cross-section
                            # after a 3-feature filter; this just guards against 0-1 names, not
                            # against thinness in general, which is itself part of what's being tested
GROSS_NOTIONAL_PER_LEG = 1500.0  # deliberately small and fixed, not NAV-scaled — this is a signal
                                  # test, not a capital-efficiency exercise; $100k paper equity could
                                  # absorb a much bigger bet, but a data glitch at 1-minute cadence
                                  # should not be able to do much damage while this is unproven
SESSION_CUTOFF_MINUTES_BEFORE_CLOSE = 35  # stop opening new positions this far before the close,
                                           # flatten, and exit — see module docstring re: the
                                           # GitHub Actions 6-hour job cap

# The GitHub Actions job has ONE timeout (355 min, see the workflow file) covering setup + any
# pre-open wait + the trading session together — not two separate budgets. Real bug, caught live
# 2026-12-02: the cron fired at 5:52am CT, 2h38m before the 9:30am ET open — far more than the
# ~65min "worst case" this was originally sized for (that number assumed the cron firing was
# only ever early by the DST-uncertainty margin, not by whatever GitHub's scheduler actually did
# that day). main() waited out the full 2h38m, then still tried to run a trading session sized
# as if no time had been spent waiting — total job time ran past the external 355-min timeout,
# which killed it mid-loop (a hard cancellation, not the graceful flatten-and-exit this cap
# exists to do). Fix: JOB_BUDGET_SECONDS is now a SINGLE deadline measured from the very top of
# main(), before the wait — both the pre-open wait and the trading loop check against the same
# remaining budget, so a long wait correctly eats into (and can exhaust) the time available for
# trading, instead of the two phases each assuming a full, independent allowance.
JOB_BUDGET_SECONDS = 340 * 60  # ~15min margin under the workflow's 355min timeout, for
                                # checkout/install overhead and this script's own shutdown steps

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
    handlers=[logging.FileHandler(LOG_PATH), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger('paper_toi')


# --------------------------------------------------------------------------------------
# Credentials — same convention as relative_strength_rotation/live/alpaca_common.py, but not
# imported from there: this folder is meant to be independently runnable research code, not
# coupled to the live rotation strategy's folder (see that project's own README for why
# shared modules are only shared *within* a strategy, not across independent ones).
# --------------------------------------------------------------------------------------
def load_alpaca_credentials() -> dict | None:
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


def load_universe() -> list[str]:
    import csv as csv_module
    with open(EQUITIES_LIST_PATH, newline='') as f:
        rows = list(csv_module.DictReader(f))
    return [row['Ticker'] for row in rows if row['Asset Type'] == 'Stock']


# --------------------------------------------------------------------------------------
# Feature computation — same formulas as phase3_trade_imbalance.ipynb, sourced from live polls
# instead of a cached historical sample. See that notebook / STRATEGY.md for the derivation.
# --------------------------------------------------------------------------------------
def fetch_session_bars(data_client: StockHistoricalDataClient, universe: list[str],
                        session_open: pd.Timestamp) -> pd.DataFrame:
    """All of today's 1-minute bars so far, one batched request. Used for trail_return (needs
    t-1), vwap_dist (needs the full session-to-date cumulative VWAP), and relative_strength
    (needs the whole cross-section at each minute).

    limit=100_000: a full session is ~131 tickers x ~390 minutes = up to ~51,000 rows. Confirmed
    by direct testing that alpaca-py auto-paginates internally up to whatever `limit` is passed
    (a request capped at the default-feeling 10_000 silently truncated to exactly 10,000 rows —
    not a hard platform ceiling, just a too-low value — raising it to 200_000 against the same
    real data returned the true, larger count). 100_000 leaves comfortable headroom over the
    worst case without being large enough to mask a real runaway-data bug if one ever occurs."""
    request = StockBarsRequest(
        symbol_or_symbols=universe,
        timeframe=TimeFrame(1, TimeFrameUnit.Minute),
        start=session_open,
        feed=FEED,
        limit=100_000,
    )
    barset = data_client.get_stock_bars(request)
    df = barset.df
    if df.empty:
        return df
    df = df.reset_index()
    df['timestamp'] = pd.to_datetime(df['timestamp'], utc=True)
    return df


def classify_minute_trades(data_client: StockHistoricalDataClient, universe: list[str],
                            minute_start: pd.Timestamp, minute_end: pd.Timestamp) -> pd.DataFrame:
    """TOI for exactly one completed minute: (buy_vol - sell_vol) / (buy_vol + sell_vol) per
    ticker, using the tick rule (uptick=buy, downtick=sell, unchanged=inherit previous
    direction) — identical classification to download_trade_ticks.py's historical pipeline."""
    request = StockTradesRequest(
        symbol_or_symbols=universe,
        start=minute_start,
        end=minute_end,
        feed=FEED,
        limit=50_000,
    )
    tradeset = data_client.get_stock_trades(request)
    df = tradeset.df
    if df.empty:
        return pd.DataFrame(columns=['ticker', 'toi', 'n_trades'])

    df = df.reset_index().sort_values(['symbol', 'timestamp'])
    rows = []
    for ticker, g in df.groupby('symbol'):
        diff = g['price'].diff()
        direction = np.sign(diff).replace(0, np.nan).ffill().fillna(1.0)
        buy_vol = g.loc[direction > 0, 'size'].sum()
        sell_vol = g.loc[direction < 0, 'size'].sum()
        denom = buy_vol + sell_vol
        toi = (buy_vol - sell_vol) / denom if denom > 0 else np.nan
        rows.append({'ticker': ticker, 'toi': toi, 'n_trades': len(g)})
    return pd.DataFrame(rows)


def compute_features(bars: pd.DataFrame, toi_df: pd.DataFrame) -> pd.DataFrame:
    """One row per ticker, for the most recently completed minute: reversal_score, vwap_dist,
    relative_strength, toi. Returns an empty frame if there isn't yet enough session history
    for a trailing return (the first minute or two of the session)."""
    if bars.empty:
        return pd.DataFrame()

    panel = bars.pivot(index='timestamp', columns='symbol', values='close').sort_index()
    if len(panel) < 2:
        return pd.DataFrame()
    latest_ts = panel.index[-1]

    trail_return = panel.iloc[-1] / panel.iloc[-2] - 1
    reversal_score = -trail_return

    vol_panel = bars.pivot(index='timestamp', columns='symbol', values='volume').sort_index().fillna(0.0)
    vwap_panel = bars.pivot(index='timestamp', columns='symbol', values='vwap').sort_index()
    pv = (vwap_panel * vol_panel).cumsum()
    cum_vol = vol_panel.cumsum()
    session_vwap = (pv / cum_vol).iloc[-1]
    vwap_dist = panel.iloc[-1] / session_vwap - 1

    cs_mean = trail_return.mean()
    cs_std = trail_return.std()
    relative_strength = (trail_return - cs_mean) / cs_std if cs_std and not np.isnan(cs_std) else trail_return * np.nan

    features = pd.DataFrame({
        'reversal_score': reversal_score,
        'vwap_dist': vwap_dist,
        'relative_strength': relative_strength,
    })
    features = features.join(toi_df.set_index('ticker')[['toi']], how='left')
    features['minute'] = latest_ts
    return features.dropna(subset=['reversal_score', 'vwap_dist', 'relative_strength', 'toi'])


def select_basket(features: pd.DataFrame) -> tuple[list[str], list[str]]:
    """Combined filter (top tercile of |vwap_dist|, |relative_strength|, |toi|, all at once),
    then long the top decile / short the bottom decile of reversal_score among survivors —
    exactly phase3_trade_imbalance.ipynb's combined_filter_mask() + decile_backtest() logic."""
    if features.empty:
        return [], []

    mask = pd.Series(True, index=features.index)
    for feat in ['vwap_dist', 'relative_strength', 'toi']:
        threshold = features[feat].abs().quantile(2 / 3)
        mask &= features[feat].abs() >= threshold
    filtered = features[mask]

    if len(filtered) < MIN_NAMES_AFTER_FILTER:
        return [], []

    n_leg = max(1, len(filtered) // 10)
    ranked = filtered.sort_values('reversal_score')
    shorts = ranked.index[:n_leg].tolist()
    longs = ranked.index[-n_leg:].tolist()
    return longs, shorts


# --------------------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------------------
def flatten_all(trading_client: TradingClient) -> None:
    try:
        trading_client.close_all_positions(cancel_orders=True)
    except Exception:
        log.exception('close_all_positions failed (non-fatal — may simply mean nothing was open)')


def open_basket(trading_client: TradingClient, longs: list[str], shorts: list[str],
                 last_price: pd.Series) -> None:
    for ticker in longs:
        _submit(trading_client, ticker, OrderSide.BUY, last_price.get(ticker))
    for ticker in shorts:
        _submit(trading_client, ticker, OrderSide.SELL, last_price.get(ticker))


def _submit(trading_client: TradingClient, ticker: str, side: OrderSide, ref_price: float | None) -> None:
    if not ref_price or ref_price <= 0:
        log.warning('skip %s %s: no usable reference price', side.name, ticker)
        return
    qty = max(1, int(GROSS_NOTIONAL_PER_LEG / ref_price))
    try:
        order = MarketOrderRequest(symbol=ticker, qty=qty, side=side, time_in_force=TimeInForce.DAY)
        resp = trading_client.submit_order(order)
        log.info('submitted %s %s qty=%d (order_id=%s)', side.name, ticker, qty, resp.id)
    except Exception:
        log.exception('order failed for %s %s qty=%d', side.name, ticker, qty)


def append_state_row(row: dict) -> None:
    is_new = not STATE_PATH.exists()
    with open(STATE_PATH, 'a', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if is_new:
            writer.writeheader()
        writer.writerow(row)


# --------------------------------------------------------------------------------------
# Session loop
# --------------------------------------------------------------------------------------
def sleep_until_next_minute_boundary() -> None:
    now = pd.Timestamp.now(tz='UTC')
    next_boundary = (now + pd.Timedelta(minutes=1)).floor('min') + pd.Timedelta(seconds=2)
    sleep_seconds = (next_boundary - now).total_seconds()
    if sleep_seconds > 0:
        time_module.sleep(sleep_seconds)


def main() -> int:
    job_start_wall = time_module.monotonic()  # the one deadline everything below shares — see
                                                # JOB_BUDGET_SECONDS's comment for why this has
                                                # to be set here, before anything else, not after
                                                # the pre-open wait like the bug this replaced.

    if KILL_SWITCH_PATH.exists():
        log.warning('KILL_SWITCH_PAPER_TOI present — exiting without doing anything')
        return 0

    creds = load_alpaca_credentials()
    if creds is None:
        log.error('Alpaca credentials not configured — see alpaca_credentials.env.example')
        return 1

    trading_client = TradingClient(creds['api_key'], creds['api_secret'], paper=True)
    data_client = StockHistoricalDataClient(creds['api_key'], creds['api_secret'])
    universe = load_universe()
    log.info('%d candidate halal stocks in the universe', len(universe))

    clock = trading_client.get_clock()
    if not clock.is_open:
        # Waiting out a same-day early fire (rather than exiting, which would skip that day's
        # session entirely) is the point — but the wait itself must respect JOB_BUDGET_SECONDS
        # too, in small increments, so a much-earlier-than-expected firing (observed live: 5:52am
        # CT once, 2h38m before the 9:30am open) can't silently consume the whole job budget
        # before the trading loop even starts, nor run past it ungracefully if the GitHub
        # scheduler fires unpredictably early again.
        wait_seconds = (clock.next_open - clock.timestamp).total_seconds()
        if wait_seconds > 0 and clock.next_open.date() == clock.timestamp.date():
            budget_left = JOB_BUDGET_SECONDS - (time_module.monotonic() - job_start_wall)
            if wait_seconds + 2 > budget_left:
                log.info('market opens later today at %s (in %.0f min), but that exceeds the '
                          'remaining job budget (%.0f min) — exiting rather than waiting past it',
                          clock.next_open, wait_seconds / 60, budget_left / 60)
                return 0
            log.info('market opens later today at %s — waiting %.0f minutes', clock.next_open, wait_seconds / 60)
            waited = 0.0
            while waited < wait_seconds + 2:
                if KILL_SWITCH_PATH.exists():
                    log.warning('KILL_SWITCH_PAPER_TOI appeared during the pre-open wait — exiting')
                    return 0
                if time_module.monotonic() - job_start_wall > JOB_BUDGET_SECONDS:
                    log.info('job budget exhausted during the pre-open wait — exiting')
                    return 0
                chunk = min(60.0, wait_seconds + 2 - waited)
                time_module.sleep(chunk)
                waited += chunk
            clock = trading_client.get_clock()
        if not clock.is_open:
            log.info('market is closed (next open %s) — nothing to do today', clock.next_open)
            return 0

    account = trading_client.get_account()
    log.info('paper account equity=$%s, shorting_enabled=%s', account.equity, account.shorting_enabled)

    # clock.timestamp is a plain tz-aware datetime.datetime (confirmed by direct testing — NOT a
    # pandas Timestamp, which .normalize() would need), already in US/Eastern, so wrapping it in
    # pd.Timestamp() first and normalizing gives today's midnight Eastern — safely before the
    # 9:30am open. Bars don't exist before the open anyway, so being early costs nothing; being
    # even slightly late would silently drop part of the session's history from vwap_dist's
    # cumulative sum, which is the failure mode worth avoiding here. (A real bug caught live on
    # 2026-11-30: the first scheduled run crashed with AttributeError on this exact line because
    # of the missing pd.Timestamp() wrap — fixed here, not caught by local testing since that
    # testing called the feature functions directly with hand-built pd.Timestamp args, never
    # exercising this exact clock.timestamp code path end-to-end.)
    session_open = pd.Timestamp(clock.timestamp).normalize()

    have_open_positions = False
    log.info('=== session start: %s ===', clock.timestamp.isoformat())

    while True:
        if KILL_SWITCH_PATH.exists():
            log.warning('KILL_SWITCH_PAPER_TOI appeared mid-session — flattening and exiting')
            flatten_all(trading_client)
            break

        if time_module.monotonic() - job_start_wall > JOB_BUDGET_SECONDS:
            log.info('job budget cap reached — flattening and exiting')
            flatten_all(trading_client)
            break

        clock = trading_client.get_clock()
        if not clock.is_open:
            log.info('market closed — flattening and exiting')
            flatten_all(trading_client)
            break

        minutes_to_close = (clock.next_close - clock.timestamp).total_seconds() / 60
        if minutes_to_close < SESSION_CUTOFF_MINUTES_BEFORE_CLOSE:
            log.info('within %d min of close — flattening and exiting for the day', SESSION_CUTOFF_MINUTES_BEFORE_CLOSE)
            flatten_all(trading_client)
            break

        sleep_until_next_minute_boundary()
        now = pd.Timestamp.now(tz='UTC')
        minute_end = now.floor('min')
        minute_start = minute_end - pd.Timedelta(minutes=1)

        if have_open_positions:
            flatten_all(trading_client)
            have_open_positions = False

        try:
            bars = fetch_session_bars(data_client, universe, session_open)
            toi_df = classify_minute_trades(data_client, universe, minute_start, minute_end)
            features = compute_features(bars, toi_df)
            longs, shorts = select_basket(features)
        except Exception:
            log.exception('feature computation failed this minute — skipping to next minute')
            append_state_row({'minute': minute_end.isoformat(), 'n_candidates': 0, 'n_longs': 0,
                               'n_shorts': 0, 'longs': '', 'shorts': '', 'error': 'feature_computation_failed'})
            continue

        append_state_row({
            'minute': minute_end.isoformat(),
            'n_candidates': len(features),
            'n_longs': len(longs),
            'n_shorts': len(shorts),
            'longs': ','.join(longs),
            'shorts': ','.join(shorts),
            'error': '',
        })

        if longs or shorts:
            last_price = pd.Series({t: bars.loc[bars['symbol'] == t, 'close'].iloc[-1]
                                     for t in (longs + shorts) if (bars['symbol'] == t).any()})
            open_basket(trading_client, longs, shorts, last_price)
            have_open_positions = True
            log.info('minute %s: %d candidates after filter, longs=%s shorts=%s',
                      minute_end.isoformat(), len(features), longs, shorts)
        else:
            log.info('minute %s: %d candidates after filter — not enough for a basket this minute',
                      minute_end.isoformat(), len(features))

    log.info('=== session end ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())
