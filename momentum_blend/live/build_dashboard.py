"""Builds momentum_blend/live/dashboard.html: the blend's own ledger as a local, self-contained page
(LIVE_SETUP_PLAN.md, Step 9). The page holds account values, so it's gitignored. Open it in a browser.

    git pull --rebase
    python momentum_blend/live/build_dashboard.py              # decrypts the vault, prices "now" from Webull (read-only)
    python momentum_blend/live/build_dashboard.py --offline    # daily closes only, no Webull call
    python momentum_blend/live/build_dashboard.py --state-dir DIR --offline   # a --simulate folder

What it shows, all from real records (nothing simulated):
  - value history, rebuilt day by day from the ledger's starting book (written at cutover) plus every
    booked fill, valued at Alpaca's daily closes; manual sales (ledger reconciles) count as money
    leaving the blend, not as losses (time-weighted return). The rebuilt end state is checked
    against the ledger, share for share and to the cent.
  - "Same picks, ideal execution": the month's targets held from the previous close with 5 bps costs,
    fully invested, the backtest's assumptions over the same dates. The gap to the live line is the
    cost of real execution (settlement waits, cash buffer, limit prices).
  - SPY and SPUS (total return) from the same start value.
  - positions vs targets, allocation by sleeve, monthly returns, every order and fill.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import blend_signal as SIG     # noqa: E402  (also puts strategy_comparison on the path)
import blend_vault as V        # noqa: E402
import blend_webull as W       # noqa: E402
import data_loader as dl       # noqa: E402
from blend_ledger import Ledger   # noqa: E402

TEMPLATE = HERE / 'dashboard_template.html'
OUTPUT = HERE / 'dashboard.html'
FONTS_DIR = HERE.parents[1] / 'site' / 'fonts'   # SIL OFL fonts (licences alongside); inlined so the page stays offline
FONTS = [('Abril Fatface', 400, 'abril-fatface-400.woff2'), ('Lato', 400, 'lato-400.woff2'), ('Lato', 700, 'lato-700.woff2')]
TZ_NY = 'America/New_York'
MODEL_COST_BPS = 5
BENCHMARKS = ['SPY', 'SPUS']
EPS = 1e-6


# ---------------------------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------------------------
def _ny_date(ts: str) -> pd.Timestamp:
    return pd.Timestamp(ts).tz_convert(TZ_NY).tz_localize(None).normalize()


def load_events(ledger: Ledger, log: pd.DataFrame):
    """(start, fills, reconciles, dividends, cash flows). start = {'as_of', 'positions', 'cash'}."""
    f = log[log['mode'] == 'fill'].copy()
    fills = pd.DataFrame({'date': pd.to_datetime(f['date']), 'ticker': f['ticker'], 'side': f['side'],
                          'qty': f['filled_qty'].astype(float), 'price': f['filled_price'].astype(float),
                          'fee': pd.to_numeric(f.get('fee', 0), errors='coerce').fillna(0.0) if 'fee' in f else 0.0})
    recs = [{'date': _ny_date(n['when']), 'ticker': n['reconcile'], 'removed': float(n['from']) - float(n['to'])}
            for n in ledger.notes if isinstance(n, dict) and 'reconcile' in n]
    divs = [{'date': _ny_date(n['when']), 'ticker': n['dividend'], 'amount': float(n['amount'])}
            for n in ledger.notes if isinstance(n, dict) and 'dividend' in n]
    flows = [{'date': _ny_date(n['when']), 'amount': float(n['cash_flow'])}       # your withdrawals (<0) / deposits
             for n in ledger.notes if isinstance(n, dict) and 'cash_flow' in n]
    start = next((n['start'] for n in ledger.notes if isinstance(n, dict) and 'start' in n), None)
    if start is None:                     # older ledger: back the starting book out of the current one
        pos, cash = dict(ledger.positions), ledger.cash
        for r in fills.itertuples():
            if r.side == 'BUY':
                pos[r.ticker] = pos.get(r.ticker, 0.0) - r.qty; cash += r.qty * r.price + r.fee
            else:
                pos[r.ticker] = pos.get(r.ticker, 0.0) + r.qty; cash -= r.qty * r.price - r.fee
        for r in recs:
            pos[r['ticker']] = pos.get(r['ticker'], 0.0) + r['removed']
        cash -= sum(d['amount'] for d in divs) + sum(x['amount'] for x in flows)
        first = fills['date'].min() if len(fills) else _ny_date(ledger.created or pd.Timestamp.now(tz='UTC').isoformat())
        start = {'as_of': str(SIG.previous_session(first).date()), 'cash': cash,
                 'positions': {t: q for t, q in pos.items() if q > EPS}, 'backed_out': True}
    return start, fills, recs, divs, flows


def closes(tickers: list[str], start: pd.Timestamp, last: pd.Timestamp, adjustment: str) -> pd.DataFrame:
    if not tickers:
        return pd.DataFrame()
    bars = dl._fetch_alpaca_daily(sorted(set(tickers)), (start - pd.Timedelta(days=10)).strftime('%Y-%m-%d'),
                                  (last + pd.Timedelta(days=1)).tz_localize(TZ_NY), adjustment=adjustment)
    return pd.DataFrame({t: df['close'] for t, df in bars.items()}).sort_index()


# ---------------------------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------------------------
def _on_session(date: pd.Timestamp, sessions: pd.DatetimeIndex, as_of: pd.Timestamp) -> pd.Timestamp | None:
    """The session close an event counts at: the last session on or before it (a holiday or weekend event
    lands on the previous close), but never the starting day itself (that's the starting book)."""
    after = sessions[sessions > as_of]
    if not len(after):
        return None
    on = sessions[sessions <= date]
    return max(on[-1], after[0]) if len(on) else after[0]


def rebuild(start: dict, fills: pd.DataFrame, recs: list, divs: list, px: pd.DataFrame, sessions: pd.DatetimeIndex,
            flows: list = ()):
    """Daily book at each session's close. Returns (frame[nav, cash, holdings_value, flow], end_positions, end_cash).
    flow = money that moved in (>0) or out (<0) of the blend that day by you, not by the market."""
    pos, cash = {t: float(q) for t, q in start['positions'].items()}, float(start['cash'])
    px = px.reindex(sessions.union(px.index)).ffill().reindex(sessions)
    as_of = pd.Timestamp(start['as_of'])
    at = lambda evs: [{**e, 'date': _on_session(pd.Timestamp(e['date']), sessions, as_of)} for e in evs]   # noqa: E731
    recs, divs, flows = at(recs), at(divs), at(flows)
    rows = []
    for d in sessions:
        flow = 0.0
        if d > as_of:
            for x in [x for x in flows if x['date'] == d]:
                cash += x['amount']; flow += x['amount']
            for r in [r for r in recs if r['date'] == d]:
                removed = min(r['removed'], pos.get(r['ticker'], 0.0))
                pos[r['ticker']] = pos.get(r['ticker'], 0.0) - removed
                flow -= removed * float(px.at[d, r['ticker']]) if r['ticker'] in px else 0.0
            for r in fills[fills['date'] == d].itertuples():
                if r.side == 'BUY':
                    pos[r.ticker] = pos.get(r.ticker, 0.0) + r.qty; cash -= r.qty * r.price + r.fee
                else:
                    pos[r.ticker] = pos.get(r.ticker, 0.0) - r.qty; cash += r.qty * r.price - r.fee
            cash += sum(x['amount'] for x in divs if x['date'] == d)
            pos = {t: q for t, q in pos.items() if q > EPS}
        hv = sum(q * float(px.at[d, t]) for t, q in pos.items() if t in px and pd.notna(px.at[d, t]))
        rows.append({'date': d, 'nav': cash + hv, 'cash': cash, 'holdings': hv, 'flow': flow})
    return pd.DataFrame(rows).set_index('date'), pos, cash


def twr_index(nav: pd.Series, flow: pd.Series) -> pd.Series:
    """Growth of $1 with external flows removed (flow < 0 = money left the blend that day)."""
    r = (nav - flow) / nav.shift(1) - 1
    return (1 + r.fillna(0.0)).cumprod()


def model_path(months: dict, tr: pd.DataFrame, sessions: pd.DatetimeIndex, nav0: float, as_of: pd.Timestamp) -> pd.Series:
    """Hold each month's targets from the close before its first session, fully invested, 5 bps per side."""
    tr = tr.reindex(sessions.union(tr.index)).ffill().reindex(sessions)
    reb = {}
    for m, w in months.items():
        first = W.month_sessions(pd.Timestamp(f'{m}-01'))[0]
        reb[max(SIG.previous_session(first), as_of)] = w
    shares, cash, out = {}, nav0, []
    for d in sessions:
        val = cash + sum(q * tr.at[d, t] for t, q in shares.items() if pd.notna(tr.at[d, t]))
        if d in reb:
            w = reb[d]
            target = {t: val * x for t, x in w.items() if t in tr and pd.notna(tr.at[d, t])}
            cur = {t: q * tr.at[d, t] for t, q in shares.items()}
            turnover = sum(abs(target.get(t, 0) - cur.get(t, 0)) for t in set(target) | set(cur))
            val -= turnover * MODEL_COST_BPS / 10_000
            tot = sum(target.values())
            shares = {t: val * v / tot / tr.at[d, t] for t, v in target.items()} if tot else {}
            cash = 0.0 if tot else val
        out.append(val)
    return pd.Series(out, index=sessions)


def month_targets(picks_dir: Path, state: dict, from_month: str) -> dict:
    out = {}
    for f in sorted(picks_dir.glob('blend_picks_*.csv')):
        m = re.search(r'(\d{4}-\d{2})', f.name).group(1)
        if m >= from_month:
            p = pd.read_csv(f)
            out[m] = dict(zip(p['ticker'], p['weight']))
    if state.get('month') and state.get('targets') and state['month'] not in out:
        out[state['month']] = state['targets']
    return out


def sleeves(picks_dir: Path, month: str | None) -> dict:
    f = picks_dir / f'blend_picks_{month}.csv'
    return dict(zip(*pd.read_csv(f)[['ticker', 'sleeve']].values.T)) if month and f.exists() else {}


# ---------------------------------------------------------------------------------------------
def build(state_dir: Path, picks_dir: Path, offline: bool) -> dict:
    ledger = Ledger.load(state_dir / 'blend_ledger.json')
    sp = state_dir / 'blend_state.json'
    state = json.loads(sp.read_text()) if sp.exists() else {}
    lp = state_dir / 'blend_trade_log.csv'
    log = pd.read_csv(lp) if lp.exists() else pd.DataFrame(columns=W.TRADE_LOG_COLUMNS)
    if 'date' not in log:
        log['date'] = pd.to_datetime(log['timestamp'], utc=True).dt.tz_convert(TZ_NY).dt.date.astype(str)

    start, fills, recs, divs, flows = load_events(ledger, log)
    as_of = pd.Timestamp(start['as_of'])
    last = dl.last_completed_session()
    if len(fills):
        last = max(last, fills['date'].max())      # a --simulate folder can be ahead of the calendar
    sessions = SIG.nyse_sessions(as_of, last)
    months = month_targets(picks_dir, state, f'{as_of:%Y-%m}')
    held_ever = set(start['positions']) | set(fills['ticker']) | {r['ticker'] for r in recs} | set(ledger.positions)
    model_tickers = {t for w in months.values() for t in w}
    px = closes(sorted(held_ever), as_of, last, 'split')
    tr = closes(sorted(model_tickers | set(BENCHMARKS)), as_of, last, 'all')

    hist, end_pos, end_cash = rebuild(start, fills, recs, divs, px, sessions, flows)
    nav0 = float(hist['nav'].iloc[0])
    blend = twr_index(hist['nav'], hist['flow']) * nav0
    model = model_path(months, tr, sessions, nav0, as_of) if months else pd.Series(np.nan, index=sessions)
    trr = tr.reindex(sessions.union(tr.index)).ffill().reindex(sessions)
    bench = {b: nav0 * trr[b] / trr[b].iloc[0] for b in BENCHMARKS if b in trr}

    # integrity: the rebuilt book must end where the ledger is
    issues = []
    for t in set(end_pos) | set(ledger.positions):
        if abs(end_pos.get(t, 0.0) - ledger.positions.get(t, 0.0)) > 1e-5:
            issues.append(f'{t}: rebuilt {end_pos.get(t, 0.0):.5f} shares, ledger {ledger.positions.get(t, 0.0):.5f}')
    if abs(end_cash - ledger.cash) > 0.01:
        issues.append(f'cash: rebuilt ${end_cash:,.2f}, ledger ${ledger.cash:,.2f}')

    # now
    last_px = px.ffill().iloc[-1].to_dict() if len(px) else {}
    price_src = f'closes of {last.date()}'
    if not offline:
        try:
            raw = {p['symbol']: p for p in W.Broker().raw_positions()}
            for t in ledger.positions:
                if t in raw and raw[t].get('last_price') not in (None, ''):
                    last_px[t] = float(raw[t]['last_price'])
            price_src = 'Webull last prices at build time'
        except Exception as exc:
            issues.append(f'Webull read failed ({type(exc).__name__}); priced at closes')
    targets = state.get('targets', {})
    sl = sleeves(picks_dir, state.get('month'))
    value = {t: q * last_px.get(t, np.nan) for t, q in ledger.positions.items()}
    nav_now = ledger.cash + sum(v for v in value.values() if pd.notna(v))
    today = pd.Timestamp.now(tz=TZ_NY).tz_localize(None).normalize()

    positions = []
    for t in sorted(set(ledger.positions) | set(targets), key=lambda k: -targets.get(k, 0)):
        q = ledger.positions.get(t, 0.0)
        v = value.get(t, 0.0) if q else 0.0
        cb = ledger.cost_basis.get(t, 0.0)
        positions.append({'ticker': t, 'sleeve': {'A': 'A', 'B': 'B', 'both': 'Both'}.get(sl.get(t), '—' if t not in targets else '?'),
                          'shares': q, 'price': last_px.get(t), 'value': v, 'weight': v / nav_now if nav_now else 0,
                          'target': targets.get(t, 0.0), 'cost': cb, 'pnl': (v - cb) if q else None,
                          'pnl_pct': (v / cb - 1) if q and cb else None})
    alloc = {'Not a target': 0.0, 'Sleeve A': 0.0, 'Both sleeves': 0.0, 'Sleeve B': 0.0, 'Cash': max(ledger.cash, 0.0)}
    for p in positions:
        key = {'A': 'Sleeve A', 'B': 'Sleeve B', 'Both': 'Both sleeves'}.get(p['sleeve'], 'Not a target')
        alloc[key] += p['value'] or 0.0

    # orders + fills
    fill_rows = log[log['mode'] == 'fill']
    agg = fill_rows.groupby('client_order_id').apply(
        lambda g: pd.Series({'filled': g['filled_qty'].sum(),
                             'avg': (g['filled_qty'] * g['filled_price']).sum() / g['filled_qty'].sum() if g['filled_qty'].sum() else None,
                             'fee': pd.to_numeric(g.get('fee', 0), errors='coerce').fillna(0).sum() if 'fee' in g else 0.0}),
        include_groups=False) if len(fill_rows) else pd.DataFrame(columns=['filled', 'avg', 'fee'])
    trades = []
    still_open = {oo['client_order_id'] for oo in state.get('open_orders', [])}
    for o in log[log['mode'].isin(['rebalance', 'topup'])].itertuples():
        a = agg.loc[o.client_order_id] if isinstance(o.client_order_id, str) and o.client_order_id in agg.index else None
        filled = float(a['filled']) if a is not None else 0.0
        st = str(o.status)
        outcome = ('failed' if st.startswith('FAILED') else 'dry run' if st == 'DRY_RUN' else
                   'filled' if filled >= float(o.shares) - 1e-6 else
                   'open' if o.client_order_id in still_open else 'partly filled' if filled > 0 else 'not filled')
        trades.append({'date': str(o.date), 'mode': o.mode, 'side': o.side, 'ticker': o.ticker, 'shares': float(o.shares),
                       'limit': float(o.limit_price) if pd.notna(o.limit_price) else None, 'status': outcome,
                       'filled': float(a['filled']) if a is not None else 0.0,
                       'avg': float(a['avg']) if a is not None and pd.notna(a['avg']) else None,
                       'fee': float(a['fee']) if a is not None else 0.0, 'reason': o.reason})
    trades.reverse()

    # monthly returns (month-end over previous month-end; the first month from the start value)
    frame = pd.DataFrame({'Blend': blend, 'Same picks, ideal execution': model, **bench})
    per = frame.index.to_period('M')
    me = frame.groupby(per).last()
    base = pd.concat([frame.iloc[[0]].set_axis(pd.PeriodIndex([me.index[0] - 1])), me])
    monthly = (base / base.shift(1) - 1).iloc[1:]
    if (per == me.index[0]).sum() == 1:            # the start day alone (e.g. the cutover close) isn't a month
        monthly = monthly.iloc[1:]
    monthly = monthly.reset_index(names='month')
    monthly['month'] = monthly['month'].astype(str)

    def ret(s: pd.Series) -> float | None:
        s = s.dropna()
        return float(s.iloc[-1] / s.iloc[0] - 1) if len(s) > 1 else None

    dd = float((blend / blend.cummax() - 1).min()) if len(blend) else 0.0
    unrealized = sum((p['value'] - p['cost']) for p in positions if p['shares'])
    unsettled = ledger.unsettled(today)
    notes = [
        f'History starts {as_of.date()} with the {"book backed out of the current ledger" if start.get("backed_out") else "starting book written at cutover"}: '
        f'{len(start["positions"])} positions and ${start["cash"]:,.2f} cash. Each day applies that day\'s booked fills and is valued at Alpaca\'s split-adjusted closes.',
        'The blend line is a time-weighted return: shares removed by a ledger reconcile (sold by hand) count as money leaving, not as a loss.',
        f'"Same picks, ideal execution" holds each month\'s targets from the close before its first session, fully invested, {MODEL_COST_BPS} bps per side, total-return prices.',
        'Dividends and interest are not booked to the blend: they stay in the account as outside cash (set aside for purification). '
        'The live line therefore excludes them, while the model and benchmarks are total return.',
        f'"Value now" uses {price_src}; the chart ends at the close of {last.date()}.',
        'Rebuilt end state matches the ledger share for share and to the cent.' if not issues else 'CHECK: ' + '; '.join(issues),
    ]

    def series(s):
        return [None if pd.isna(x) else round(float(x), 2) for x in s]

    return {
        'built': pd.Timestamp.now(tz=TZ_NY).strftime('%Y-%m-%d %H:%M ET'), 'data_through': str(last.date()),
        'summary': {'value_now': nav_now, 'start_value': nav0, 'start_date': str(as_of.date()),
                    'since_start': ret(blend), 'model': ret(model), 'spy': ret(bench.get('SPY', pd.Series(dtype=float))),
                    'spus': ret(bench.get('SPUS', pd.Series(dtype=float))), 'max_dd': dd,
                    'realized': ledger.realized_pnl, 'unrealized': unrealized, 'cash': ledger.cash,
                    'settled': ledger.settled_cash(today), 'unsettled': unsettled,
                    'invested': 1 - ledger.cash / nav_now if nav_now else 0, 'n_positions': len(ledger.positions),
                    'month': state.get('month'), 'queued': len(state.get('queue', {})),
                    'last_trade': trades[0]['date'] if trades else None},
        'chart': {'dates': [str(d.date()) for d in sessions],
                  'series': [{'name': 'Blend (live)', 'var': '--series-1', 'values': series(blend)},
                             {'name': 'Same picks, ideal execution', 'var': '--series-2', 'values': series(model)},
                             {'name': 'SPY', 'var': '--series-3', 'values': series(bench.get('SPY', []))},
                             {'name': 'SPUS', 'var': '--series-4', 'values': series(bench.get('SPUS', []))}]},
        'alloc': [{'name': k, 'value': round(v, 2)} for k, v in alloc.items()],
        'positions': positions, 'trades': trades,
        'monthly': [{'month': r['month'], **{c: (None if pd.isna(r[c]) else float(r[c])) for c in frame.columns}}
                    for _, r in monthly.iterrows()],
        'monthly_cols': list(frame.columns), 'notes': notes, 'issues': issues,
    }


PUBLIC_NOTES = [
    'Real money, real fills. Amounts are hidden on purpose: values are shown as growth of 100 from the start, '
    'and weights as shares of the portfolio. No account amounts (value, cash, P&L) or share counts are published; '
    'the prices in the orders table are per-share market prices.',
    'History is rebuilt each day from the strategy\'s own ledger and every filled order, valued at the daily close; '
    'the blend line is a time-weighted return.',
    '"Same picks, ideal execution" holds each month\'s targets from the close before its first trading day, fully '
    'invested, 5 bps per trade, on total-return prices: the backtest\'s assumptions over the same dates. The gap to '
    'the live line is the real cost of execution (waiting for cash to settle, a small cash buffer, limit prices).',
    'Dividends are not reinvested by the strategy (they are set aside for purification), so the live line excludes '
    'them; the model, SPY and SPUS are total return.',
    'The stock list is halal-screened; each month\'s picks are checked before the rebalance. Not investment advice.',
]


def public_view(d: dict) -> dict:
    """What the public website may show. Built field by field from an allowlist (never by deleting fields), so
    nothing private can slip through when the full data grows: no dollar amounts, share counts, cash or P&L in $."""
    s = d['summary']
    first = next((v for v in d['chart']['series'][0]['values'] if v is not None), None)
    nav0 = first or s['start_value'] or 1.0             # the blend's plotted start = exactly 100
    total = sum(a['value'] for a in d['alloc']) or 1.0
    return {
        'public': True, 'built': d['built'], 'data_through': d['data_through'],
        'summary': {k: s[k] for k in ('start_date', 'since_start', 'model', 'spy', 'spus', 'max_dd', 'invested',
                                      'n_positions', 'month', 'queued', 'last_trade')},
        'chart': {'dates': d['chart']['dates'],
                  'series': [{'name': x['name'], 'var': x['var'],
                              'values': [None if v is None else round(v / nav0 * 100, 3) for v in x['values']]}
                             for x in d['chart']['series']]},
        'alloc': [{'name': a['name'], 'value': round(a['value'] / total, 5)} for a in d['alloc']],
        'positions': [{'ticker': p['ticker'], 'sleeve': p['sleeve'], 'held': p['shares'] > 0,
                       'weight': round(p['weight'], 5), 'target': round(p['target'], 5),
                       'pnl_pct': None if p['pnl_pct'] is None else round(p['pnl_pct'], 5)} for p in d['positions']],
        'trades': [{k: t[k] for k in ('date', 'mode', 'side', 'ticker', 'limit', 'avg', 'status', 'reason')}
                   for t in d['trades']],
        'monthly': d['monthly'], 'monthly_cols': d['monthly_cols'], 'notes': PUBLIC_NOTES,
        'issues': ['the daily data check found a mismatch; the owner has been alerted'] if d['issues'] else [],
    }


def font_faces() -> str:
    """@font-face rules with the fonts inlined as base64, so the page makes no network requests (works offline,
    and the public site sends visitors nowhere else). A missing file just falls back to the system font."""
    import base64
    rules = []
    for family, weight, name in FONTS:
        f = FONTS_DIR / name
        if f.exists():
            b64 = base64.b64encode(f.read_bytes()).decode()
            rules.append(f"@font-face{{font-family:'{family}';font-style:normal;font-weight:{weight};font-display:swap;"
                         f"src:url(data:font/woff2;base64,{b64}) format('woff2');}}")
    return '\n'.join(rules)


def render(data: dict, out: Path) -> None:
    html = TEMPLATE.read_text().replace('/*__FONTS__*/', font_faces())
    payload = json.dumps(data, default=lambda x: None if x is None or (isinstance(x, float) and np.isnan(x)) else float(x))
    payload = payload.replace('</', '<\\/')                  # never close the <script> early
    out.write_text(html.replace('/*__DATA__*/null', payload))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--offline', action='store_true', help='no Webull call; price at the last closes')
    ap.add_argument('--no-decrypt', action='store_true', help='use state/ as is instead of the vault copy')
    ap.add_argument('--state-dir', help='read ledger/state/trade log from here (e.g. a --simulate folder)')
    ap.add_argument('--out', default=str(OUTPUT))
    ap.add_argument('--public', action='store_true',
                    help='the GitHub Pages version: percentages only (no $ or shares); implies --offline')
    args = ap.parse_args(argv)
    W.silence_webull_sdk()
    state_dir = Path(args.state_dir) if args.state_dir else W.STATE_DIR
    if not args.state_dir and not args.no_decrypt:
        print('decrypted from vault:', V.decrypt() or 'nothing')
    picks_dir = state_dir / 'picks' if (state_dir / 'picks').exists() else SIG.PICKS_DIR
    data = build(state_dir, picks_dir, args.offline or args.public)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.public:                       # logs are public too: no details, only whether the check passed
        render(public_view(data), out)
        print(f'public dashboard written: {out}' + (' (data check FAILED: run it locally for details)' if data['issues'] else ''))
        return 0
    render(data, out)
    print(f'dashboard written: {out}')
    for i in data['issues']:
        print('  CHECK:', i)
    return 0 if not data['issues'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
