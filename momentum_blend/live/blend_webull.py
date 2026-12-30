"""Live script for the 50/50 momentum blend on Webull (LIVE_SETUP_PLAN.md, Step 4).

Run every weekday at 8:45 America/Chicago (and with --preview at ~16:30 CT). Each run:
  1. Keep-alive: one read-only Webull call, so the login token's 15-day window keeps sliding
     (the blend trades only ~3 days a month and the token would otherwise lapse).
  2. Sync any orders still open from an earlier run and book their fills into the ledger.
  3. If today is the 1st NYSE trading day of the month: rebalance. 2nd or 3rd: top up.
     Any other day: nothing more.

--preview (after the close on the last trading day of a month): compute next month's picks and
email them for the halal veto check. Never trades.

SAFETY
  - DRY_RUN = True below. Real orders need ALL THREE: DRY_RUN = False, --confirm-live on the
    command line, and CONFIRM_LIVE=YES in the environment.
  - Kill switch: a file named KILL_SWITCH_BLEND next to this script stops all trading (the
    read-only keep-alive still runs).
  - Time guard: refuses to trade unless it's within 25 minutes of 8:45 CT on a trading day
    (--force-date skips it, and is only allowed in dry-run).
  - Only the ledger's positions and cash are ever traded (personal holdings are invisible), buys
    are capped at settled cash, and the ledger is updated only from confirmed fills.
  - Idempotent: state/blend_state.json records what's been done this month; a second run on the
    same day does nothing.
  - The Webull SDK's own loggers are silenced: on errors they print the access token, app key and
    account id, and GitHub Actions logs are public once the repo is. Set BLEND_PUBLIC_LOGS=1 (the
    workflow does) to also mask dollar amounts on stdout; the full log stays in the log file and
    the email.

Usage:
    python momentum_blend/live/blend_webull.py                       # scheduled run (dry-run by default)
    python momentum_blend/live/blend_webull.py --force-date 2027-01-04
    python momentum_blend/live/blend_webull.py --preview [--force-date 2026-12-31]
    python momentum_blend/live/blend_webull.py --offline --force-date 2027-01-04   # no Webull at all
    python momentum_blend/live/blend_webull.py --simulate DIR --force-date 2026-12-01   # then -02, -03, ...
        (rehearsal: simulated fills booked to DIR/blend_ledger.json; past dates price at the previous close)
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import sys
import time
import uuid
import warnings
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd

# pandas 2.3 + NumPy 2.5 warn on every pd.Timedelta(...), including inside the calendar library
warnings.filterwarnings('ignore', message="The 'generic' unit for NumPy timedelta", category=DeprecationWarning)

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
WEBULL_LIVE = REPO / 'relative_strength_rotation' / 'live'
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(WEBULL_LIVE))

import blend_orders as O                      # noqa: E402
import blend_signal as SIG                    # noqa: E402
from blend_ledger import LEDGER_PATH, Ledger  # noqa: E402

# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------
DRY_RUN = False

TZ_CT = 'America/Chicago'
TRADE_TIME_CT = (8, 45)
PREVIEW_TIME_CT = (16, 30)
TRADE_TOLERANCE_MIN = 25
PREVIEW_TOLERANCE_MIN = 90
TOPUP_DAYS = (2, 3)                  # trading days of the month that may top up

STATE_DIR = HERE / 'state'
STATE_PATH = STATE_DIR / 'blend_state.json'
TRADE_LOG_PATH = STATE_DIR / 'blend_trade_log.csv'
LOG_PATH = HERE / 'blend_webull.log'
KILL_SWITCH = HERE / 'KILL_SWITCH_BLEND'
TOKEN_DIR = WEBULL_LIVE / 'conf'

ORDER_PACING_SECONDS = 1.0
FILL_WAIT_SECONDS = 20
MAX_QUOTE_DEVIATION = 0.15           # drop a live quote more than 15% away from the last close
MAX_QUOTE_SPREAD = 0.03              # use the bid/ask midpoint only if the spread is under 3%
TOKEN_WARN_DAYS = 3
FINAL_STATUSES = {'FILLED', 'CANCELLED', 'CANCELED', 'REJECTED', 'FAILED', 'EXPIRED'}
TRADE_LOG_COLUMNS = ['timestamp', 'date', 'mode', 'side', 'ticker', 'shares', 'ref_price', 'limit_price', 'status',
                     'filled_qty', 'filled_price', 'fee', 'client_order_id', 'reason']

log = logging.getLogger('blend')


# ---------------------------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------------------------
class _MaskMoneyFormatter(logging.Formatter):
    """For public logs: hide dollar amounts and share counts (formats a copy; the file log keeps
    the full message)."""
    PAT = [(re.compile(r'\$-?[\d,]+(\.\d+)?'), '$***'),
           (re.compile(r'(shares?[=: ]+)-?[\d.]+'), r'\1***'),
           (re.compile(r'(?<![\d.])-?\d+\.\d{4,}(?!\d)'), '***')]      # share counts (4+ decimals); prices have 2

    def format(self, record):
        msg = super().format(record)
        for pat, rep in self.PAT:
            msg = pat.sub(rep, msg)
        return msg


def setup_logging() -> None:
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    log.setLevel(logging.INFO)
    log.handlers.clear()
    fh = logging.FileHandler(LOG_PATH)
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(_MaskMoneyFormatter(fmt._fmt) if os.environ.get('BLEND_PUBLIC_LOGS') == '1' else fmt)
    log.addHandler(sh)
    log.propagate = False


def silence_webull_sdk() -> None:
    """The SDK's error logs include the access token, app key and account id."""
    for name in list(logging.Logger.manager.loggerDict):
        if name.startswith('webull'):
            lg = logging.getLogger(name)
            lg.handlers.clear()
            lg.addHandler(logging.NullHandler())
            lg.propagate = False
            lg.disabled = True


# ---------------------------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------------------------
def month_sessions(day: pd.Timestamp) -> pd.DatetimeIndex:
    start = day.replace(day=1)
    return SIG.nyse_sessions(start, start + pd.offsets.MonthEnd(0))


def trading_day_of_month(day: pd.Timestamp) -> int:
    """1 for the first NYSE session of the month, 2 for the second, ...; 0 if not a session."""
    s = month_sessions(day)
    return int(np.flatnonzero(s == day)[0]) + 1 if day in s else 0


def within(now_ct: pd.Timestamp, hm: tuple, tol_min: int) -> bool:
    minutes = now_ct.hour * 60 + now_ct.minute + now_ct.second / 60
    return abs(minutes - (hm[0] * 60 + hm[1])) <= tol_min


# ---------------------------------------------------------------------------------------------
# State and trade log
# ---------------------------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {'month': None, 'rebalance_date': None, 'targets': {}, 'queue': {}, 'rebalance_done': False,
            'topup_dates': [], 'open_orders': [], 'last_run': None}


def _fingerprint(d: dict, *ignore: str) -> str:
    return json.dumps({k: v for k, v in d.items() if k not in ignore}, sort_keys=True, default=str)


def save_state(state: dict) -> None:
    state['last_run'] = pd.Timestamp.now(tz='UTC').isoformat()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True, default=str))
    os.replace(tmp, STATE_PATH)


def append_trade_log(rows: list[dict]) -> None:
    if not rows:
        return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    new = not TRADE_LOG_PATH.exists()
    with open(TRADE_LOG_PATH, 'a', newline='') as f:
        w = csv.DictWriter(f, fieldnames=TRADE_LOG_COLUMNS)
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, '') for k in TRADE_LOG_COLUMNS})


# ---------------------------------------------------------------------------------------------
# Webull
# ---------------------------------------------------------------------------------------------
class Broker:
    """The few Webull calls the blend needs. Read-only except place()."""

    def __init__(self):
        os.environ.setdefault('WEBULL_OPENAPI_TOKEN_DIR', str(TOKEN_DIR))
        from webull.core.client import ApiClient
        from webull.trade.trade_client import TradeClient
        from webull_common import WEBULL_REGION_ID, _as_json, load_webull_credentials
        self._as_json = _as_json
        creds = load_webull_credentials()
        if creds is None:
            raise RuntimeError('Webull credentials not configured (see webull_credentials.env.example)')
        api = ApiClient(creds['app_key'], creds['app_secret'], WEBULL_REGION_ID)
        api._stream_logger_set = True        # stop TradeClient from adding its stdout/file loggers
        api._file_logger_set = True
        silence_webull_sdk()
        self.client = TradeClient(api)
        silence_webull_sdk()
        self.account_id = creds.get('account_id')
        if not self.account_id:
            raise RuntimeError('pin WEBULL_ACCOUNT_ID in the credentials (the blend never guesses the account)')

    def balance(self) -> dict:
        b = self._as_json(self.client.account_v2.get_account_balance(self.account_id))
        assets = b.get('account_currency_assets', [])
        return next((a for a in assets if a.get('currency') == 'USD'), assets[0] if assets else {})

    def settled_cash(self) -> float:
        return float(self.balance()['settled_cash'])

    def raw_positions(self) -> list[dict]:
        rows = self._as_json(self.client.account_v2.get_account_position(self.account_id))
        return rows if isinstance(rows, list) else []

    def positions(self) -> dict[str, float]:
        return {r['symbol']: float(r['quantity']) for r in self.raw_positions()
                if r.get('symbol') and r.get('quantity') is not None}

    def place(self, order: O.Order, limit_price: float) -> tuple[str, str]:
        """Returns (client_order_id, status). Field names confirmed against the live API
        (webull_common.place_order, 2026-10-05)."""
        coid = str(uuid.uuid4())
        spec = {'client_order_id': coid, 'market': 'US', 'instrument_type': 'EQUITY', 'symbol': order.ticker,
                'side': order.side, 'order_type': 'LIMIT', 'limit_price': limit_price, 'entrust_type': 'QTY',
                'quantity': order.shares, 'time_in_force': 'DAY', 'support_trading_session': 'N'}
        try:
            self._as_json(self.client.order_v3.preview_order(self.account_id, [spec]))
            self._as_json(self.client.order_v3.place_order(self.account_id, [spec]))
            return coid, 'SUBMITTED'
        except Exception as exc:                       # message only: never the SDK's request dump
            return coid, f'FAILED: {type(exc).__name__}: {str(exc)[:200]}'

    def order_fill(self, client_order_id: str) -> dict:
        """{status, filled_qty, filled_price, fees}. Field names confirmed 2026-12-24 (get_order_detail)."""
        d = self._as_json(self.client.order_v3.get_order_detail(self.account_id, client_order_id))
        o = (d.get('orders') or [{}])[0]
        fees = sum(float(f.get('amount', 0) or 0) for f in (o.get('fees') or []) if isinstance(f, dict))
        return {'status': str(o.get('status', 'UNKNOWN')).upper(), 'filled_qty': float(o.get('filled_quantity') or 0),
                'filled_price': float(o.get('filled_price') or 0), 'fees': fees}


def token_days_left() -> float | None:
    f = TOKEN_DIR / 'token.txt'
    try:
        exp = pd.Timestamp(int(f.read_text().splitlines()[1]), unit='ms', tz='UTC')
        return (exp - pd.Timestamp.now(tz='UTC')).total_seconds() / 86400
    except Exception:
        return None


def buy_limit_price(ref: float) -> float:
    return float(np.floor(O.buy_limit(ref) * 100) / 100)        # rounded DOWN: never above the sizing price


def sell_limit_price(ref: float) -> float:
    return round(ref * (1 - O.LIMIT_OFFSET_BPS / 10_000), 2)


# ---------------------------------------------------------------------------------------------
# Prices
# ---------------------------------------------------------------------------------------------
def live_prices(tickers: list[str], last_close: pd.Series, today: pd.Timestamp) -> dict[str, float]:
    """Alpaca real-time IEX: latest trade if it's from today's session, else the bid/ask midpoint
    if the spread is tight, else the last trade. Anything more than MAX_QUOTE_DEVIATION from the
    last daily close is dropped (that name isn't traded this run)."""
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockLatestQuoteRequest, StockLatestTradeRequest
    from alpaca_common import build_data_client
    client = build_data_client()

    def batch(req_cls, getter, syms):
        try:
            return getter(req_cls(symbol_or_symbols=syms, feed=DataFeed.IEX))
        except Exception:                    # one bad symbol fails the batch: retry one by one
            out = {}
            for s in syms:
                try:
                    out.update(getter(req_cls(symbol_or_symbols=[s], feed=DataFeed.IEX)))
                except Exception:
                    log.warning('no IEX data for %s', s)
            return out

    syms = sorted(set(tickers))
    trades = batch(StockLatestTradeRequest, client.get_stock_latest_trade, syms)
    quotes = batch(StockLatestQuoteRequest, client.get_stock_latest_quote, syms)
    out = {}
    for s in syms:
        t, q = trades.get(s), quotes.get(s)
        px, src = None, ''
        if t is not None and pd.Timestamp(t.timestamp).tz_convert('America/New_York').normalize().tz_localize(None) == today:
            px, src = float(t.price), 'trade'
        elif q is not None and q.bid_price and q.ask_price and (q.ask_price - q.bid_price) / q.ask_price < MAX_QUOTE_SPREAD:
            px, src = (float(q.bid_price) + float(q.ask_price)) / 2, 'mid'
        elif t is not None:
            px, src = float(t.price), 'stale trade'
        ref = last_close.get(s)
        if px is None:
            log.warning('%s: no live price; not traded this run', s)
            continue
        if ref is not None and pd.notna(ref) and abs(px / ref - 1) > MAX_QUOTE_DEVIATION:
            log.warning('%s: live price %.2f (%s) is %.0f%% from the last close %.2f; not traded this run',
                        s, px, src, (px / ref - 1) * 100, ref)
            continue
        if src != 'trade':
            log.info('%s: using %s price %.2f', s, src, px)
        out[s] = px
    return out


PRICE_SOURCE = 'live'                # 'close' for a --force-date in the past (today's quotes would be meaningless)


def get_prices(tickers: list[str], last_close: pd.Series, today: pd.Timestamp, commit: bool) -> dict[str, float]:
    if PRICE_SOURCE == 'close':
        log.info('pricing at the previous close (--force-date in the past)')
        return last_close.dropna().to_dict()
    prices = live_prices(tickers, last_close, today)
    if not prices and not commit and len(last_close):
        log.warning('no live prices; using last closes (dry-run only)')
        prices = last_close.dropna().to_dict()
    return prices


class SimBroker:
    """--simulate: no Webull at all. Every order fills in full at its reference price; the account's
    cash and positions are the ledger's."""

    def __init__(self, ledger: Ledger, today: pd.Timestamp):
        self.ledger, self.today, self.fills = ledger, today, {}

    def balance(self) -> dict:
        return {}

    def settled_cash(self) -> float:
        return self.ledger.settled_cash(self.today)

    def positions(self) -> dict[str, float]:
        return dict(self.ledger.positions)

    def place(self, order: O.Order, limit_price: float) -> tuple[str, str]:
        coid = f'sim-{uuid.uuid4()}'
        self.fills[coid] = {'status': 'FILLED', 'filled_qty': order.shares, 'filled_price': order.ref_price, 'fees': 0.0}
        return coid, 'SUBMITTED'

    def order_fill(self, client_order_id: str) -> dict:
        return self.fills[client_order_id]


# ---------------------------------------------------------------------------------------------
# Fills
# ---------------------------------------------------------------------------------------------
def sync_open_orders(broker: Broker, state: dict, ledger: Ledger, today: pd.Timestamp) -> list[dict]:
    """Book new fills of orders placed by earlier runs (or earlier in this run)."""
    rows, keep = [], []
    for oo in state.get('open_orders', []):
        try:
            f = broker.order_fill(oo['client_order_id'])
        except Exception as exc:
            log.warning('could not read order %s (%s %s): %s', oo['client_order_id'], oo['side'], oo['ticker'], type(exc).__name__)
            keep.append(oo)
            continue
        new_qty = f['filled_qty'] - oo.get('applied_qty', 0.0)
        if new_qty > 1e-9:
            # Webull reports cumulative quantity, AVERAGE price and cumulative fee for the whole order, so a
            # second partial fill is booked at its own incremental price and fee.
            value = f['filled_qty'] * f['filled_price']
            price = (value - oo.get('applied_value', 0.0)) / new_qty
            if not price > 0:
                price = f['filled_price']
            fee = max(f['fees'] - oo.get('applied_fee', 0.0), 0.0)
            if oo['side'] == 'BUY':
                ledger.apply_buy(oo['ticker'], new_qty, price, fee)
            else:
                ledger.apply_sell(oo['ticker'], new_qty, price, today, fee)
            oo.update(applied_qty=f['filled_qty'], applied_fee=f['fees'], applied_value=value)
            log.info('fill: %s %s %.5f shares @ %.2f (%s)', oo['side'], oo['ticker'], new_qty, price, f['status'])
            rows.append({'timestamp': pd.Timestamp.now(tz='UTC').isoformat(), 'date': str(today.date()), 'mode': 'fill', 'side': oo['side'],
                         'ticker': oo['ticker'], 'status': f['status'], 'filled_qty': round(new_qty, 6),
                         'filled_price': round(price, 6), 'fee': round(fee, 6), 'client_order_id': oo['client_order_id']})
        age = len(SIG.nyse_sessions(pd.Timestamp(oo['placed']), today)) - 1
        if f['status'] not in FINAL_STATUSES and age < 2:
            keep.append(oo)
            continue
        if f['status'] not in FINAL_STATUSES:
            log.warning('order %s %s still %s after %d sessions; no longer tracked', oo['side'], oo['ticker'], f['status'], age)
        short = oo.get('shares', 0.0) - f['filled_qty']
        if short > 1e-6:
            if oo['side'] == 'BUY' and oo['ticker'] in state.get('targets', {}):
                state.setdefault('queue', {})[oo['ticker']] = state['targets'][oo['ticker']]
                log.warning('BUY %s ended %s with %.5f of %.5f shares filled; back in the queue for the top-up days',
                            oo['ticker'], f['status'], f['filled_qty'], oo.get('shares', 0.0))
            elif oo['side'] == 'SELL':
                log.warning('SELL %s ended %s with %.5f of %.5f shares filled; the rest stays until next month '
                            '(sell it in the app and the ledger will follow)', oo['ticker'], f['status'], f['filled_qty'], oo.get('shares', 0.0))
    state['open_orders'] = keep
    return rows


def execute(orders: list[O.Order], broker: Broker | None, commit: bool, mode: str, state: dict,
            today: pd.Timestamp, persist=None) -> list[dict]:
    """Places the orders. With `persist`, state + ledger are written right after each placed order, so a
    cancelled or crashed run leaves a record of every order it sent (the next run syncs them and won't
    place them again)."""
    rows = []
    for o in orders:
        limit = buy_limit_price(o.ref_price) if o.side == 'BUY' else sell_limit_price(o.ref_price)
        row = {'timestamp': pd.Timestamp.now(tz='UTC').isoformat(), 'date': str(today.date()), 'mode': mode, 'side': o.side, 'ticker': o.ticker,
               'shares': o.shares, 'ref_price': round(o.ref_price, 4), 'limit_price': limit, 'reason': o.reason}
        if not commit:
            row['status'] = 'DRY_RUN'
            log.info('DRY-RUN %s %s shares=%.5f limit=%.2f ($%.2f) [%s]', o.side, o.ticker, o.shares, limit, o.notional, o.reason)
        else:
            coid, status = broker.place(o, limit)
            row.update(status=status, client_order_id=coid)
            log.info('%s %s shares=%.5f limit=%.2f ($%.2f) -> %s', o.side, o.ticker, o.shares, limit, o.notional, status)
            if status == 'SUBMITTED':
                state['open_orders'].append({'client_order_id': coid, 'ticker': o.ticker, 'side': o.side,
                                             'shares': o.shares, 'placed': str(today.date()), 'applied_qty': 0.0})
                if persist:
                    persist()
            elif o.side == 'BUY' and o.ticker in state.get('targets', {}):
                # Rejected on placement (e.g. Webull's "fractional limit orders under 1 share must be
                # marketable"): back in the queue so a top-up day retries it, like a buy that expired.
                state.setdefault('queue', {})[o.ticker] = state['targets'][o.ticker]
                log.warning('%s buy rejected on placement; queued for the next top-up day', o.ticker)
                if persist:
                    persist()
            time.sleep(ORDER_PACING_SECONDS)
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------------------------
NOTIFY = True


def notify(subject: str, lines: list[str], table: pd.DataFrame | None = None, public_summary: list[str] | None = None) -> None:
    if not NOTIFY:
        log.info('(notification suppressed) %s', subject)
        for line in lines:
            log.info('    %s', line)
        if table is not None and len(table) and os.environ.get('BLEND_PUBLIC_LOGS') != '1':
            log.info('\n%s', table.to_string(index=False, float_format=lambda x: f'{x:,.4f}'))
        return
    html = '<br>'.join(lines)
    if table is not None and len(table):
        html += '<br><br>' + table.to_html(index=False, float_format=lambda x: f'{x:,.4f}')
    try:
        from webull_common import send_email
        send_email(subject, html, log)
    except Exception as exc:
        log.warning('email not sent: %s', type(exc).__name__)
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a') as f:
            f.write(f'### {subject}\n\n' + '\n'.join(f'- {x}' for x in (public_summary or [])) + '\n')


# ---------------------------------------------------------------------------------------------
# Cutover reminder (LIVE_SETUP_PLAN.md Step 7): emailed on the last trading day of a month while
# DRY_RUN is still True, so it stops by itself once cutover.py --apply has flipped DRY_RUN.
# ---------------------------------------------------------------------------------------------
CUTOVER_STEPS = [
    '<b>1. Stop the 2-hour strategy</b> after its 3:30 PM ET run has finished (you get a separate email then):<br>'
    '<code>touch relative_strength_rotation/live/KILL_SWITCH_WEBULL_INTRADAY</code><br>'
    '<code>git pull --rebase</code>, then add, commit and push that file.<br>'
    'Disable (don\'t delete) the 2-hour job(s) on cron-job.org.',
    '<b>2. ~5:30 PM ET: the picks email.</b> Check each pick against your screener; veto any by adding it '
    'to <code>momentum_blend/EXCLUDE.txt</code>.',
    '<b>3. After ~6:00 PM ET:</b> <code>git pull --rebase</code>, then <code>python momentum_blend/live/cutover.py</code>. '
    'It should say READY. Check the adopt list (only the 2-hour positions), the ignore list (your personal '
    'holdings) and the day-1 plan.',
    '<b>4.</b> <code>python momentum_blend/live/cutover.py --apply</code>, then commit, '
    '<code>git pull --rebase</code> and push what it prints.',
    '<b>Deadline:</b> pushed before the next session\'s 9:30 AM ET (the 2-hour strategy\'s first slot; the blend '
    'runs at 9:45 AM ET).',
]
KILL_SWITCH_2H = WEBULL_LIVE / 'KILL_SWITCH_WEBULL_INTRADAY'


def remind_stop_2h(now_ct: pd.Timestamp) -> int:
    """Called by the 2-hour workflow after each run. Emails once, after its last run (2:30 PM CT / 3:30 PM ET)
    on the last trading day of the month, while the cutover is pending. Never touches Webull."""
    today = now_ct.tz_localize(None).normalize()
    if not DRY_RUN:
        log.info('stop-2h reminder: the blend is live; nothing to do'); return 0
    if KILL_SWITCH_2H.exists():
        log.info('stop-2h reminder: kill switch already committed; nothing to do'); return 0
    if trading_day_of_month(today) == 0 or today != month_sessions(today)[-1]:
        log.info('stop-2h reminder: not the last trading day of the month'); return 0
    if not within(now_ct, (14, 45), 45):                 # 2:00-3:30 PM CT: only after the 2:30 PM CT run
        log.info('stop-2h reminder: not after the last 2-hour run of the day'); return 0
    notify(f'REMINDER: stop the 2-hour strategy now ({today:%a %b %-d})',
           ['The 2-hour strategy\'s last run of the day (3:30 PM ET) has just finished. Stop it now:', '',
            CUTOVER_STEPS[0], '',
            'Then, around 5:30 PM ET, the picks email arrives (step 2), and after ~6:00 PM ET you run cutover.py '
            '(steps 3-4). Details: momentum_blend/LIVE_SETUP_PLAN.md, Step 7.'],
           public_summary=['stop-2h reminder sent'])
    return 0


def cutover_reminder(today: pd.Timestamp) -> None:
    log.info('cutover reminder: last trading day of the month and DRY_RUN is still True')
    notify(f'REMINDER: momentum blend cutover today ({today:%a %b %-d})',
           ['Today is the last trading day of the month and the blend is still in dry-run mode. '
            'To go live at the next rebalance:', '', *CUTOVER_STEPS, '',
           'Details: momentum_blend/LIVE_SETUP_PLAN.md, Step 7. This reminder stops once DRY_RUN is False.'],
           public_summary=['cutover reminder sent'])


# ---------------------------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------------------------
def rebalance(today, day_n, state, ledger, broker, commit, exclude, persist=None) -> int:
    month_first = month_sessions(today)[0]
    sig = SIG.run(month_first, exclude)
    if not sig.ok:
        log.error('NO SIGNAL: %s; no trades', sig.reason)
        notify('Blend: rebalance skipped (no signal)', [sig.reason], public_summary=[sig.reason])
        return 1
    log.info('signal for %s (data through %s): %d positions, %d eligible; vetoed: %s',
             month_first.date(), sig.data_through.date(), len(sig.targets), sig.n_eligible, sig.excluded_hits or 'none')
    if commit:                                   # dry runs (often --force-date) leave no files behind
        SIG.PICKS_DIR.mkdir(exist_ok=True)
        sig.picks_table().to_csv(SIG.PICKS_DIR / f'blend_picks_{month_first:%Y-%m}.csv', index=False)

    targets = sig.targets
    last_close = pd.Series(dtype=float)        # sanity reference for live quotes
    panels_close = None
    try:
        panels_close = SIG.fetch_daily_bars(sorted(set(targets.index) | set(ledger.positions)), sig.data_through, 10)['close']
        last_close = panels_close.ffill().iloc[-1]
    except Exception as exc:
        log.warning('could not fetch last closes for the quote sanity check: %s', type(exc).__name__)
    prices = get_prices(sorted(set(targets.index) | set(ledger.positions)), last_close, today, commit)

    acct_settled = broker.settled_cash() if broker else ledger.settled_cash(today)
    budget = min(ledger.settled_cash(today), acct_settled)
    plan = O.plan_rebalance(targets, ledger.positions, prices, ledger.cash, budget)
    pending = {oo['ticker'] for oo in state.get('open_orders', [])}
    if pending:                                # orders from an interrupted run still working: don't double up
        log.warning('open orders from an earlier run, not traded again now: %s', sorted(pending))
        plan.sells = [o for o in plan.sells if o.ticker not in pending]
        plan.buys = [o for o in plan.buys if o.ticker not in pending]
    if commit:                                 # recorded before any order, so every per-order save carries it
        if state.get('rebalance_started') == f'{month_first:%Y-%m}':
            log.warning('resuming an interrupted %s rebalance (fills so far are already booked)', f'{month_first:%Y-%m}')
        state.update(rebalance_started=f'{month_first:%Y-%m}', month=f'{month_first:%Y-%m}',
                     rebalance_date=str(month_first.date()), targets=targets.round(8).to_dict(), queue=dict(plan.queue))
    log.info('NAV $%.2f; ledger settled $%.2f, account settled $%.2f -> buy budget $%.2f',
             plan.nav, ledger.settled_cash(today), acct_settled, plan.budget)
    for s in plan.skipped:
        log.info('  %s', s)

    rows = execute(plan.sells, broker, commit, 'rebalance', state, today, persist)
    rows += execute(plan.buys, broker, commit, 'rebalance', state, today, persist)
    if commit and state['open_orders']:
        time.sleep(FILL_WAIT_SECONDS)
        rows += sync_open_orders(broker, state, ledger, today)

    if commit:
        state.update(rebalance_done=True, topup_dates=[])     # queue: set above, plus any unfilled buys re-queued by the sync
        if day_n > 1:
            state['topup_dates'] = [str(d.date()) for d in month_sessions(today)[1:day_n]]   # late rebalance uses up those days
    if commit:
        append_trade_log(rows)
    pt = plan.table()
    notify(f'Blend: {"rebalance" if commit else "DRY-RUN rebalance"} {today.date()}',
           [f'NAV ${plan.nav:,.2f}; buy budget ${plan.budget:,.2f}; {len(plan.sells)} sells, {len(plan.buys)} buys; '
            f'{len(plan.queue)} names wait for settled cash', *plan.skipped],
           pt, public_summary=[f'{len(plan.sells)} sells, {len(plan.buys)} buys, {len(plan.queue)} queued',
                               f'targets: {", ".join(targets.index)}'])
    return 0


def topup(today, state, ledger, broker, commit, persist=None) -> int:
    targets = pd.Series(state['targets'], dtype=float)
    queue = state.get('queue', {})
    if not queue:
        log.info('top-up day: nothing queued')
        if commit:
            state['topup_dates'].append(str(today.date()))
        return 0
    syms = sorted(set(queue) | set(ledger.positions))
    last_close = pd.Series(dtype=float)
    try:
        last_close = SIG.fetch_daily_bars(syms, SIG.previous_session(today), 10)['close'].ffill().iloc[-1]
    except Exception as exc:
        log.warning('could not fetch last closes: %s', type(exc).__name__)
    prices = get_prices(syms, last_close, today, commit)
    acct_settled = broker.settled_cash() if broker else ledger.settled_cash(today)
    budget = min(ledger.settled_cash(today), acct_settled)
    plan = O.plan_topup(targets, queue, ledger.positions, prices, ledger.cash, budget)
    log.info('top-up: NAV $%.2f; buy budget $%.2f; %d buys', plan.nav, plan.budget, len(plan.buys))
    for s in plan.skipped:
        log.info('  %s', s)
    if commit:
        state['queue'] = dict(plan.queue)      # before the orders: the sync below may add unfilled buys back
    rows = execute(plan.buys, broker, commit, 'topup', state, today, persist)
    if commit and state['open_orders']:
        time.sleep(FILL_WAIT_SECONDS)
        rows += sync_open_orders(broker, state, ledger, today)
    if commit:
        state['topup_dates'].append(str(today.date()))
        append_trade_log(rows)
    notify(f'Blend: {"top-up" if commit else "DRY-RUN top-up"} {today.date()}',
           [f'NAV ${plan.nav:,.2f}; buy budget ${plan.budget:,.2f}; {len(plan.buys)} buys; {len(plan.queue)} still queued', *plan.skipped],
           plan.table(), public_summary=[f'{len(plan.buys)} buys, {len(plan.queue)} still queued'])
    return 0


def preview(today: pd.Timestamp, exclude: set[str], save: bool = True) -> int:
    sessions = month_sessions(today)
    if today != sessions[-1]:
        log.info('preview: %s is not the last trading day of the month; nothing to do', today.date())
        return 0
    reb = SIG.next_session(today)
    sig = SIG.run(reb, exclude)
    if not sig.ok:
        notify('Blend preview FAILED', [sig.reason], public_summary=[sig.reason])
        return 1
    pt = sig.picks_table()
    if save:
        SIG.PICKS_DIR.mkdir(exist_ok=True)
        pt.to_csv(SIG.PICKS_DIR / f'blend_preview_{reb:%Y-%m}.csv', index=False)
    lines = [f'Picks for the {reb.date()} rebalance (data through {sig.data_through.date()}).',
             'Check each against your screener; add vetoes to momentum_blend/EXCLUDE.txt (next-ranked stock takes the slot).',
             f'Vetoed this month: {sig.excluded_hits or "none"}']
    if DRY_RUN:
        lines = ['<b>REMINDER: the blend is still in dry-run mode. After reviewing these picks, finish the cutover '
                 '(steps 3-4 below) before the next session.</b>', *CUTOVER_STEPS[2:], '<hr>', *lines]
    if len(sig.flags):
        lines.append('One-day moves to check (data error or real event?): ' +
                     ', '.join(f'{r.ticker} {r.date:%Y-%m-%d} {r.one_day_return:+.0%}' for r in sig.flags.itertuples()))
    if sig.stale_tickers:
        lines.append(f'No bar on the last session: {sig.stale_tickers}')
    notify(f'Blend preview: {reb:%B %Y} picks', lines, pt.assign(weight=(pt.weight * 100).round(2)),
           public_summary=[f'{len(pt)} picks for {reb.date()}: {", ".join(pt.ticker)}'])
    log.info('preview sent: %d picks for %s', len(pt), reb.date())
    return 0


def main(argv=None, now: pd.Timestamp | None = None) -> int:
    ap = argparse.ArgumentParser(description='50/50 momentum blend on Webull')
    ap.add_argument('--confirm-live', action='store_true')
    ap.add_argument('--force-date', help='pretend today is YYYY-MM-DD (dry-run only; skips the time guard)')
    ap.add_argument('--preview', action='store_true', help='email next month\'s picks (last trading day, after the close)')
    ap.add_argument('--offline', action='store_true', help='dry-run without any Webull call (ledger stands in for the account)')
    ap.add_argument('--no-notify', action='store_true', help='no email / job summary (local testing)')
    ap.add_argument('--ledger', help='use this ledger file instead of state/blend_ledger.json (dry-run only)')
    ap.add_argument('--remind-stop-2h', action='store_true',
                    help='called by the 2-hour workflow: email the stop reminder after its last run on cutover day')
    ap.add_argument('--simulate', metavar='DIR',
                    help='dry-run rehearsal with no Webull: orders fill at the reference price and are booked to '
                         'DIR/blend_ledger.json; state, trade log and picks go to DIR too. Repeat with successive '
                         '--force-date values to walk through a month')
    args = ap.parse_args(argv)
    global NOTIFY, STATE_DIR, STATE_PATH, TRADE_LOG_PATH, PRICE_SOURCE, FILL_WAIT_SECONDS, ORDER_PACING_SECONDS
    NOTIFY = not (args.no_notify or args.simulate)     # a simulation never emails (it would look like a real trade)

    setup_logging()
    live = (not DRY_RUN) and args.confirm_live and os.environ.get('CONFIRM_LIVE') == 'YES'
    if args.force_date and live:
        log.error('--force-date is only allowed in dry-run'); return 2
    if (args.offline or args.ledger or args.simulate) and live:
        log.error('--offline, --ledger and --simulate are only allowed in dry-run'); return 2
    if args.simulate and args.ledger:
        log.error('--simulate uses DIR/blend_ledger.json; drop --ledger'); return 2
    ledger_path = Path(args.ledger) if args.ledger else LEDGER_PATH
    if args.simulate:                       # everything the run writes goes to DIR; no Webull
        sim = Path(args.simulate)
        STATE_DIR, STATE_PATH, TRADE_LOG_PATH = sim, sim / 'blend_state.json', sim / 'blend_trade_log.csv'
        SIG.PICKS_DIR = sim / 'picks'
        ledger_path = sim / 'blend_ledger.json'
        args.offline = True
        FILL_WAIT_SECONDS = ORDER_PACING_SECONDS = 0
    commit = live or bool(args.simulate)    # place orders (real or simulated) and book fills + state
    now_ct = now.tz_convert(TZ_CT) if now is not None else pd.Timestamp.now(tz=TZ_CT)
    today = pd.Timestamp(args.force_date) if args.force_date else now_ct.tz_localize(None).normalize()
    PRICE_SOURCE = 'close' if today < pd.Timestamp.now(tz=TZ_CT).tz_localize(None).normalize() else 'live'
    if args.remind_stop_2h:
        return remind_stop_2h(now_ct)
    log.info('=== blend run %s (%s)%s ===', today.date(),
             'LIVE' if live else 'SIMULATION' if args.simulate else 'DRY-RUN', ' preview' if args.preview else '')
    exclude = SIG.load_exclude()

    # 1. keep-alive + account read (read-only)
    broker = None
    if not args.offline:
        try:
            broker = Broker()
            broker.balance()
            log.info('Webull keep-alive ok; token %s days left', f'{token_days_left():.1f}' if token_days_left() is not None else '?')
        except Exception as exc:
            log.error('Webull connection failed: %s: %s', type(exc).__name__, str(exc)[:200])
            notify('Blend: Webull connection FAILED', [f'{type(exc).__name__}: {str(exc)[:200]}'],
                   public_summary=['Webull connection failed'])
            return 1
        left = token_days_left()
        if left is not None and left < TOKEN_WARN_DAYS:
            notify('Blend: Webull token expiring', [f'{left:.1f} days left; refresh WEBULL_TOKEN_FILE'],
                   public_summary=['Webull token expiring soon'])

    if args.preview:
        if not args.force_date and not within(now_ct, PREVIEW_TIME_CT, PREVIEW_TOLERANCE_MIN):
            log.info('preview outside its time window; nothing to do'); return 0
        return preview(today, exclude, save=not args.force_date)

    # 2. state, ledger, open orders
    if not ledger_path.exists():
        log.error('no ledger at %s: create it at cutover with blend_ledger.py init', ledger_path)
        notify('Blend: no ledger', ['No ledger file: create it with blend_ledger.py init, then blend_vault.py encrypt'],
               public_summary=['no ledger file'])
        return 1
    ledger = Ledger.load(ledger_path)
    state = load_state()
    before = (_fingerprint(asdict(ledger), 'updated'), _fingerprint(state, 'last_run'))
    ledger.settle(today)
    if args.simulate:
        broker = SimBroker(ledger, today)
    if broker:
        if commit:                          # book late fills FIRST: a sell that filled after the last run must
            append_trade_log(sync_open_orders(broker, state, ledger, today))   # credit its cash before reconcile
        msgs = ledger.reconcile(broker.positions())
        for m in msgs:
            log.warning('reconcile: %s', m)

    def persist() -> None:                  # called after every placed order (see execute)
        if commit:
            ledger.save(ledger_path); save_state(state)

    def finish(code: int) -> int:
        if commit:                          # write only real changes (each write becomes a vault commit)
            if _fingerprint(asdict(ledger), 'updated') != before[0] or not ledger_path.exists():
                ledger.save(ledger_path)
            if _fingerprint(state, 'last_run') != before[1] or not STATE_PATH.exists():
                save_state(state)
        log.info('=== run complete (exit %d) ===', code)
        return code

    # 3. trade?
    if KILL_SWITCH.exists():
        log.warning('KILL_SWITCH_BLEND present: no trading'); return finish(0)
    day_n = trading_day_of_month(today)
    if day_n == 0:
        log.info('%s is not an NYSE trading day', today.date()); return finish(0)
    if not args.force_date and not within(now_ct, TRADE_TIME_CT, TRADE_TOLERANCE_MIN):
        log.info('outside the %02d:%02d CT trade window; keep-alive only', *TRADE_TIME_CT); return finish(0)

    if DRY_RUN and today == month_sessions(today)[-1]:
        cutover_reminder(today)

    month = f'{today:%Y-%m}'
    done_this_month = state.get('month') == month and state.get('rebalance_done')
    if not done_this_month and day_n <= max(TOPUP_DAYS):
        if day_n > 1:
            log.warning('day-1 rebalance missing for %s; rebalancing late (trading day %d)', month, day_n)
        return finish(rebalance(today, day_n, state, ledger, broker, commit, exclude, persist))
    if done_this_month and day_n in TOPUP_DAYS and str(today.date()) not in state.get('topup_dates', []):
        return finish(topup(today, state, ledger, broker, commit, persist))
    log.info('nothing to do today (trading day %d of %s)', day_n, month)
    return finish(0)


if __name__ == '__main__':
    raise SystemExit(main())
