"""Tests for blend_webull.py (LIVE_SETUP_PLAN.md, Step 4), with a fake broker. No network.

    pytest momentum_blend/live/tests -q
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import pandas as pd
import pytest

LIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIVE))
import blend_signal as SIG    # noqa: E402
import blend_webull as W      # noqa: E402
from blend_ledger import Ledger   # noqa: E402

pytestmark = pytest.mark.filterwarnings('ignore::DeprecationWarning')

TARGETS = pd.Series({'AAA': 0.069, 'BBB': 0.05, **{f'S{i:02d}': (1 - 0.119) / 30 for i in range(30)}})
PRICES = {t: 20.0 + i for i, t in enumerate(sorted(TARGETS.index))} | {'OLD': 100.0, 'TEM': 66.0}


def at(day: str, hm=(8, 45)) -> pd.Timestamp:
    return pd.Timestamp(f'{day} {hm[0]:02d}:{hm[1]:02d}', tz=W.TZ_CT)


class FakeBroker:
    """Fills every order in full at the reference price; tracks settled cash like Webull (sale
    proceeds settle next session) and holds personal shares the blend must never touch."""
    instances = []

    def __init__(self, settled=200.0, positions=None):
        self.settled = settled
        self.pos = dict(positions or {'OLD': 0.5, 'TEM': 2.0})
        self.orders = {}
        self.placed = []
        FakeBroker.instances.append(self)

    def balance(self):
        return {'settled_cash': self.settled}

    def settled_cash(self):
        return self.settled

    def positions(self):
        return dict(self.pos)

    def place(self, order, limit):
        coid = f'id{len(self.placed)}'
        self.placed.append((order.side, order.ticker, order.shares, limit))
        px = order.ref_price
        if order.side == 'BUY':
            self.settled -= order.shares * px
            self.pos[order.ticker] = self.pos.get(order.ticker, 0) + order.shares
        else:
            self.pos[order.ticker] -= order.shares
        self.orders[coid] = {'status': 'FILLED', 'filled_qty': order.shares, 'filled_price': px, 'fees': 0.0}
        return coid, 'SUBMITTED'

    def order_fill(self, coid):
        return self.orders[coid]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Live mode against the fake broker, with state in a temp dir."""
    monkeypatch.setattr(W, 'STATE_DIR', tmp_path)
    monkeypatch.setattr(W, 'STATE_PATH', tmp_path / 'state.json')
    monkeypatch.setattr(W, 'TRADE_LOG_PATH', tmp_path / 'trades.csv')
    monkeypatch.setattr(W, 'LOG_PATH', tmp_path / 'blend.log')
    monkeypatch.setattr(W, 'KILL_SWITCH', tmp_path / 'KILL_SWITCH_BLEND')
    monkeypatch.setattr(W, 'LEDGER_PATH', tmp_path / 'ledger.json')
    monkeypatch.setattr(W, 'DRY_RUN', False)
    monkeypatch.setattr(W, 'FILL_WAIT_SECONDS', 0)
    monkeypatch.setattr(W, 'ORDER_PACING_SECONDS', 0)
    monkeypatch.setattr(W, 'PRICE_SOURCE', 'live')
    monkeypatch.setenv('CONFIRM_LIVE', 'YES')
    monkeypatch.setattr(W, 'notify', lambda *a, **k: None)
    monkeypatch.setattr(W, 'token_days_left', lambda: 10.0)
    monkeypatch.setattr(W.SIG, 'load_exclude', lambda: set())

    calls = {'signal': 0}

    def fake_run(reb, exclude=None):
        calls['signal'] += 1
        return SIG.BlendSignal(pd.Timestamp(reb), pd.Timestamp(reb) - pd.Timedelta(days=1), True, '', TARGETS,
                               pd.DataFrame({'ticker': TARGETS.index, 'rank': range(1, len(TARGETS) + 1),
                                             'score': 1.0, 'ret_12m': 0.5, 'vol_60d': 0.3}),
                               pd.DataFrame({'ticker': TARGETS.index[:10], 'rank': range(1, 11), 'ret_3m': 0.2}), 400)
    monkeypatch.setattr(W.SIG, 'run', fake_run)
    monkeypatch.setattr(W.SIG, 'fetch_daily_bars',
                        lambda syms, through, days=0: {'close': pd.DataFrame([{s: PRICES.get(s, 10.0) for s in syms}])})
    monkeypatch.setattr(W, 'live_prices', lambda syms, last_close, today: {s: PRICES[s] for s in syms if s in PRICES})
    monkeypatch.setattr(W.SIG, 'PICKS_DIR', tmp_path)

    broker = {'obj': None}

    def make_broker():
        if broker['obj'] is None:
            broker['obj'] = FakeBroker(settled=100.0)
        return broker['obj']
    monkeypatch.setattr(W, 'Broker', make_broker)

    led = Ledger(positions={'OLD': 0.5}, cash=150.0, cost_basis={'OLD': 45.0})   # $50 of an old position + $150 cash
    led.save(tmp_path / 'ledger.json')
    return {'tmp': tmp_path, 'broker': broker, 'calls': calls}


def live_run(when, *extra):
    return W.main(['--confirm-live', *extra], now=when)


# ---------------------------------------------------------------------------------------------
def test_calendar():
    assert W.trading_day_of_month(pd.Timestamp('2027-01-04')) == 1     # Jan 1 holiday, then a weekend
    assert W.trading_day_of_month(pd.Timestamp('2027-01-05')) == 2
    assert W.trading_day_of_month(pd.Timestamp('2027-01-06')) == 3
    assert W.trading_day_of_month(pd.Timestamp('2027-01-01')) == 0
    assert W.trading_day_of_month(pd.Timestamp('2027-01-02')) == 0
    assert W.month_sessions(pd.Timestamp('2026-12-15'))[-1] == pd.Timestamp('2026-12-31')


def test_time_guard():
    assert W.within(at('2027-01-04', (8, 45)), W.TRADE_TIME_CT, 25)
    assert W.within(at('2027-01-04', (9, 5)), W.TRADE_TIME_CT, 25)
    assert not W.within(at('2027-01-04', (9, 30)), W.TRADE_TIME_CT, 25)
    assert not W.within(at('2027-01-04', (14, 30)), W.TRADE_TIME_CT, 25)


def test_dry_run_flag_blocks_live(env, monkeypatch):
    monkeypatch.setattr(W, 'DRY_RUN', True)
    assert live_run(at('2027-01-04')) == 0
    assert env['broker']['obj'].placed == []                         # DRY_RUN=True: nothing placed
    assert not (env['tmp'] / 'state.json').exists()


def test_env_flag_required(env, monkeypatch):
    monkeypatch.delenv('CONFIRM_LIVE')
    live_run(at('2027-01-04'))
    assert env['broker']['obj'].placed == []


def test_force_date_refused_when_live(env):
    assert live_run(at('2027-01-04'), '--force-date', '2027-01-04') == 2


def test_month_cycle_rebalance_topup_idempotent(env):
    # Day 1: sells OLD, buys biggest targets with the $100 the account has settled.
    assert live_run(at('2027-01-04')) == 0
    b = env['broker']['obj']
    sides = [p[0] for p in b.placed]
    assert ('SELL', 'OLD') in [(p[0], p[1]) for p in b.placed]
    assert sides.index('SELL') < sides.index('BUY')
    assert 'TEM' not in [p[1] for p in b.placed]                    # personal position never touched
    led = Ledger.load(env['tmp'] / 'ledger.json')
    assert 'OLD' not in led.positions
    assert led.settled_cash('2027-01-04') >= -1e-6                   # never below zero
    st = W.load_state()
    assert st['rebalance_done'] and st['month'] == '2027-01' and st['queue']
    n_day1 = len(b.placed)

    # Same day again: idempotent.
    assert live_run(at('2027-01-04', (8, 50))) == 0
    assert len(b.placed) == n_day1 and env['calls']['signal'] == 1

    # Day 2: OLD's proceeds have settled in the ledger; the fake account gets them too.
    b.settled += 50.0
    assert live_run(at('2027-01-05')) == 0
    day2 = b.placed[n_day1:]
    assert day2 and all(p[0] == 'BUY' for p in day2)
    assert {p[1] for p in day2} <= set(st['queue'])
    st2 = W.load_state()
    assert '2027-01-05' in st2['topup_dates']
    n_day2 = len(b.placed)

    # Day 2 again: idempotent. Day 4: nothing (not a top-up day).
    live_run(at('2027-01-05', (9, 0)))
    live_run(at('2027-01-07'))
    assert len(b.placed) == n_day2 and env['calls']['signal'] == 1

    # Trade log has orders and fills.
    log = pd.read_csv(env['tmp'] / 'trades.csv')
    assert set(log['mode']) >= {'rebalance', 'topup', 'fill'}


def test_outside_window_is_keepalive_only(env):
    assert live_run(at('2027-01-04', (14, 30))) == 0
    assert env['broker']['obj'].placed == []


def test_kill_switch(env):
    (env['tmp'] / 'KILL_SWITCH_BLEND').write_text('stop')
    assert live_run(at('2027-01-04')) == 0
    assert env['broker']['obj'].placed == []


def test_missed_day1_rebalances_late_and_skips_used_topups(env):
    assert live_run(at('2027-01-05')) == 0                           # day 2, no day-1 run happened
    b = env['broker']['obj']
    assert b.placed and env['calls']['signal'] == 1
    st = W.load_state()
    assert st['rebalance_done'] and st['rebalance_date'] == '2027-01-04'
    assert st['topup_dates'] == ['2027-01-05']                        # today is used up; day 3 can still top up
    n = len(b.placed)
    live_run(at('2027-01-05', (8, 55)))
    assert len(b.placed) == n


def test_no_ledger_refuses(env):
    (env['tmp'] / 'ledger.json').unlink()
    assert live_run(at('2027-01-04')) == 1
    assert env['broker']['obj'].placed == []


def test_reconcile_shrinks_ledger_when_sold_by_hand(env):
    env['broker']['obj'] = FakeBroker(settled=100.0, positions={'OLD': 0.2, 'TEM': 2.0})
    live_run(at('2027-01-04', (14, 0)))                               # keep-alive run: reconcile + save
    assert Ledger.load(env['tmp'] / 'ledger.json').positions.get('OLD') == pytest.approx(0.2)


def test_public_log_masking():
    f = W._MaskMoneyFormatter('%(message)s')
    rec = logging.LogRecord('blend', logging.INFO, '', 0, 'NAV $1,234.56 buy shares=0.12345 of X', (), None)
    out = f.format(rec)
    assert '$1,234' not in out and '0.12345' not in out and 'X' in out
    assert rec.getMessage() == 'NAV $1,234.56 buy shares=0.12345 of X'    # the record itself is untouched
    for msg in ['fill: BUY MRNA 0.04430 shares @ 243.80', 'TEM: ledger 0.031000 shares but account holds 2.031000']:
        out = f.format(logging.LogRecord('blend', logging.INFO, '', 0, msg, (), None))
        assert '0.04430' not in out and '2.031000' not in out and '0.031000' not in out
    assert '243.80' in f.format(logging.LogRecord('blend', logging.INFO, '', 0, 'BUY X 0.04430 shares @ 243.80', (), None))


def test_webull_sdk_loggers_silenced():
    lg = logging.getLogger('webull.core.client')
    lg.addHandler(logging.StreamHandler(sys.stdout))
    W.silence_webull_sdk()
    assert lg.disabled and not lg.propagate
    assert all(isinstance(h, logging.NullHandler) for h in lg.handlers)


def test_limit_prices():
    assert W.buy_limit_price(10.0) == 10.10
    assert W.buy_limit_price(33.337) <= 33.337 * 1.01                # rounded down: never above the sizing price
    assert W.sell_limit_price(10.0) == 9.90


def test_open_order_filled_later_is_booked_once(env):
    b = FakeBroker(settled=100.0)
    env['broker']['obj'] = b
    real_place = b.place

    def slow_place(order, limit):                  # nothing fills during the run
        coid, st = real_place(order, limit)
        b.orders[coid] |= {'status': 'WORKING', 'filled_qty': 0.0}
        return coid, st
    b.place = slow_place
    live_run(at('2027-01-04'))
    led = Ledger.load(env['tmp'] / 'ledger.json')
    assert led.positions.get('OLD') == pytest.approx(0.5) and not set(led.positions) - {'OLD'}
    assert len(W.load_state()['open_orders']) == len(b.placed)

    for (side, tk, sh, _), o in zip(b.placed, b.orders.values()):   # everything fills after the run
        o['status'], o['filled_qty'] = 'FILLED', sh
    b.place = real_place
    live_run(at('2027-01-04', (14, 0)))            # keep-alive run syncs the fills
    led = Ledger.load(env['tmp'] / 'ledger.json')
    bought = {tk: sh for side, tk, sh, _ in b.placed if side == 'BUY'}
    assert 'OLD' not in led.positions
    assert all(led.positions[tk] == pytest.approx(sh) for tk, sh in bought.items())
    spent = sum(sh * PRICES[tk] for tk, sh in bought.items())
    assert led.cash == pytest.approx(150.0 + 0.5 * 100.0 - spent)   # the late SELL's proceeds were credited
    assert W.load_state()['open_orders'] == []
    live_run(at('2027-01-04', (15, 0)))            # syncing again changes nothing
    assert all(Ledger.load(env['tmp'] / 'ledger.json').positions[tk] == pytest.approx(sh) for tk, sh in bought.items())


def test_simulate_refused_when_live(env, tmp_path):
    assert live_run(at('2027-01-04'), '--simulate', str(tmp_path / 'sim')) == 2


def test_simulate_walks_a_month_without_webull(env, monkeypatch):
    monkeypatch.setattr(W, 'DRY_RUN', True)
    monkeypatch.setattr(W, 'Broker', lambda: pytest.fail('simulate must never build a real Broker'))
    monkeypatch.setattr(W, 'NOTIFY', True)                  # (restored after the test)
    sim = env['tmp'] / 'sim'
    sim.mkdir()
    Ledger(positions={'OLD': 0.5}, cash=150.0, cost_basis={'OLD': 45.0}).save(sim / 'blend_ledger.json')
    for day in ['2027-01-04', '2027-01-05', '2027-01-06', '2027-01-07']:
        assert W.main(['--simulate', str(sim)], now=at(day)) == 0            # no --no-notify: implied
        assert W.NOTIFY is False                                              # a simulation never emails
    led = Ledger.load(sim / 'blend_ledger.json')
    assert 'OLD' not in led.positions and set(led.positions) <= set(TARGETS.index)
    assert led.settled_cash('2027-01-07') >= -1e-6
    state = W.json.loads((sim / 'blend_state.json').read_text())
    assert state['rebalance_done'] and state['topup_dates'] == ['2027-01-05', '2027-01-06']
    assert (sim / 'blend_trade_log.csv').exists() and (sim / 'picks' / 'blend_picks_2027-01.csv').exists()
    assert not (env['tmp'] / 'state.json').exists()                       # the real state file is untouched
    assert Ledger.load(env['tmp'] / 'ledger.json').positions == {'OLD': 0.5}   # and so is the real ledger


def test_keepalive_run_does_not_rewrite_files(env):
    live_run(at('2027-01-04'))                                        # rebalance: writes ledger + state
    led, st = env['tmp'] / 'ledger.json', env['tmp'] / 'state.json'
    snap = (led.read_bytes(), st.read_bytes())
    live_run(at('2027-01-04', (14, 0)))                               # keep-alive: nothing changed
    assert (led.read_bytes(), st.read_bytes()) == snap
    live_run(at('2027-01-07'))                                        # day 4: the Jan 4 sale has settled (a real change)
    snap = (led.read_bytes(), st.read_bytes())
    live_run(at('2027-01-08'))                                        # day 5: nothing at all
    live_run(at('2027-01-08', (14, 0)))
    assert (led.read_bytes(), st.read_bytes()) == snap


@pytest.mark.parametrize('day,dry,expect', [
    ('2026-12-31', True, True),      # last trading day, still dry-run: remind
    ('2026-12-30', True, False),     # not the last day
    ('2026-12-31', False, False),    # already live: no reminder
])
def test_cutover_reminder(env, monkeypatch, day, dry, expect):
    sent = []
    monkeypatch.setattr(W, 'notify', lambda subject, *a, **k: sent.append(subject))
    monkeypatch.setattr(W, 'DRY_RUN', dry)
    W.main(['--confirm-live'] if not dry else [], now=at(day))
    assert any('cutover' in s for s in sent) == expect


def test_preview_carries_reminder_while_dry(env, monkeypatch):
    got = {}
    monkeypatch.setattr(W, 'notify', lambda subject, lines, *a, **k: got.update(subject=subject, lines=lines))
    monkeypatch.setattr(W, 'DRY_RUN', True)
    W.main(['--preview'], now=at('2026-12-31', (16, 30)))
    assert 'preview' in got['subject'] and 'REMINDER' in got['lines'][0]


@pytest.mark.parametrize('when,dry,kill,expect', [
    (('2026-12-31', (14, 34)), True, False, True),    # after the 2:30 PM CT run on the last trading day
    (('2026-12-31', (12, 33)), True, False, False),   # an earlier run that day
    (('2026-12-30', (14, 34)), True, False, False),   # not the last trading day
    (('2026-12-31', (14, 34)), False, False, False),  # blend already live
    (('2026-12-31', (14, 34)), True, True, False),    # kill switch already in
])
def test_stop_2h_reminder(env, monkeypatch, tmp_path, when, dry, kill, expect):
    sent = []
    monkeypatch.setattr(W, 'notify', lambda subject, *a, **k: sent.append(subject))
    monkeypatch.setattr(W, 'DRY_RUN', dry)
    ks = tmp_path / 'KILL_SWITCH_WEBULL_INTRADAY'
    if kill:
        ks.write_text('')
    monkeypatch.setattr(W, 'KILL_SWITCH_2H', ks)
    monkeypatch.setattr(W, 'Broker', lambda: pytest.fail('the reminder must never touch Webull'))
    assert W.main(['--remind-stop-2h'], now=at(*when)) == 0
    assert any('stop the 2-hour' in s for s in sent) == expect


def test_interrupted_rebalance_resumes_without_double_orders(env):
    b = FakeBroker(settled=100.0)
    env['broker']['obj'] = b
    real_place = b.place
    calls = {'n': 0}

    def dying_place(order, limit):                  # the run is cancelled while placing its 5th order
        calls['n'] += 1
        if calls['n'] == 5:
            raise KeyboardInterrupt
        return real_place(order, limit)
    b.place = dying_place
    with pytest.raises(KeyboardInterrupt):
        live_run(at('2027-01-04'))
    st = W.load_state()
    assert len(st['open_orders']) == 4 and st['rebalance_started'] == '2027-01' and not st.get('rebalance_done')

    b.place = real_place                            # re-run (e.g. re-triggered by hand)
    assert live_run(at('2027-01-04', (8, 55))) == 0
    tickers = [(side, tk) for side, tk, *_ in b.placed]
    assert len(tickers) == len(set(tickers))        # nothing placed twice
    led = Ledger.load(env['tmp'] / 'ledger.json')
    assert 'OLD' not in led.positions and led.settled_cash('2027-01-04') >= -1e-6
    for side, tk, sh, _ in b.placed:
        if side == 'BUY':
            assert led.positions[tk] == pytest.approx(sh)   # every fill booked exactly once
    assert W.load_state()['rebalance_done']


def test_expired_buy_goes_back_in_the_queue(env):
    b = FakeBroker(settled=100.0)
    env['broker']['obj'] = b
    real_place = b.place

    def place_aaa_never_fills(order, limit):
        coid, st = real_place(order, limit)
        if order.ticker == 'AAA':
            b.orders[coid] = {'status': 'WORKING', 'filled_qty': 0.0, 'filled_price': 0.0, 'fees': 0.0}
            b.pos['AAA'] -= order.shares
            b.settled += order.shares * order.ref_price
        return coid, st
    b.place = place_aaa_never_fills
    live_run(at('2027-01-04'))
    assert 'AAA' not in W.load_state()['queue']           # AAA was ordered on day 1, so not queued
    for o in b.orders.values():                           # the DAY order expired at the close
        if o['status'] == 'WORKING':
            o['status'] = 'EXPIRED'
    b.place = real_place
    b.settled += 50.0
    live_run(at('2027-01-05'))                            # day 2: sync re-queues AAA, top-up buys it
    day2 = [tk for side, tk, *_ in b.placed if side == 'BUY']
    assert day2.count('AAA') == 2                         # day-1 attempt + day-2 retry
    assert Ledger.load(env['tmp'] / 'ledger.json').positions.get('AAA', 0) > 0



def test_buy_rejected_on_placement_goes_back_in_the_queue(env):
    """Webull refuses some orders outright (HTTP 417, e.g. a fractional limit that isn't marketable);
    those buys must be retried on the top-up days, not dropped until next month."""
    b = FakeBroker(settled=100.0)
    env['broker']['obj'] = b
    real_place = b.place

    def reject_aaa(order, limit):
        if order.ticker == 'AAA' and order.side == 'BUY':
            b.placed.append((order.side, order.ticker, order.shares, limit))
            return 'rejected', 'FAILED: HTTPError: OPENAPI_FRACT_NO_MKT_LMT_QTY_GREAT_1'
        return real_place(order, limit)
    b.place = reject_aaa
    live_run(at('2027-01-04'))
    st = W.load_state()
    assert st['queue'].get('AAA') == st['targets']['AAA']       # queued at its target weight
    assert not any(o['ticker'] == 'AAA' for o in st['open_orders'])
    assert Ledger.load(env['tmp'] / 'ledger.json').positions.get('AAA', 0) == 0
    b.place = real_place
    b.settled += 50.0
    live_run(at('2027-01-05'))                                    # day 2: the top-up buys it
    assert [tk for side, tk, *_ in b.placed if side == 'BUY'].count('AAA') == 2
    assert Ledger.load(env['tmp'] / 'ledger.json').positions.get('AAA', 0) > 0
    assert 'AAA' not in W.load_state()['queue']

class CheckBroker(FakeBroker):
    """FakeBroker plus the fields blend_check reads."""
    def balance(self):
        led = Ledger.load(W.LEDGER_PATH)
        nav = led.nav(PRICES) + 2.0 * PRICES['TEM']              # + the personal TEM shares
        return {'settled_cash': self.settled, 'cash_balance': led.cash, 'net_liquidation_value': nav}

    def raw_positions(self):
        return [{'symbol': t, 'quantity': q, 'last_price': PRICES.get(t, 10.0)} for t, q in self.pos.items()]


def test_blend_check_after_a_live_day(env, monkeypatch, capsys):
    import blend_check as BC
    b = CheckBroker(settled=100.0)
    env['broker']['obj'] = b
    live_run(at('2027-01-04'))
    monkeypatch.setattr(BC, 'LEDGER_PATH', W.LEDGER_PATH)
    assert BC.main(['--no-decrypt', '--date', '2027-01-04']) == 0
    assert 'OK:' in capsys.readouterr().out

    first_buy = next(c for c, o in b.orders.items() if b.placed[int(c[2:])][0] == 'BUY')
    b.orders[first_buy]['filled_qty'] += 0.01                     # Webull says more filled than the ledger booked
    assert BC.main(['--no-decrypt', '--date', '2027-01-04']) == 1
    assert 'ledger booked' in capsys.readouterr().out


def test_partial_fills_book_incremental_price_and_fee(env):
    from blend_ledger import Ledger as L
    led = L(cash=100.0)
    state = {'open_orders': [{'client_order_id': 'x', 'ticker': 'AAA', 'side': 'BUY', 'shares': 2.0,
                              'placed': '2027-01-04', 'applied_qty': 0.0}], 'targets': {'AAA': 0.1}}

    class B:
        f = {'status': 'PARTIALLY_FILLED', 'filled_qty': 1.0, 'filled_price': 10.0, 'fees': 0.02}
        def order_fill(self, coid):
            return dict(self.f)
    b = B()
    W.sync_open_orders(b, state, led, pd.Timestamp('2027-01-04'))
    b.f = {'status': 'FILLED', 'filled_qty': 2.0, 'filled_price': 11.0, 'fees': 0.03}   # 2nd share at 12.00
    W.sync_open_orders(b, state, led, pd.Timestamp('2027-01-04'))
    assert led.positions['AAA'] == pytest.approx(2.0)
    assert led.cash == pytest.approx(100.0 - 22.0 - 0.03)            # total cost 10 + 12, fee once
    assert state['open_orders'] == []


class AcctBroker(CheckBroker):
    """Cash and value come from the account itself (not the ledger), like the real Webull balance."""
    def __init__(self, settled=100.0, cash=150.0):
        super().__init__(settled=settled)
        self.cash = cash

    def place(self, order, limit):
        coid, st = super().place(order, limit)
        self.cash += (-1 if order.side == 'BUY' else 1) * order.shares * order.ref_price
        return coid, st

    def balance(self):
        nav = sum(q * PRICES.get(t, 10.0) for t, q in self.pos.items()) + self.cash
        return {'settled_cash': self.settled, 'cash_balance': self.cash, 'net_liquidation_value': nav}


def _late_fill_day(env):
    """Day 1 where the first buy is still WORKING when the run ends, then fills before the check."""
    b = AcctBroker()
    env['broker']['obj'] = b
    real_place, late = b.place, {}

    def place_first_buy_working(order, limit):
        coid, st = real_place(order, limit)
        if order.side == 'BUY' and not late:
            cost = order.shares * order.ref_price
            b.orders[coid].update(status='WORKING', filled_qty=0.0)
            b.pos[order.ticker] -= order.shares
            b.settled += cost
            b.cash += cost
            late.update(coid=coid, order=order, cost=cost)
        return coid, st
    b.place = place_first_buy_working
    live_run(at('2027-01-04'))
    o = late['order']                                     # ...and it fills a minute after the run
    b.orders[late['coid']].update(status='FILLED', filled_qty=o.shares, filled_price=o.ref_price)
    b.pos[o.ticker] = b.pos.get(o.ticker, 0) + o.shares
    b.settled -= late['cost']
    b.cash -= late['cost']
    return b, o


def test_blend_check_late_fill_is_a_note_not_a_problem(env, monkeypatch):
    import blend_check as BC
    b, o = _late_fill_day(env)
    issues, notes, n, report = BC.run_check(pd.Timestamp('2027-01-04'), Ledger.load(W.LEDGER_PATH), W.load_state(), b)
    assert issues == [] and n > 0
    assert any(f'{o.ticker}: filled' in x and 'next run books it' in x for x in notes)
    assert any('more cash than the account' in x and 'expected' in x for x in notes)   # not a false alarm
    assert 'OK:' in report


def test_blend_check_email_mode_keeps_amounts_out_of_the_log(env, monkeypatch, capsys):
    import blend_check as BC
    _late_fill_day(env)
    capsys.readouterr()                                                       # drop the blend run's own log
    monkeypatch.setattr(BC, 'LEDGER_PATH', W.LEDGER_PATH)
    sent = []
    monkeypatch.setattr(W, 'notify', lambda subject, lines, table=None, public_summary=None: sent.append((subject, lines, public_summary)))
    assert BC.main(['--no-decrypt', '--date', '2027-01-04', '--email']) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith('blend check 2027-01-04: OK;') and 'emailed' in out
    assert '$' not in out and len(out.splitlines()) == 1                     # the Actions log is public
    (subject, lines, public), = sent
    assert subject == 'Blend check 2027-01-04: OK' and '<pre' in lines[0] and '$' in lines[0]
    assert '$' not in public[0]

    sent.clear()                                                              # a day without orders: no email
    assert BC.main(['--no-decrypt', '--date', '2027-01-07', '--email']) == 0
    assert sent == [] and 'no email' in capsys.readouterr().out


class MarkBroker(AcctBroker):
    """Net liquidation is built from market_value, and last_price sits 2% above it (as Webull's can)."""
    def raw_positions(self):
        return [{'symbol': t, 'quantity': q, 'market_value': q * PRICES.get(t, 10.0),
                 'last_price': PRICES.get(t, 10.0) * 1.02} for t, q in self.pos.items()]


def test_blend_check_prices_like_net_liquidation_and_a_recorded_withdrawal_clears_it(env):
    import blend_check as BC
    b = MarkBroker()
    env['broker']['obj'] = b
    live_run(at('2027-01-04'))
    b.pos['XRX'] = 30.0                          # $300 of personal shares: $6 of noise at last_price
    check = lambda: BC.run_check(pd.Timestamp('2027-01-04'), Ledger.load(W.LEDGER_PATH), W.load_state(), b)[0]
    assert check() == []
    b.cash -= 4.02                               # ... paid for with the blend's cash
    assert any('more cash than the account' in x for x in check())
    led = Ledger.load(W.LEDGER_PATH)
    led.cash_flow(-4.02, 'bought XRX personally')
    led.save(W.LEDGER_PATH)
    assert check() == []


def test_blend_check_email_flags_a_real_mismatch(env, monkeypatch, capsys):
    import blend_check as BC
    b = AcctBroker()
    env['broker']['obj'] = b
    live_run(at('2027-01-04'))
    held = next(t for t, q in Ledger.load(W.LEDGER_PATH).positions.items() if q > 0)
    b.pos[held] = 0.0                                                          # sold by hand in the app
    monkeypatch.setattr(BC, 'LEDGER_PATH', W.LEDGER_PATH)
    sent = []
    monkeypatch.setattr(W, 'notify', lambda subject, lines, table=None, public_summary=None: sent.append(subject))
    assert BC.main(['--no-decrypt', '--date', '2027-01-04', '--email']) == 1
    assert sent and sent[0].startswith('Blend check 2027-01-04: LOOK AT')
    assert 'LOOK AT' in capsys.readouterr().out
