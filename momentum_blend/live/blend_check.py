"""After-run check for the live blend (LIVE_SETUP_PLAN.md, Step 8). Read-only: never places or cancels.

    git pull --rebase
    python momentum_blend/live/blend_check.py              # today's orders
    python momentum_blend/live/blend_check.py --date 2027-01-04

Decrypts the vault (the copy GitHub Actions just committed) into state/, then compares:
  1. every order the blend sent that day vs Webull's own record (status, filled shares, price)
     and vs what the ledger booked;
  2. ledger holdings vs the account (the account may hold MORE: your personal shares);
  3. ledger NAV vs account net liquidation minus your personal holdings;
  4. current weights vs the month's targets, and what's still queued.
Prints OK, or a list of things to look at.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import blend_vault as V    # noqa: E402
import blend_webull as W   # noqa: E402
from blend_ledger import LEDGER_PATH, Ledger   # noqa: E402

TOL_SHARES = 1e-5


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--date', help='orders placed on this day (default: today, New York)')
    ap.add_argument('--no-decrypt', action='store_true', help='use state/ as is instead of the vault copy')
    args = ap.parse_args(argv)
    W.silence_webull_sdk()
    day = pd.Timestamp(args.date) if args.date else pd.Timestamp.now(tz='America/New_York').tz_localize(None).normalize()
    if not args.no_decrypt:
        print('decrypted from vault:', V.decrypt() or 'nothing (vault empty?)')
    if not LEDGER_PATH.exists():
        print('no ledger'); return 1
    ledger = Ledger.load(LEDGER_PATH)
    state = W.load_state()
    issues: list[str] = []
    broker = W.Broker()

    # 1. orders
    print(f'\n=== Orders placed {day.date()} ===')
    log = pd.read_csv(W.TRADE_LOG_PATH) if W.TRADE_LOG_PATH.exists() else pd.DataFrame(columns=W.TRADE_LOG_COLUMNS)
    log['day'] = pd.to_datetime(log['date'])                      # the run's session date
    orders = log[(log['mode'].isin(['rebalance', 'topup'])) & (log['day'] == day)]
    fills = log[log['mode'] == 'fill'].groupby('client_order_id')['filled_qty'].sum()
    rows = []
    for o in orders.itertuples():
        booked = float(fills.get(o.client_order_id, 0.0)) if isinstance(o.client_order_id, str) else 0.0
        if not isinstance(o.client_order_id, str) or not o.client_order_id:
            rows.append({'ticker': o.ticker, 'side': o.side, 'ordered': o.shares, 'webull': o.status,
                         'filled': 0.0, 'price': None, 'booked': booked})
            issues.append(f'{o.side} {o.ticker}: {o.status}')
            continue
        try:
            f = broker.order_fill(o.client_order_id)
        except Exception as exc:
            f = {'status': f'unreadable ({type(exc).__name__})', 'filled_qty': float('nan'), 'filled_price': None}
        rows.append({'ticker': o.ticker, 'side': o.side, 'ordered': o.shares, 'webull': f['status'],
                     'filled': f['filled_qty'], 'price': f['filled_price'], 'booked': booked})
        if f['status'] not in W.FINAL_STATUSES:
            issues.append(f'{o.side} {o.ticker}: still {f["status"]} (the next run books it)')
        elif abs(f['filled_qty'] - booked) > TOL_SHARES:
            issues.append(f'{o.side} {o.ticker}: Webull filled {f["filled_qty"]:.5f}, ledger booked {booked:.5f}')
        if f['status'] in W.FINAL_STATUSES and f['filled_qty'] + TOL_SHARES < float(o.shares):
            issues.append(f'{o.side} {o.ticker}: {f["status"]} with {f["filled_qty"]:.5f} of {float(o.shares):.5f} filled')
    print(pd.DataFrame(rows).to_string(index=False) if rows else '(none)')

    # 2. holdings
    raw = {p['symbol']: p for p in broker.raw_positions() if p.get('symbol')}
    acct = {t: float(p.get('quantity') or 0) for t, p in raw.items()}
    last = {t: float(p['last_price']) for t, p in raw.items() if p.get('last_price') not in (None, '')}
    print('\n=== Ledger vs account ===')
    hold = []
    for t in sorted(set(ledger.positions) | {t for t in acct if t in state.get('targets', {})}):
        lq, aq = ledger.positions.get(t, 0.0), acct.get(t, 0.0)
        status = 'ok' if aq + TOL_SHARES >= lq else 'ACCOUNT HOLDS LESS'
        if lq == 0 and aq > 0:
            status = 'not the blend\'s (personal?)'
        hold.append({'ticker': t, 'ledger': lq, 'account': aq, 'status': status})
        if status == 'ACCOUNT HOLDS LESS':
            issues.append(f'{t}: ledger {lq:.5f} > account {aq:.5f}')
    print(pd.DataFrame(hold).to_string(index=False) if hold else '(no positions)')

    # 3. NAV and cash
    bal = broker.balance()
    personal_value = sum(max(acct[t] - ledger.positions.get(t, 0.0), 0.0) * last.get(t, 0.0) for t in acct)
    outside = float(bal['cash_balance']) - ledger.cash          # dividends/interest: stay outside the blend
    acct_part = float(bal['net_liquidation_value']) - personal_value - max(outside, 0.0)
    led_nav = ledger.nav(last)
    print(f'\n=== Value ===\nledger NAV ${led_nav:,.2f} vs account net liquidation - personal - outside cash '
          f'${acct_part:,.2f} (diff ${led_nav - acct_part:+,.2f})')
    print(f'ledger cash ${ledger.cash:,.2f} (settled ${ledger.settled_cash(day):,.2f}); '
          f'account cash ${float(bal["cash_balance"]):,.2f} (settled ${float(bal["settled_cash"]):,.2f})')
    print(f'outside cash (dividends, interest; not the blend\'s, set aside for purification): ${outside:,.2f}')
    if abs(led_nav - acct_part) > max(1.0, 0.01 * acct_part):
        issues.append(f'ledger NAV differs from the account by ${led_nav - acct_part:+,.2f}')
    if outside < -0.50:
        issues.append(f'the ledger has ${-outside:,.2f} more cash than the account (missed fee or fill?)')
    if ledger.settled_cash(day) < -0.01 or float(bal['settled_cash']) < -0.01:
        issues.append('negative settled cash')

    # 4. weights
    targets = pd.Series(state.get('targets', {}), dtype=float)
    if len(targets):
        val = pd.Series({t: q * last.get(t, 0.0) for t, q in ledger.positions.items()})
        w = pd.DataFrame({'target': targets, 'actual': val / led_nav if led_nav else 0}).fillna(0.0)
        w['gap'] = w['actual'] - w['target']
        print(f'\n=== Weights ({state.get("month")}; invested {val.sum() / led_nav:.1%}; '
              f'{len(state.get("queue", {}))} queued) ===')
        print((w.sort_values('target', ascending=False) * 100).round(2).to_string())
        stray = sorted(set(val[val > 0.01].index) - set(targets.index))
        if stray:
            print(f'held but not a target (sold at the next rebalance): {stray}')

    print()
    if issues:
        print('LOOK AT:')
        for i in issues:
            print('  -', i)
        return 1
    print('OK: every order matches Webull, the ledger matches the account.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
