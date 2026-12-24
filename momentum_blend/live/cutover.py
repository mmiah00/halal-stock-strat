"""Step 7 cutover: hand the account from the 2-hour rotation to the blend (LIVE_SETUP_PLAN.md).

Run after the 2-hour strategy's last run (Thu Dec 31, 14:30 CT) and the close, and before the blend's
first live run (Mon Jan 4, 8:45 CT):

    python momentum_blend/live/cutover.py            # checks + Jan 4 plan; changes nothing
    python momentum_blend/live/cutover.py --apply    # writes the ledger, encrypts the vault, sets DRY_RUN = False

Checks (--apply refuses unless all pass):
  1. KILL_SWITCH_WEBULL_INTRADAY is committed on origin/main (the 2-hour strategy is stopped).
  2. The market is closed for the day (no 2-hour run can still trade).
  3. Read-only account snapshot. The blend adopts the positions in the 2-hour strategy's universe
     (equities-list.csv) and ignores everything else (your personal holdings); both lists are printed.
  4. Ledger NAV = account net liquidation - ignored positions (cross-check).
  5. The signal for the next session is computable (needs the last session's bars at Alpaca).
  6. Shows the day-1 plan: sells, buys with settled cash, and what waits for the top-up days.

--apply then: backs up the provisional ledger, writes the new one to state/, encrypts vault/, and
flips DRY_RUN to False in blend_webull.py. It prints the git commands; it never commits or pushes.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

import blend_orders as O        # noqa: E402
import blend_signal as SIG      # noqa: E402
import blend_vault as V         # noqa: E402
import blend_webull as W        # noqa: E402
from blend_ledger import LEDGER_PATH, Ledger   # noqa: E402

KILL_SWITCH_2H = 'relative_strength_rotation/live/KILL_SWITCH_WEBULL_INTRADAY'
ROTATION_UNIVERSE = REPO / 'equities-list.csv'
SNAPSHOT_DIR = HERE / 'snapshots'
WEBULL_SCRIPT = HERE / 'blend_webull.py'
TZ_NY = 'America/New_York'


# ---------------------------------------------------------------------------------------------
def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(REPO))
    except ValueError:
        return str(p)


def rotation_universe(path: Path = ROTATION_UNIVERSE) -> set[str]:
    with open(path, newline='') as f:
        return {r['Ticker'] for r in csv.DictReader(f) if r['Asset Type'] == 'Stock'}


def choose_adopt(positions: list[dict], universe: set[str]) -> tuple[list[str], list[str], list[str]]:
    """(adopt, ignore, warnings). Adopt = held and in the 2-hour universe. A whole-number quantity is
    suspicious there (the 2-hour strategy buys fractions; personal buys are usually whole shares)."""
    adopt, ignore, warn = [], [], []
    for p in positions:
        sym, qty = p['symbol'], float(p['quantity'])
        if qty <= 0:
            continue
        if sym in universe:
            adopt.append(sym)
            if qty >= 1 and abs(qty - round(qty)) < 1e-9:
                warn.append(f'{sym}: whole-number quantity {qty:g}, unusual for the 2-hour strategy (personal shares?)')
        else:
            ignore.append(sym)
    return sorted(adopt), sorted(ignore), warn


def kill_switch_on_origin() -> tuple[bool, str]:
    try:
        subprocess.run(['git', '-C', str(REPO), 'fetch', '--quiet', 'origin'], check=True, timeout=60,
                       capture_output=True)
    except Exception as exc:
        return False, f'git fetch failed ({type(exc).__name__}); cannot confirm'
    r = subprocess.run(['git', '-C', str(REPO), 'cat-file', '-e', f'origin/main:{KILL_SWITCH_2H}'], capture_output=True)
    return r.returncode == 0, ('committed on origin/main' if r.returncode == 0 else 'NOT on origin/main')


def market_closed(now: pd.Timestamp) -> tuple[bool, str]:
    import pandas_market_calendars as mcal
    now_ny = now.tz_convert(TZ_NY)
    sched = mcal.get_calendar('NYSE').schedule(start_date=now_ny.date(), end_date=now_ny.date())
    if sched.empty:
        return True, f'{now_ny.date()} is not a trading day'
    open_, close = (sched[c].iloc[0].tz_convert(TZ_NY) for c in ('market_open', 'market_close'))
    if now_ny >= close + pd.Timedelta(minutes=5):
        return True, f'closed at {close:%H:%M} ET'
    if now_ny < open_ - pd.Timedelta(minutes=5):
        return True, f'opens at {open_:%H:%M} ET'
    return False, f'market open {open_:%H:%M}-{close:%H:%M} ET (now {now_ny:%H:%M} ET)'


def flip_dry_run(text: str) -> str:
    new, n = re.subn(r'^DRY_RUN = True\b', 'DRY_RUN = False', text, count=1, flags=re.M)
    if n != 1:
        raise ValueError('`DRY_RUN = True` not found in blend_webull.py (already live?)')
    return new


def take_snapshot(broker) -> dict:
    bal = broker.balance()
    rows = []
    for p in broker.raw_positions():
        if not p.get('symbol') or p.get('quantity') in (None, ''):
            continue
        rows.append({'symbol': p['symbol'], 'quantity': float(p['quantity']),
                     'cost_price': float(p.get('cost_price') or 0),
                     'last_price': float(p['last_price']) if p.get('last_price') not in (None, '') else None,
                     'market_value': float(p['market_value']) if p.get('market_value') not in (None, '') else None})
    return {'taken_at': pd.Timestamp.now(tz='UTC').isoformat(), 'cash': {k: v for k, v in bal.items() if k != 'currency'},
            'positions': rows}


# ---------------------------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Step 7 cutover (checks by default; --apply to switch)')
    ap.add_argument('--apply', action='store_true', help='write the ledger, encrypt the vault, set DRY_RUN = False')
    ap.add_argument('--adopt', help='comma-separated tickers to adopt instead of the automatic choice')
    args = ap.parse_args(argv)
    W.silence_webull_sdk()
    now = pd.Timestamp.now(tz='UTC')
    today = now.tz_convert(TZ_NY).tz_localize(None).normalize()
    problems: list[str] = []

    def check(ok: bool, label: str, detail: str) -> None:
        print(f'[{"OK" if ok else "!!"}] {label}: {detail}')
        if not ok:
            problems.append(label)

    print('=== Step 7 cutover', '(APPLY)' if args.apply else '(check only)', '===\n')
    ks_ok, ks_msg = kill_switch_on_origin()
    check(ks_ok, '2-hour kill switch', ks_msg)
    mc_ok, mc_msg = market_closed(now)
    check(mc_ok, 'market closed', mc_msg)
    print('[--] cron-job.org: disable the 2-hour jobs yourself (not checkable from here)')

    # 3. snapshot
    broker = W.Broker()
    snap = take_snapshot(broker)
    SNAPSHOT_DIR.mkdir(exist_ok=True)
    snap_path = SNAPSHOT_DIR / f'account_{today:%Y-%m-%d}_cutover.json'
    snap_path.write_text(json.dumps(snap, indent=2, default=str))
    print(f'\nSnapshot saved: {_rel(snap_path)}')
    cash = snap['cash']
    print(f"Account: net liquidation ${float(cash['net_liquidation_value']):,.2f}; cash ${float(cash['cash_balance']):,.2f} "
          f"(settled ${float(cash['settled_cash']):,.2f}, unsettled ${float(cash.get('unsettled_cash') or 0):,.2f})")

    auto_adopt, ignore, warns = choose_adopt(snap['positions'], rotation_universe())
    adopt = sorted(t.strip().upper() for t in args.adopt.split(',')) if args.adopt else auto_adopt
    if args.adopt:
        ignore = sorted({p['symbol'] for p in snap['positions']} - set(adopt))
        warns = []
    pos = {p['symbol']: p for p in snap['positions']}
    print(f'\nAdopt into the blend ({len(adopt)}):')
    for t in adopt:
        p = pos.get(t)
        print(f'  {t:6s} {p["quantity"]:>10.5f} sh  ${p["market_value"] or 0:>8.2f}' if p else f'  {t}: NOT HELD')
    print(f'Ignore (yours; never counted or traded): {", ".join(ignore) or "none"}')
    for w in warns:
        print(f'  !! {w}')
    if warns:
        problems.append('adopt list warnings (check them, then pass --adopt explicitly)')
    missing = [t for t in adopt if t not in pos]
    check(not missing, 'adopt list held', 'all held' if not missing else f'not held: {missing}')

    # 4. ledger + NAV cross-check
    ledger = Ledger.from_snapshot(snap, [t for t in adopt if t in pos], today)
    snap_px = {t: float(pos[t]['last_price'] or 0) for t in ledger.positions}
    led_nav = ledger.nav(snap_px)
    ignored_mv = sum(float(pos[t]['market_value'] or 0) for t in ignore)
    acct_part = float(cash['net_liquidation_value']) - ignored_mv
    check(abs(led_nav - acct_part) < 1.0, 'ledger NAV vs account',
          f'ledger ${led_nav:,.2f} vs net liquidation - ignored = ${acct_part:,.2f}')
    print(f'      ledger cash ${ledger.cash:,.2f}, pending {ledger.pending or "none"}')

    # 5. signal for the next session
    reb = SIG.next_session(today)
    sig = SIG.run(reb, SIG.load_exclude())
    check(sig.ok, f'signal for {reb.date()}', f'{len(sig.targets)} positions, data through {sig.data_through.date()}, '
          f'vetoed {sig.excluded_hits or "none"}' if sig.ok else sig.reason)
    if sig.ok and W.trading_day_of_month(reb) != 1:
        print(f'      note: {reb.date()} is trading day {W.trading_day_of_month(reb)} of its month, not a rebalance day')

    # 6. day-1 plan at the last closes
    if sig.ok:
        syms = sorted(set(sig.targets.index) | set(ledger.positions))
        closes = SIG.fetch_daily_bars(syms, sig.data_through, 10)['close'].ffill().iloc[-1].dropna().to_dict()
        budget = ledger.settled_cash(reb)
        plan = O.plan_rebalance(sig.targets, ledger.positions, closes, ledger.cash, budget)
        print(f'\nDay-1 plan for {reb.date()} at the last closes: NAV ${plan.nav:,.2f}, settled cash ${budget:,.2f}')
        print(f'  sells: {len(plan.sells)} (${sum(o.notional for o in plan.sells):,.2f}); '
              f'buys: {len(plan.buys)} (${sum(o.notional for o in plan.buys):,.2f}); '
              f'{len(plan.queue)} names wait for the top-up days')
        if len(plan.table()):
            print(plan.table().to_string(index=False))

    print()
    if problems:
        print('NOT READY:', '; '.join(problems))
    else:
        print('READY.')
    if not args.apply:
        print('(check only: nothing was written)')
        return 0 if not problems else 1
    if problems:
        print('--apply refused.')
        return 1

    # --apply
    stamp = pd.Timestamp.now(tz='UTC').strftime('%Y%m%dT%H%M%S')
    for p in [LEDGER_PATH, W.STATE_PATH, W.TRADE_LOG_PATH]:
        if p.exists():
            shutil.copy2(p, p.with_name(f'{p.stem}.pre-cutover-{stamp}{p.suffix}'))
            if p != LEDGER_PATH:
                p.unlink()                         # a fresh month: no state or trade log from dry runs
    ledger.notes.append({'when': pd.Timestamp.now(tz='UTC').isoformat(), 'cutover': f'snapshot {snap_path.name}'})
    ledger.save(LEDGER_PATH)
    print(f'ledger written: {_rel(LEDGER_PATH)}')
    print('vault encrypted:', V.encrypt() or 'no changes')
    WEBULL_SCRIPT.write_text(flip_dry_run(WEBULL_SCRIPT.read_text()))
    print('blend_webull.py: DRY_RUN = False')
    print('\nNow commit and push (before Mon 8:45 CT):\n'
          '    git add momentum_blend/live/vault momentum_blend/live/blend_webull.py momentum_blend/EXCLUDE.txt\n'
          '    git commit -m "momentum blend: cutover, go live"\n'
          '    git pull --rebase    # the bots push state/picks commits too\n'
          '    git push')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
