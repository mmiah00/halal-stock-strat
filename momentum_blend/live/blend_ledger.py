"""The blend's own book (LIVE_SETUP_PLAN.md, Step 3; decision 0.8).

The Webull account also holds personal positions. The blend ignores them completely: it only
ever counts, buys or sells what this ledger says it owns, and it only spends its own cash.

    positions   ticker -> shares the blend owns
    cash        all cash belonging to the blend (settled + not yet settled)
    pending     sale proceeds not yet settled: [{'amount', 'settles'}]; a sale settles on the next
                NYSE session (T+1), and only settled cash can buy
    cost_basis  ticker -> dollars paid for the shares still held (for P&L and the dashboard)

The broker is the source of truth for what actually happened, so the live script updates the
ledger only from confirmed fills, and `reconcile()` shrinks a ledger position if the account holds
fewer shares than the ledger thinks (e.g. sold by hand in the app). It never grows a position from
the broker side: extra shares in the account (personal holdings) are not the blend's.

Usage:
    python momentum_blend/live/blend_ledger.py show
    python momentum_blend/live/blend_ledger.py init --snapshot momentum_blend/live/snapshots/account_2026-12-31.json \\
        --adopt URI,ORCL,MCHP,INTU,ADBE,NVDA,MPWR,INTC,AMD,ANET,GE,AVGO
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
STATE_DIR = HERE / 'state'
LEDGER_PATH = STATE_DIR / 'blend_ledger.json'
EPS = 1e-9


def _session_after(day) -> pd.Timestamp:
    from blend_signal import next_session      # NYSE calendar (holidays, weekends)
    return next_session(day)


@dataclass
class Ledger:
    positions: dict = field(default_factory=dict)
    cash: float = 0.0
    pending: list = field(default_factory=list)
    cost_basis: dict = field(default_factory=dict)
    realized_pnl: float = 0.0
    created: str = ''
    updated: str = ''
    notes: list = field(default_factory=list)

    # -- cash -----------------------------------------------------------------------------
    def unsettled(self, as_of) -> float:
        as_of = pd.Timestamp(as_of).normalize()
        return sum(p['amount'] for p in self.pending if pd.Timestamp(p['settles']) > as_of)

    def settled_cash(self, as_of) -> float:
        return self.cash - self.unsettled(as_of)

    def settle(self, as_of) -> None:
        """Forget pending entries that have settled by `as_of` (their cash is already in `cash`)."""
        as_of = pd.Timestamp(as_of).normalize()
        self.pending = [p for p in self.pending if pd.Timestamp(p['settles']) > as_of]

    # -- valuation ------------------------------------------------------------------------
    def holdings_value(self, prices) -> float:
        return sum(sh * float(prices[t]) for t, sh in self.positions.items() if t in prices and pd.notna(prices[t]))

    def nav(self, prices) -> float:
        return self.cash + self.holdings_value(prices)

    # -- fills ----------------------------------------------------------------------------
    def apply_buy(self, ticker: str, shares: float, price: float, fee: float = 0.0) -> None:
        if shares <= 0:
            return
        cost = shares * price + fee
        self.positions[ticker] = self.positions.get(ticker, 0.0) + shares
        self.cost_basis[ticker] = self.cost_basis.get(ticker, 0.0) + cost
        self.cash -= cost

    def apply_sell(self, ticker: str, shares: float, price: float, trade_date, fee: float = 0.0) -> float:
        """Returns realized P&L. Never sells more than the ledger owns."""
        held = self.positions.get(ticker, 0.0)
        shares = min(shares, held)
        if shares <= 0:
            return 0.0
        proceeds = shares * price - fee
        basis = self.cost_basis.get(ticker, 0.0) * (shares / held)
        pnl = proceeds - basis
        left = held - shares
        if left <= EPS:
            self.positions.pop(ticker, None)
            self.cost_basis.pop(ticker, None)
        else:
            self.positions[ticker] = left
            self.cost_basis[ticker] = self.cost_basis.get(ticker, 0.0) - basis
        self.cash += proceeds
        self.pending.append({'amount': round(proceeds, 6), 'settles': str(_session_after(trade_date).date())})
        self.realized_pnl += pnl
        return pnl

    def record_dividend(self, ticker: str, amount: float, note: str = '') -> None:
        """Cash dividends on the blend's own positions (logged for purification too)."""
        self.cash += amount
        self.notes.append({'when': pd.Timestamp.now(tz='UTC').isoformat(), 'dividend': ticker,
                           'amount': amount, 'note': note})

    def cash_flow(self, amount: float, note: str = '', when: str | None = None, as_of=None) -> None:
        """Money YOU move out of (amount < 0) or into (amount > 0) the blend: e.g. a personal purchase paid
        from the blend's cash, or a deposit that adds capital. The dashboard counts it as a flow (money leaving
        or arriving), not as a gain or loss. A withdrawal can't exceed the blend's settled cash."""
        if amount == 0:
            raise ValueError('amount must not be zero')
        as_of = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.now(tz='America/New_York').normalize().tz_localize(None)
        if amount < 0 and -amount > self.settled_cash(as_of) + 0.005:
            raise ValueError(f'withdrawal ${-amount:.2f} is more than the blend\'s settled cash ${self.settled_cash(as_of):.2f}')
        self.cash += amount
        self.notes.append({'when': when or pd.Timestamp.now(tz='UTC').isoformat(), 'cash_flow': round(amount, 2),
                           'note': note})

    # -- broker check ---------------------------------------------------------------------
    def reconcile(self, broker_positions: dict) -> list[str]:
        """Shrink any ledger position the account no longer fully holds. Returns messages."""
        msgs = []
        for t, sh in list(self.positions.items()):
            have = float(broker_positions.get(t, 0.0))
            if have + 1e-6 < sh:
                msgs.append(f'{t}: ledger {sh:.6f} shares but account holds {have:.6f}; ledger reduced')
                self.notes.append({'when': pd.Timestamp.now(tz='UTC').isoformat(), 'reconcile': t,
                                   'from': sh, 'to': max(have, 0.0)})   # the dashboard treats this as money leaving
                if have <= EPS:
                    self.positions.pop(t); self.cost_basis.pop(t, None)
                else:
                    self.cost_basis[t] = self.cost_basis.get(t, 0.0) * have / sh
                    self.positions[t] = have
        return msgs

    # -- persistence ----------------------------------------------------------------------
    def save(self, path: Path = LEDGER_PATH) -> None:
        self.updated = pd.Timestamp.now(tz='UTC').isoformat()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
        with os.fdopen(fd, 'w') as f:
            json.dump(asdict(self), f, indent=2, sort_keys=True)
        os.replace(tmp, path)                       # atomic: never a half-written ledger

    @classmethod
    def load(cls, path: Path = LEDGER_PATH) -> 'Ledger':
        return cls(**json.loads(Path(path).read_text()))

    @classmethod
    def from_snapshot(cls, snapshot: dict, adopt: list[str], as_of) -> 'Ledger':
        """Start the book at cutover: adopt the listed positions (the 2-hour strategy's) and the
        account's cash. All cash in the account is the strategies' (personal holdings are shares
        only), so the ledger mirrors the account's settled and unsettled cash."""
        pos = {p['symbol']: p for p in snapshot['positions']}
        missing = [t for t in adopt if t not in pos]
        if missing:
            raise ValueError(f'not in the snapshot: {missing}')
        cash = snapshot['cash']
        settled, unsettled = float(cash['settled_cash']), float(cash.get('unsettled_cash', 0) or 0)
        led = cls(positions={t: float(pos[t]['quantity']) for t in adopt},
                  cash=settled + unsettled,
                  pending=([{'amount': unsettled, 'settles': str(_session_after(as_of).date())}] if unsettled > 0 else []),
                  cost_basis={t: float(pos[t]['quantity']) * float(pos[t]['cost_price']) for t in adopt},
                  created=pd.Timestamp.now(tz='UTC').isoformat())
        led.notes.append({'when': led.created, 'init': f'adopted {adopt} from snapshot taken {snapshot.get("taken_at")}',
                          'start': {'as_of': str(pd.Timestamp(as_of).date()), 'positions': dict(led.positions),
                                    'cash': led.cash}})              # the dashboard rebuilds history from here
        return led


def main() -> int:
    ap = argparse.ArgumentParser(description='Blend ledger')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('show')
    for name, sign in (('withdraw', -1), ('deposit', 1)):
        c = sub.add_parser(name, help=f'record money {"taken out of" if sign < 0 else "added to"} the blend by you')
        c.add_argument('amount', type=float)
        c.add_argument('--note', required=True, help='what it was, e.g. "bought 3 XRX personally"')
        c.add_argument('--date', help='when it happened, YYYY-MM-DD (default: now)')
    ini = sub.add_parser('init')
    ini.add_argument('--snapshot', required=True)
    ini.add_argument('--adopt', required=True, help='comma-separated tickers the blend takes over')
    ini.add_argument('--force', action='store_true', help='overwrite an existing ledger')
    args = ap.parse_args()

    if args.cmd == 'init':
        if LEDGER_PATH.exists() and not args.force:
            print(f'{LEDGER_PATH} exists; use --force to overwrite'); return 1
        snap = json.loads(Path(args.snapshot).read_text())
        as_of = pd.Timestamp(snap['taken_at']).tz_convert('America/New_York').normalize().tz_localize(None)
        led = Ledger.from_snapshot(snap, [t.strip().upper() for t in args.adopt.split(',') if t.strip()], as_of)
        led.save()
        print(f'ledger created at {LEDGER_PATH}')
    if args.cmd in ('withdraw', 'deposit'):
        led = Ledger.load()
        amount = abs(args.amount) * (-1 if args.cmd == 'withdraw' else 1)
        when = pd.Timestamp(args.date, tz='America/New_York').replace(hour=16).tz_convert('UTC').isoformat() if args.date else None
        led.cash_flow(amount, note=args.note, when=when)
        led.save()
        print(f'{args.cmd}: ${abs(amount):.2f} recorded ({args.note}); now run blend_vault.py encrypt, then commit and push')
    led = Ledger.load()
    today = pd.Timestamp.now(tz='America/New_York').normalize().tz_localize(None)
    print(json.dumps({'positions': led.positions, 'cash': round(led.cash, 2),
                      'settled_cash_today': round(led.settled_cash(today), 2),
                      'pending': led.pending, 'realized_pnl': round(led.realized_pnl, 2)}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
