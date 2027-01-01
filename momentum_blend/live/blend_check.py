"""After-run check for the live blend (LIVE_SETUP_PLAN.md, Step 8). Read-only: never places or cancels.

    git pull --rebase
    python momentum_blend/live/blend_check.py              # today's orders
    python momentum_blend/live/blend_check.py --date 2027-01-04

GitHub Actions also runs it after every trading run (`--no-decrypt --email`): the full report goes to
your inbox and the public log gets one line without amounts. Emails only when orders were placed that
day or something needs a look, so quiet days stay quiet.

Decrypts the vault (the copy GitHub Actions just committed) into state/, then compares:
  1. every order the blend sent that day vs Webull's own record (status, filled shares, price)
     and vs what the ledger booked;
  2. ledger holdings vs the account (the account may hold MORE: your personal shares);
  3. ledger NAV vs account net liquidation minus your personal holdings;
  4. current weights vs the month's targets, and what's still queued.
Prints OK, or a list of things to look at. Things that fix themselves (an order still working, a fill
that landed after the run, which the next run books) are listed as notes, not problems.
"""
from __future__ import annotations

import argparse
import html
import io
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import blend_vault as V    # noqa: E402
import blend_webull as W   # noqa: E402
from blend_ledger import LEDGER_PATH, Ledger   # noqa: E402

TOL_SHARES = 1e-5


def run_check(day: pd.Timestamp, ledger: Ledger, state: dict, broker) -> tuple[list[str], list[str], int, str]:
    """Returns (issues, notes, number of orders that day, full report text)."""
    out = io.StringIO()
    p = lambda *a: print(*a, file=out)   # noqa: E731
    issues: list[str] = []
    notes: list[str] = []
    open_ids = {oo['client_order_id']: oo for oo in state.get('open_orders', [])}
    pending_tickers: set[str] = set()     # fills Webull has and the ledger will book at the next run

    # 1. orders
    p(f'=== Orders placed {day.date()} ===')
    log = pd.read_csv(W.TRADE_LOG_PATH) if W.TRADE_LOG_PATH.exists() else pd.DataFrame(columns=W.TRADE_LOG_COLUMNS)
    log['day'] = pd.to_datetime(log['date'])                      # the run's session date
    orders = log[(log['mode'].isin(['rebalance', 'topup'])) & (log['day'] == day)]
    fills = log[log['mode'] == 'fill'].groupby('client_order_id')['filled_qty'].sum()
    rows = []
    for o in orders.itertuples():
        booked = float(fills.get(o.client_order_id, 0.0)) if isinstance(o.client_order_id, str) else 0.0
        if not isinstance(o.client_order_id, str) or not o.client_order_id or str(o.status).startswith('FAILED'):
            rows.append({'ticker': o.ticker, 'side': o.side, 'ordered': o.shares, 'webull': str(o.status)[:60],
                         'filled': 0.0, 'price': None, 'booked': booked})
            issues.append(f'{o.side} {o.ticker}: rejected by Webull ({str(o.status)[:120]})'
                          + ('; queued for the next top-up day' if o.side == 'BUY' else ''))
            continue
        try:
            f = broker.order_fill(o.client_order_id)
        except Exception as exc:
            f = {'status': f'unreadable ({type(exc).__name__})', 'filled_qty': float('nan'), 'filled_price': None}
        rows.append({'ticker': o.ticker, 'side': o.side, 'ordered': o.shares, 'webull': f['status'],
                     'filled': f['filled_qty'], 'price': f['filled_price'], 'booked': booked})
        if f['status'].startswith('unreadable'):
            issues.append(f'{o.side} {o.ticker}: could not read the order from Webull ({f["status"]})')
            continue
        if f['status'] not in W.FINAL_STATUSES:
            notes.append(f'{o.side} {o.ticker}: still {f["status"]}; the next run books whatever fills '
                         f'(an unfilled buy goes back in the queue)')
            pending_tickers.add(o.ticker)
            continue
        if abs(f['filled_qty'] - booked) > TOL_SHARES:
            if o.client_order_id in open_ids:                     # the run hasn't synced it yet
                notes.append(f'{o.side} {o.ticker}: filled {f["filled_qty"]:.5f} after the run; the next run books it')
                pending_tickers.add(o.ticker)
            else:
                issues.append(f'{o.side} {o.ticker}: Webull filled {f["filled_qty"]:.5f}, ledger booked {booked:.5f}')
        if f['filled_qty'] + TOL_SHARES < float(o.shares):
            msg = f'{o.side} {o.ticker}: {f["status"]} with {f["filled_qty"]:.5f} of {float(o.shares):.5f} filled'
            if o.side == 'BUY':
                notes.append(msg + '; the rest goes back in the queue for a top-up day')
            else:
                issues.append(msg + '; the rest stays until next month or a manual sale')
    p(pd.DataFrame(rows).to_string(index=False) if rows else '(none)')

    # orders from EARLIER days the ledger hasn't fully booked yet (e.g. a check run before the next session's
    # run): Webull's fills are ahead of the ledger until that run, so they're pending, not mismatches
    today_ids = {c for c in orders['client_order_id'] if isinstance(c, str)}
    for coid, oo in open_ids.items():
        if coid in today_ids:
            continue
        try:
            f = broker.order_fill(coid)
        except Exception:
            continue
        if f['status'] not in W.FINAL_STATUSES or f['filled_qty'] > float(oo.get('applied_qty', 0.0)) + TOL_SHARES:
            notes.append(f'{oo["side"]} {oo["ticker"]} (placed {oo.get("placed")}): {f["status"]}, '
                         f'{f["filled_qty"]:.5f} filled; the next run books it')
            pending_tickers.add(oo['ticker'])

    # 2. holdings
    raw = {q['symbol']: q for q in broker.raw_positions() if q.get('symbol')}
    acct = {t: float(q.get('quantity') or 0) for t, q in raw.items()}
    # Price each position the way Webull's net liquidation does (market_value / quantity).
    # last_price can sit ~0.2% away from it, which across ~$550 of personal holdings is
    # about $1 of noise in the NAV comparison; last_price is only the fallback.
    last = {}
    for t, q in raw.items():
        mv, qty = q.get('market_value'), float(q.get('quantity') or 0)
        if mv not in (None, '') and qty > 0:
            last[t] = float(mv) / qty
        elif q.get('last_price') not in (None, ''):
            last[t] = float(q['last_price'])
    p('\n=== Ledger vs account ===')
    hold = []
    for t in sorted(set(ledger.positions) | {t for t in acct if t in state.get('targets', {})}):
        lq, aq = ledger.positions.get(t, 0.0), acct.get(t, 0.0)
        status = 'ok' if aq + TOL_SHARES >= lq else 'ACCOUNT HOLDS LESS'
        if lq == 0 and aq > 0:
            status = 'not booked yet' if t in pending_tickers else 'not the blend\'s (personal?)'
        hold.append({'ticker': t, 'ledger': lq, 'account': aq, 'status': status})
        if status == 'ACCOUNT HOLDS LESS':
            if t in pending_tickers:
                notes.append(f'{t}: account holds less than the ledger until the next run books the sale')
            else:
                issues.append(f'{t}: ledger {lq:.5f} > account {aq:.5f}')
    p(pd.DataFrame(hold).to_string(index=False) if hold else '(no positions)')

    # 3. NAV and cash
    bal = broker.balance()
    personal_value = sum(max(acct[t] - ledger.positions.get(t, 0.0), 0.0) * last.get(t, 0.0)
                         for t in acct if t not in pending_tickers)
    outside = float(bal['cash_balance']) - ledger.cash          # dividends/interest: stay outside the blend
    acct_part = float(bal['net_liquidation_value']) - personal_value - max(outside, 0.0)
    led_nav = ledger.nav(last)
    p(f'\n=== Value ===\nledger NAV ${led_nav:,.2f} vs account net liquidation - personal - outside cash '
      f'${acct_part:,.2f} (diff ${led_nav - acct_part:+,.2f})')
    p(f'ledger cash ${ledger.cash:,.2f} (settled ${ledger.settled_cash(day):,.2f}); '
      f'account cash ${float(bal["cash_balance"]):,.2f} (settled ${float(bal["settled_cash"]):,.2f})')
    p(f'outside cash (dividends, interest; not the blend\'s, set aside for purification): ${outside:,.2f}')
    cash_msgs = []
    if abs(led_nav - acct_part) > max(1.0, 0.01 * acct_part):
        cash_msgs.append(f'ledger NAV differs from the account by ${led_nav - acct_part:+,.2f}')
    if outside < -0.50:
        cash_msgs.append(f'the ledger has ${-outside:,.2f} more cash than the account (missed fee or fill?)')
    for m in cash_msgs:                  # unbooked fills move account cash before the ledger's: expected
        if pending_tickers:
            notes.append(m + ' (expected until the next run books the pending fills)')
        else:
            issues.append(m)
    if ledger.settled_cash(day) < -0.01 or float(bal['settled_cash']) < -0.01:
        issues.append('negative settled cash')

    # 4. weights
    targets = pd.Series(state.get('targets', {}), dtype=float)
    if len(targets):
        val = pd.Series({t: q * last.get(t, 0.0) for t, q in ledger.positions.items()}, dtype=float)
        w = pd.DataFrame({'target': targets, 'actual': val / led_nav if led_nav else 0}).fillna(0.0)
        w['gap'] = w['actual'] - w['target']
        p(f'\n=== Weights ({state.get("month")}; invested {val.sum() / led_nav:.1%}; '
          f'{len(state.get("queue", {}))} queued) ===')
        p((w.sort_values('target', ascending=False) * 100).round(2).to_string())
        stray = sorted(set(val[val > 0.01].index) - set(targets.index))
        if stray:
            p(f'held but not a target (sold at the next rebalance): {stray}')

    p()
    if issues:
        p('LOOK AT:')
        for i in issues:
            p('  -', i)
    if notes:
        p('Notes (these fix themselves):')
        for n in notes:
            p('  -', n)
    if not issues:
        p('OK: every order matches Webull, the ledger matches the account.')
    return issues, notes, len(orders), out.getvalue()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--date', help='orders placed on this day (default: today, New York)')
    ap.add_argument('--no-decrypt', action='store_true', help='use state/ as is instead of the vault copy')
    ap.add_argument('--email', action='store_true',
                    help='for GitHub Actions: email the full report (only if there were orders or issues) '
                         'and print one line without amounts (the Actions log is public)')
    args = ap.parse_args(argv)
    W.silence_webull_sdk()
    day = pd.Timestamp(args.date) if args.date else pd.Timestamp.now(tz='America/New_York').tz_localize(None).normalize()
    if not args.no_decrypt:
        print('decrypted from vault:', V.decrypt() or 'nothing (vault empty?)')
    if not LEDGER_PATH.exists():
        print('no ledger'); return 1
    if args.email:                      # public log: never a traceback (the Webull SDK's errors can carry credentials)
        try:
            issues, notes, n_orders, report = run_check(day, Ledger.load(LEDGER_PATH), W.load_state(), W.Broker())
        except Exception as exc:
            W.notify(f'Blend check {day.date()}: FAILED to run', [html.escape(f'{type(exc).__name__}: {str(exc)[:300]}')],
                     public_summary=['after-run check failed to run'])
            print(f'blend check {day.date()}: FAILED to run ({type(exc).__name__}); details emailed')
            return 1
    else:
        issues, notes, n_orders, report = run_check(day, Ledger.load(LEDGER_PATH), W.load_state(), W.Broker())

    if not args.email:
        print('\n' + report)
        return 1 if issues else 0

    verdict = f'LOOK AT ({len(issues)})' if issues else 'OK'
    public = (f'blend check {day.date()}: {verdict}; {n_orders} orders, {len(notes)} notes'
              + ('; full report emailed' if n_orders or issues else '; nothing to report, no email'))
    if n_orders or issues:
        W.notify(f'Blend check {day.date()}: {verdict}', [f'<pre style="font-size:12px">{html.escape(report)}</pre>'],
                 public_summary=[public])
    print(public)
    return 1 if issues else 0


if __name__ == '__main__':
    raise SystemExit(main())
