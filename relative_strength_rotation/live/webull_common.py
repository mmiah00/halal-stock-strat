"""Shared Webull broker-interaction logic, used by both relative_strength_rotation_webull.py
(monthly rebalance) and relative_strength_rotation_webull_intraday.py (2-hour rebalance).

Every request field name here was verified by reading the installed SDK's source
(webull-openapi-python-sdk). Every RESPONSE shape was verified against the real account on
2026-10-02 — see the comments on each extractor for exactly what was confirmed. There is no
Webull sandbox; this is the only verification available short of a real order.

Kept in one place deliberately: these functions required real debugging against the live API
(raw requests.Response objects needing .json(), a broken /trade/security endpoint needing the
market-data side's list_instruments instead, real balance/position field names) and duplicating
that across two scripts would let them silently drift apart.
"""
from __future__ import annotations

import os
import smtplib
import uuid
from email.mime.text import MIMEText
from pathlib import Path

import pandas as pd

try:
    from webull.core.client import ApiClient
    from webull.trade.trade_client import TradeClient
except ImportError as exc:
    raise ImportError('Install the SDK first: pip install webull-openapi-python-sdk') from exc

HERE = Path(__file__).resolve().parent
CREDENTIALS_PATH = HERE / 'webull_credentials.env'
EMAIL_CREDENTIALS_PATH = HERE / 'email_credentials.env'

WEBULL_REGION_ID = 'us'
WEBULL_MARKET = 'US'
LIMIT_OFFSET_BPS = 100  # suggested marketable limit: buy at last*(1+offset), sell at last*(1-offset)
# Widened from 50bps on 2026-10-15 after repeated OPENAPI_FRACT_NO_MKT_LMT_QTY_GREAT_1 failures
# (e.g. SELL CRWD, BUY DHI that day): ref_price is captured early in the cycle, before the other
# ~130 tickers get fetched (a couple of minutes later), so by the time the order is placed the
# market can have drifted past a tight collar — Webull's fractional-order marketability check is
# stricter about this than a typical limit order. At this account's trade sizes (~$10-15/order),
# 100bps of extra worst-case slippage is a few cents, a small guaranteed cost traded for fewer
# failed rebalance legs. Revisit if failures persist even at this width — the real fix then would
# be re-quoting right before each order instead of reusing the ranking-fetch price, at the cost of
# more Webull API calls (which are already the thing getting 429-rate-limited).


# --------------------------------------------------------------------------------------
# Credentials
# --------------------------------------------------------------------------------------
def load_webull_credentials() -> dict | None:
    """Returns {'app_key', 'app_secret', 'account_id'} (account_id may be ''), or None if
    the app key/secret aren't configured. Checks OS environment variables first
    (WEBULL_APP_KEY, WEBULL_APP_SECRET, WEBULL_ACCOUNT_ID), then a local KEY=VALUE file at
    CREDENTIALS_PATH — never type these into chat, drop them directly into the file on disk."""
    values = {
        'app_key': os.environ.get('WEBULL_APP_KEY'),
        'app_secret': os.environ.get('WEBULL_APP_SECRET'),
        'account_id': os.environ.get('WEBULL_ACCOUNT_ID'),
    }
    if not (values['app_key'] and values['app_secret']) and CREDENTIALS_PATH.exists():
        file_values = {}
        for line in CREDENTIALS_PATH.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, _, val = line.partition('=')
            file_values[key.strip()] = val.strip()
        values['app_key'] = values['app_key'] or file_values.get('WEBULL_APP_KEY')
        values['app_secret'] = values['app_secret'] or file_values.get('WEBULL_APP_SECRET')
        values['account_id'] = values['account_id'] or file_values.get('WEBULL_ACCOUNT_ID')
    if not (values['app_key'] and values['app_secret']):
        return None
    return values


def _as_json(response):
    """Confirmed by testing against the real API: every TradeClient/DataClient method returns
    a raw requests.Response, not pre-parsed data — .json() must be called explicitly."""
    if hasattr(response, 'json') and callable(response.json):
        return response.json()
    return response


def build_trade_client(log) -> tuple[TradeClient, str]:
    """Connects to Webull and resolves the account_id to trade against. Returns
    (trade_client, account_id). `log` is the caller's logger, so these messages land in the
    right log file.

    There used to be a DataClient here too, for ticker -> instrument_id lookup before placing
    an order. Removed once live order testing on 2026-10-05 showed 'symbol' alone is accepted
    by the order endpoint and instrument_id isn't needed for that — see place_order."""
    creds = load_webull_credentials()
    if creds is None:
        raise RuntimeError('Webull credentials not configured — see webull_credentials.env.example')
    api_client = ApiClient(creds['app_key'], creds['app_secret'], WEBULL_REGION_ID)
    trade_client = TradeClient(api_client)

    account_id = creds.get('account_id')
    if not account_id:
        accounts = _as_json(trade_client.account_v2.get_account_list())
        log.warning('WEBULL_ACCOUNT_ID not pinned in webull_credentials.env — '
                    'account list response (pin one of these to be safe): %s', accounts)
        account_id = _first_account_id(accounts)
        if not account_id:
            raise RuntimeError('could not determine an account_id from get_account_list() — pin WEBULL_ACCOUNT_ID manually')
    return trade_client, account_id


def _first_account_id(accounts_response) -> str | None:
    data = accounts_response
    if isinstance(data, dict):
        rows = data.get('data') or data.get('accounts') or data.get('account_list') or []
    elif isinstance(data, list):
        rows = data
    else:
        rows = []
    if not rows:
        return None
    first = rows[0]
    if isinstance(first, dict):
        return first.get('account_id') or first.get('accountId') or first.get('id')
    return None


# --------------------------------------------------------------------------------------
# Account state — field names CONFIRMED against the real account (2026-10-02): balance has
# settled_cash/buying_power inside account_currency_assets[0]; positions is a bare list of
# dicts with 'symbol' and 'quantity' (both strings).
# --------------------------------------------------------------------------------------
def get_free_cash_and_positions(trade_client: TradeClient, account_id: str) -> tuple[float, dict[str, float]]:
    """Returns (free_cash, real_positions). free_cash is this account's SETTLED cash only —
    never unsettled funds, which structurally prevents good-faith violations, since a GFV
    requires buying with unsettled funds and this can never do that. real_positions is
    {ticker: shares} for EVERY position in the account, managed-universe or not — the caller's
    universe filter (see rotation_common.build_orders) decides what's actually touched."""
    balance = _as_json(trade_client.account_v2.get_account_balance(account_id))
    free_cash = _extract_free_cash(balance)

    positions_resp = _as_json(trade_client.account_v2.get_account_position(account_id))
    positions = _extract_positions(positions_resp)
    return free_cash, positions


def _extract_free_cash(balance_response) -> float:
    assets = balance_response.get('account_currency_assets', [])
    usd = next((a for a in assets if a.get('currency') == 'USD'), assets[0] if assets else None)
    if usd is None:
        raise RuntimeError(f'no account_currency_assets in balance response: {balance_response!r}')
    for key in ('settled_cash', 'buying_power', 'cash_balance'):
        if key in usd:
            return float(usd[key])
    raise RuntimeError(f'could not find a settled-cash field — inspect and fix _extract_free_cash: {balance_response!r}')


def _extract_positions(positions_response) -> dict[str, float]:
    rows = positions_response if isinstance(positions_response, list) else []
    positions = {}
    for row in rows:
        symbol = row.get('symbol')
        qty = row.get('quantity')
        if symbol and qty is not None:
            positions[symbol] = float(qty)
    return positions


def managed_nav(free_cash: float, real_positions: dict[str, float], last_price, universe: set[str]) -> float:
    """This strategy's own NAV: free cash plus the market value of whatever it has ALREADY
    bought (positions inside its managed universe only). Deliberately excludes every other
    position in the account — those were never this strategy's capital. Without including
    already-deployed capital here, the next rebalance would try to buy an entirely new
    allocation on top of what's already held, snowballing forever."""
    deployed = sum(shares * last_price[ticker] for ticker, shares in real_positions.items()
                   if ticker in universe and ticker in last_price.index and pd.notna(last_price[ticker]))
    return free_cash + deployed


# --------------------------------------------------------------------------------------
# Order placement
# --------------------------------------------------------------------------------------
def place_order(trade_client: TradeClient, account_id: str, order_spec: dict,
                 dry_run: bool, log, append_trade_log) -> None:
    """append_trade_log(timestamp, side, ticker, status, balance) is injected by the caller so
    each script's trade log stays separate (different files for the monthly vs. intraday
    scripts), while the placement logic itself stays identical."""
    ticker, side, shares, ref_price = order_spec['ticker'], order_spec['side'], order_spec['shares'], order_spec['ref_price']
    timestamp = pd.Timestamp.now(tz='UTC')

    if dry_run:
        log.info('DRY-RUN %s %s shares=%.6f ref_price=%.4f notional=$%.2f', side, ticker, shares, ref_price, order_spec['notional'])
        status = 'DRY_RUN'
    else:
        offset = 1 + LIMIT_OFFSET_BPS / 10_000 * (1 if side == 'BUY' else -1)
        limit_price = round(ref_price * offset, 2)
        # Field names below were confirmed by live trial against the real order/preview
        # endpoint on 2026-10-05 — several differ from what the SDK's own bundled classes
        # suggest (e.g. 'qty'/'tif' there vs. 'quantity'/'time_in_force' here), and
        # 'entrust_type'/'support_trading_session' aren't in the SDK's builders at all.
        # 'symbol' alone is sufficient — instrument_id (from list_instruments) is NOT
        # required for placing an order, only for other lookups.
        new_order = {
            'client_order_id': str(uuid.uuid4()),
            'market': WEBULL_MARKET,
            'instrument_type': 'EQUITY',
            'symbol': ticker,
            'side': side,
            'order_type': 'LIMIT',
            'limit_price': limit_price,
            'entrust_type': 'QTY',
            'quantity': round(shares, 5),  # confirmed limit (2026-10-05): fractional order quantity allows at most 5 decimal places
            'time_in_force': 'DAY',
            'support_trading_session': 'N',  # regular trading hours only, matching useRTH=True on the IBKR side
        }
        try:
            preview = _as_json(trade_client.order_v3.preview_order(account_id, [new_order]))
            log.info('preview_order response for %s %s: %s', side, ticker, preview)
            trade = _as_json(trade_client.order_v3.place_order(account_id, [new_order]))
            log.info('place_order response for %s %s: %s', side, ticker, trade)
            status = 'SUCCESS'
        except Exception as exc:
            log.exception('order failed for %s %s', side, ticker)
            status = f'FAILED: {exc}'

    try:
        free_cash, _ = get_free_cash_and_positions(trade_client, account_id)
    except Exception:
        log.exception('could not re-read free cash after attempting %s %s', side, ticker)
        free_cash = None
    append_trade_log(timestamp, side, ticker, status, free_cash)


def confirm_live_authorized(dry_run_flag: bool, cli_confirm_live: bool) -> bool:
    return (not dry_run_flag) and cli_confirm_live and os.environ.get('CONFIRM_LIVE') == 'YES'


# --------------------------------------------------------------------------------------
# Notifications — email, not Windows toast. Switched 2026-11-28 when the intraday script moved
# to running on GitHub Actions: a toast fired via powershell.exe through WSL interop has no
# equivalent on a Linux-only, GUI-less runner, so there's no "good enough" fallback here — this
# had to become something that works from a headless environment, not a style preference.
# Reuses the same Gmail-SMTP approach already proven in relative_strength_rotation_email.py
# (and the same email_credentials.env file/convention), but duplicated here rather than
# imported from that script, since this module is meant to be usable independent of the
# monthly hypothetical-portfolio script it lives alongside.
#
# Every entry point here is meant to be wrapped by the caller in a try/except: a notification
# failure must never be allowed to affect trading logic. Unlike the old 3-line toast limit,
# email has no length constraint, so failure/no-action messages are no longer truncated.
# --------------------------------------------------------------------------------------
def load_email_credentials() -> dict | None:
    """Returns {'user', 'app_password'}, or None if not configured. Same precedence as
    load_webull_credentials(): OS environment variables first (EMAIL_SMTP_USER,
    EMAIL_SMTP_APP_PASSWORD), then a local KEY=VALUE file at EMAIL_CREDENTIALS_PATH."""
    values = {
        'user': os.environ.get('EMAIL_SMTP_USER'),
        'app_password': os.environ.get('EMAIL_SMTP_APP_PASSWORD'),
    }
    if not values['app_password'] and EMAIL_CREDENTIALS_PATH.exists():
        file_values = {}
        for line in EMAIL_CREDENTIALS_PATH.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, _, val = line.partition('=')
            file_values[key.strip()] = val.strip()
        values['user'] = values['user'] or file_values.get('EMAIL_SMTP_USER')
        values['app_password'] = values['app_password'] or file_values.get('EMAIL_SMTP_APP_PASSWORD')
    if not (values['user'] and values['app_password']):
        return None
    return values


def send_email(subject: str, html_body: str, log) -> bool:
    """Sends to itself (EMAIL_SMTP_USER as both sender and recipient), same convention as
    relative_strength_rotation_email.py. Returns False (never raises) on any failure, since
    every caller treats a notification failure as non-fatal to the actual trading cycle."""
    creds = load_email_credentials()
    if creds is None:
        log.error('no email credentials configured (see email_credentials.env.example) — notification not sent')
        return False
    try:
        msg = MIMEText(html_body, 'html')
        msg['Subject'] = subject
        msg['From'] = creds['user']
        msg['To'] = creds['user']
        with smtplib.SMTP('smtp.gmail.com', 587, timeout=20) as server:
            server.starttls()
            server.login(creds['user'], creds['app_password'])
            server.sendmail(creds['user'], [creds['user']], msg.as_string())
        log.info('notification email sent: %s', subject)
        return True
    except Exception:
        log.exception('could not send notification email (non-fatal)')
        return False


def get_cost_basis(trade_client: TradeClient, account_id: str) -> dict[str, float]:
    """{ticker: average cost per share}, straight from Webull's own position data — this is
    the broker's real cost basis, not something this project tracks itself, so it stays
    correct even if a position was opened before this popup feature existed."""
    positions_resp = _as_json(trade_client.account_v2.get_account_position(account_id))
    rows = positions_resp if isinstance(positions_resp, list) else []
    basis = {}
    for row in rows:
        symbol = row.get('symbol')
        cost_price = row.get('cost_price')
        if symbol and cost_price is not None:
            basis[symbol] = float(cost_price)
    return basis


def compute_realized_pnl(sells: list[dict], cost_basis: dict[str, float], log) -> float:
    """Sum of (sell price - cost basis) x shares, across this cycle's sell orders only — buys
    don't realize anything yet, they're just capital being deployed. This is the standard
    meaning of 'profit on a trade': gain or loss on what was actually closed, not cash flow."""
    total = 0.0
    for order in sells:
        ticker = order['ticker']
        basis = cost_basis.get(ticker)
        if basis is None:
            log.warning('no cost basis found for %s — excluding it from the realized P&L total', ticker)
            continue
        total += (order['ref_price'] - basis) * order['shares']
    return total


def build_trade_detail_html(timestamp: pd.Timestamp, sells: list[dict], buys: list[dict], net_profit: float) -> str:
    """Returns the full-detail HTML as a string, for use as an email body (MIMEText(..., 'html')).
    Used to write one file per cycle to disk for a clickable Windows toast to open; now emailed
    directly instead, since there's no local disk that survives between GitHub Actions runs for
    a later click to find."""
    def rows(orders):
        return ''.join(
            f'<tr><td class="t">{o["ticker"]}</td><td class="n">{o["shares"]:.4f}</td>'
            f'<td class="n">${o["notional"]:,.2f}</td></tr>'
            for o in orders
        ) or '<tr><td colspan="3" class="empty">none this cycle</td></tr>'

    pnl_class = 'pos' if net_profit >= 0 else 'neg'
    html = f'''<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Rotation trade — {timestamp.isoformat()}</title>
<style>
  body {{ font-family: -apple-system, "Segoe UI", sans-serif; background: #faf9f5; color: #141413;
         padding: 32px; max-width: 700px; margin: 0 auto; }}
  h1 {{ font-size: 20px; margin-bottom: 4px; }}
  .sub {{ color: #898781; font-size: 13px; margin-bottom: 24px; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 20px; }}
  th {{ text-align: left; font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em;
        color: #898781; padding: 6px 10px; border-bottom: 2px solid #e1e0d9; }}
  td {{ padding: 8px 10px; border-bottom: 1px solid #e1e0d9; font-size: 14px; }}
  td.n {{ text-align: right; font-variant-numeric: tabular-nums; }}
  td.empty {{ color: #898781; font-style: italic; text-align: center; }}
  .cols {{ display: flex; gap: 24px; }}
  .col {{ flex: 1; }}
  .sell th {{ color: #d03b3b; }}
  .buy th {{ color: #0ca30c; }}
  .pnl {{ font-size: 15px; padding: 16px 20px; border-radius: 10px; background: #f2f1ec; }}
  .pnl .amt {{ font-size: 28px; font-weight: 600; font-family: ui-monospace, monospace; }}
  .pos {{ color: #0ca30c; }}
  .neg {{ color: #d03b3b; }}
</style></head><body>
  <h1>Relative strength rotation — trade executed</h1>
  <div class="sub">{timestamp.strftime('%Y-%m-%d %H:%M:%S %Z')}</div>
  <div class="cols">
    <div class="col">
      <table class="sell"><thead><tr><th>Sell</th><th>Shares</th><th>Amount</th></tr></thead>
        <tbody>{rows(sells)}</tbody></table>
    </div>
    <div class="col">
      <table class="buy"><thead><tr><th>Buy</th><th>Shares</th><th>Amount</th></tr></thead>
        <tbody>{rows(buys)}</tbody></table>
    </div>
  </div>
  <div class="pnl">Net realized P&amp;L on this cycle's sells
    <div class="amt {pnl_class}">{'+' if net_profit >= 0 else ''}{net_profit:,.2f}</div>
    <div style="color:#898781;font-size:12px;margin-top:4px">
      Only sells realize a gain/loss — buys are capital being deployed, not profit yet.</div>
  </div>
</body></html>'''
    return html


def send_trade_popup(timestamp: pd.Timestamp, sells: list[dict], buys: list[dict],
                      net_profit: float, dry_run: bool, log) -> None:
    """Emails the full-detail trade table built by build_trade_detail_html. Name kept as
    send_trade_popup (not renamed to send_trade_email) so relative_strength_rotation_webull_intraday.py
    didn't need a call-site change when this moved off Windows toasts — only the inside of this
    function changed."""
    try:
        html = build_trade_detail_html(timestamp, sells, buys, net_profit)
        prefix = '[DRY RUN] ' if dry_run else ''
        sign = '+' if net_profit >= 0 else ''
        subject = f'{prefix}Rotation: {len(sells)} sell(s), {len(buys)} buy(s) — net P&L {sign}${net_profit:,.2f}'
        send_email(subject, html, log)
    except Exception:
        log.exception('could not send trade notification (non-fatal, trading was not affected)')


def send_failure_popup(stage: str, error_message: str, log_path: Path, log) -> None:
    """Emails when a scheduled cycle fails before it ever gets to placing orders (e.g. Webull
    auth/connection failed, Alpaca data fetch failed) — the silent-failure case send_trade_popup
    doesn't cover, since that one only fires once a cycle actually has sells or buys to report.
    log_path is unused now (there's no local log file to link to from an email the way a toast
    could open one directly), kept as a parameter so call sites didn't need to change; the full,
    untruncated error message is in the email body instead — no more 120-char toast limit."""
    try:
        subject = f'Rotation FAILED: {stage}'
        html = f'<p><b>{subject}</b></p><p>{pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M %Z")}</p><pre>{error_message}</pre>'
        send_email(subject, html, log)
    except Exception:
        log.exception('could not send failure notification (non-fatal)')


def send_no_action_popup(reason: str, log_path: Path, log) -> None:
    """Emails when a cycle runs all the way through (connects to both Alpaca and Webull,
    computes a ranking) but ends up placing no orders — thin universe, basket already matches
    target, or the idempotency guard skipped a redundant run. Deliberately a different subject
    line from send_failure_popup ('no trade', not 'FAILED') so a quiet-but-healthy cycle doesn't
    read as an alarm. log_path is unused, kept for call-site compatibility — see
    send_failure_popup's docstring for why."""
    try:
        subject = 'Rotation: no trade this cycle'
        html = f'<p><b>{subject}</b></p><p>{pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M %Z")}</p><p>{reason}</p>'
        send_email(subject, html, log)
    except Exception:
        log.exception('could not send no-action notification (non-fatal)')
