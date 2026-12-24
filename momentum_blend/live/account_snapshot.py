"""Read-only snapshot of the Webull account before the 50/50 momentum blend goes live.

LIVE_SETUP_PLAN.md, Step 1.2. Prints and saves settled/unsettled cash and every position, and
flags positions the blend won't manage (tickers outside momentum_blend/universe.csv) or will sell
(tickers in momentum_blend/EXCLUDE.txt).

READ-ONLY: this script only calls get_account_balance and get_account_position. It never imports
or calls anything that places, previews or cancels an order.

Token: the Webull SDK reads conf/token.txt relative to the working directory, so this script
switches to relative_strength_rotation/live/ (where the token the live scripts use lives) before
connecting. With a valid token there, the SDK reuses it, exactly like a scheduled GitHub run.
If the token is missing or expired, the SDK asks for a new one and waits for you to approve it in
the Webull app (2FA); that is also the way to refresh it (Step 1.1).

Usage:
    python momentum_blend/live/account_snapshot.py
Output:
    momentum_blend/live/snapshots/account_YYYY-MM-DD.json (gitignored)
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
BLEND_DIR = HERE.parent
REPO = BLEND_DIR.parent
WEBULL_LIVE_DIR = REPO / 'relative_strength_rotation' / 'live'
SNAPSHOT_DIR = HERE / 'snapshots'


def load_exclude(path: Path = BLEND_DIR / 'EXCLUDE.txt') -> set[str]:
    out = set()
    if path.exists():
        for line in path.read_text().splitlines():
            t = line.split('#', 1)[0].strip().upper()
            if t:
                out.add(t)
    return out


def token_status(token_file: Path) -> str:
    if not token_file.exists():
        return 'no conf/token.txt: the SDK will request a new token (approve it in the Webull app)'
    lines = token_file.read_text().splitlines()
    try:
        exp = pd.Timestamp(int(lines[1]), unit='ms', tz='UTC')
    except (IndexError, ValueError):
        return 'conf/token.txt present but its expiry line could not be parsed'
    left = exp - pd.Timestamp.now(tz='UTC')
    status = lines[2] if len(lines) > 2 else '?'
    return f'expires {exp:%Y-%m-%d %H:%M} UTC ({left.total_seconds() / 3600:.0f} h from now), status {status}'


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format='%(levelname)s %(message)s')
    log = logging.getLogger('account_snapshot')

    universe = set(pd.read_csv(BLEND_DIR / 'universe.csv')['Ticker'])
    exclude = load_exclude()

    os.chdir(WEBULL_LIVE_DIR)                       # so the SDK finds conf/token.txt
    sys.path.insert(0, str(WEBULL_LIVE_DIR))
    from webull_common import _as_json, build_trade_client   # read-only helpers only

    print(f'Webull token: {token_status(WEBULL_LIVE_DIR / "conf" / "token.txt")}')
    trade_client, account_id = build_trade_client(log)

    balance = _as_json(trade_client.account_v2.get_account_balance(account_id))
    positions = _as_json(trade_client.account_v2.get_account_position(account_id))

    assets = balance.get('account_currency_assets', []) if isinstance(balance, dict) else []
    usd = next((a for a in assets if a.get('currency') == 'USD'), assets[0] if assets else {})
    cash_fields = {k: v for k, v in usd.items() if k != 'currency'}

    rows = []
    for p in positions if isinstance(positions, list) else []:
        sym = p.get('symbol')
        qty = float(p.get('quantity') or 0)
        cost = float(p.get('cost_price') or 0)
        last = p.get('last_price') or p.get('market_price') or p.get('price')
        mv = p.get('market_value')
        rows.append({
            'symbol': sym, 'quantity': qty, 'cost_price': cost,
            'last_price': float(last) if last not in (None, '') else None,
            'market_value': float(mv) if mv not in (None, '') else None,
            'in_blend_universe': sym in universe,
            'in_EXCLUDE': sym in exclude,
        })
    pos = pd.DataFrame(rows)

    print('\nCash (USD):')
    for k, v in cash_fields.items():
        print(f'  {k:28s} {v}')
    print(f'\nPositions: {len(pos)}')
    if len(pos):
        print(pos.to_string(index=False))
        outside = pos.loc[~pos['in_blend_universe'], 'symbol'].tolist()
        vetoed = pos.loc[pos['in_EXCLUDE'], 'symbol'].tolist()
        print('\nNot in the blend universe (the blend will never touch these; sell by hand if unwanted):',
              outside or 'none')
        print('In EXCLUDE.txt (the blend will sell these at the first rebalance, if also in the universe):',
              vetoed or 'none')
        if 'PLTR' in set(pos['symbol']):
            print('\n** PLTR is still held. It is outside the blend universe, so sell it by hand in the Webull app. **')

    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    out = SNAPSHOT_DIR / f'account_{pd.Timestamp.now(tz="America/New_York"):%Y-%m-%d}.json'
    out.write_text(json.dumps({'taken_at': pd.Timestamp.now(tz='UTC').isoformat(),
                               'cash': cash_fields, 'positions': rows,
                               'raw_balance': balance, 'raw_positions': positions}, indent=2, default=str))
    print(f'\nSaved {out.relative_to(REPO)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
