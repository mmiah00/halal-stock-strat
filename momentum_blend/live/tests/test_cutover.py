"""Tests for cutover.py's decision helpers (no network, no git)."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cutover as C   # noqa: E402

pytestmark = pytest.mark.filterwarnings('ignore::DeprecationWarning')


def test_choose_adopt_splits_strategy_and_personal():
    pos = [{'symbol': 'NVDA', 'quantity': 0.11373}, {'symbol': 'TEM', 'quantity': 2.0},
           {'symbol': 'SPUS', 'quantity': 3.0}, {'symbol': 'AMD', 'quantity': 0.03284}]
    adopt, ignore, warn = C.choose_adopt(pos, {'NVDA', 'AMD', 'INTC'})
    assert adopt == ['AMD', 'NVDA'] and ignore == ['SPUS', 'TEM'] and warn == []


def test_whole_shares_in_rotation_universe_are_flagged():
    adopt, _, warn = C.choose_adopt([{'symbol': 'INTC', 'quantity': 3.0}], {'INTC'})
    assert adopt == ['INTC'] and warn and 'INTC' in warn[0]


def test_real_universe_excludes_personal_holdings():
    u = C.rotation_universe()
    assert not u & {'JMKE', 'SLV', 'SPUS', 'NIO', 'ADT', 'MDLN', 'TEM', 'UBER'}
    assert {'NVDA', 'AMD', 'INTC', 'URI'} <= u


def _as_dry(src: str) -> str:
    """The real blend_webull.py with DRY_RUN = True, whatever the real file says now (it went live at the cutover)."""
    return src.replace('\nDRY_RUN = False', '\nDRY_RUN = True', 1)


def test_flip_dry_run():
    src = 'x = 1\nDRY_RUN = True\n# DRY_RUN = True in a comment stays\n'
    out = C.flip_dry_run(src)
    assert out.splitlines()[1] == 'DRY_RUN = False' and out.splitlines()[2].startswith('# DRY_RUN = True')
    with pytest.raises(ValueError):
        C.flip_dry_run(out)                                   # already live: refuses
    real = _as_dry(C.WEBULL_SCRIPT.read_text())              # the real file is live since the cutover
    assert C.flip_dry_run(real).count('\nDRY_RUN = False') == 1


@pytest.mark.parametrize('when,ok', [
    ('2026-12-31 15:30', False),    # Thursday, before the 16:00 ET close
    ('2026-12-31 16:10', True),     # after the close
    ('2027-01-01 10:00', True),     # holiday
    ('2027-01-02 10:00', True),     # Saturday
    ('2027-01-04 09:00', True),     # Monday before the open: closed (the blend runs at 9:45 ET)
    ('2027-01-04 10:00', False),    # Monday during the session
    ('2026-12-24 12:30', False),    # half day, before the 13:00 close
])
def test_market_closed(when, ok):
    assert C.market_closed(pd.Timestamp(when, tz='America/New_York'))[0] == ok


class _FakeBroker:
    def balance(self):
        return {'currency': 'USD', 'net_liquidation_value': '300.00', 'cash_balance': '58.54',
                'settled_cash': '-37.09', 'unsettled_cash': '95.63'}

    def raw_positions(self):
        return [{'symbol': 'NVDA', 'quantity': '0.5', 'cost_price': '140', 'last_price': '150', 'market_value': '75'},
                {'symbol': 'TEM', 'quantity': '2', 'cost_price': '68', 'last_price': '66.5', 'market_value': '133'},
                {'symbol': 'AMD', 'quantity': '0.0698', 'cost_price': '480', 'last_price': '481', 'market_value': '33.57'}]


@pytest.fixture
def cut(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    import blend_signal as SIG
    monkeypatch.setenv('BLEND_VAULT_KEY', Fernet.generate_key().decode())
    st, va = tmp_path / 'state', tmp_path / 'vault'
    st.mkdir()
    script = tmp_path / 'blend_webull.py'
    script.write_text(_as_dry(C.WEBULL_SCRIPT.read_text()))   # as it was before the cutover
    (st / 'blend_ledger.json').write_text('{"provisional": true}')
    (st / 'blend_state.json').write_text('{}')
    monkeypatch.setattr(C, 'LEDGER_PATH', st / 'blend_ledger.json')
    monkeypatch.setattr(C.W, 'STATE_PATH', st / 'blend_state.json')
    monkeypatch.setattr(C.W, 'TRADE_LOG_PATH', st / 'blend_trade_log.csv')
    monkeypatch.setattr(C, 'WEBULL_SCRIPT', script)
    monkeypatch.setattr(C, 'SNAPSHOT_DIR', tmp_path / 'snapshots')
    monkeypatch.setattr(C.V, 'encrypt', lambda: _real_encrypt(st, va))
    monkeypatch.setattr(C.W, 'Broker', _FakeBroker)
    monkeypatch.setattr(C, 'kill_switch_on_origin', lambda: (True, 'stub'))
    monkeypatch.setattr(C, 'market_closed', lambda now: (True, 'stub'))
    targets = pd.Series({'NVDA': 0.5, 'MRNA': 0.5})
    monkeypatch.setattr(SIG, 'run', lambda reb, exclude=None: SIG.BlendSignal(reb, reb - pd.Timedelta(days=3), True, '', targets,
                                                                            pd.DataFrame(), pd.DataFrame(), 400))
    monkeypatch.setattr(SIG, 'fetch_daily_bars', lambda syms, through, days=0: {'close': pd.DataFrame([{s: 100.0 for s in syms}])})
    return {'st': st, 'va': va, 'script': script}


import blend_vault as _V   # noqa: E402
_real_encrypt = _V.encrypt


def test_apply_writes_ledger_vault_and_flips_dry_run(cut):
    assert C.main(['--apply']) == 0
    from blend_ledger import Ledger
    led = Ledger.load(cut['st'] / 'blend_ledger.json')
    assert set(led.positions) == {'NVDA', 'AMD'}                        # TEM (personal) not adopted
    assert led.cash == pytest.approx(58.54) and led.pending[0]['amount'] == pytest.approx(95.63)
    assert (cut['va'] / 'blend_ledger.json.enc').exists()
    assert not (cut['st'] / 'blend_state.json').exists()                # dry-run state cleared (backed up)
    assert list(cut['st'].glob('blend_ledger.pre-cutover-*.json')) and list(cut['st'].glob('blend_state.pre-cutover-*.json'))
    assert '\nDRY_RUN = False' in cut['script'].read_text()


def test_apply_refused_without_kill_switch(cut, monkeypatch):
    monkeypatch.setattr(C, 'kill_switch_on_origin', lambda: (False, 'NOT on origin/main'))
    assert C.main(['--apply']) == 1
    assert (cut['st'] / 'blend_ledger.json').read_text() == '{"provisional": true}'
    assert '\nDRY_RUN = True' in cut['script'].read_text() and not cut['va'].exists()


def test_check_mode_writes_nothing(cut):
    assert C.main([]) == 0
    assert (cut['st'] / 'blend_ledger.json').read_text() == '{"provisional": true}'
    assert '\nDRY_RUN = True' in cut['script'].read_text()
