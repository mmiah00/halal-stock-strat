"""Tests for blend_vault.py (encrypted ledger/state storage for GitHub Actions)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blend_vault as V   # noqa: E402


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setenv('BLEND_VAULT_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(V, 'KEY_PATH', tmp_path / 'no.key')
    st, va = tmp_path / 'state', tmp_path / 'vault'
    st.mkdir()
    (st / 'blend_ledger.json').write_text('{"cash": 162.9}')
    (st / 'blend_trade_log.csv').write_text('timestamp,mode\n')
    return st, va


def test_roundtrip_and_ciphertext_hides_values(dirs):
    st, va = dirs
    assert sorted(V.encrypt(st, va)) == ['blend_ledger.json', 'blend_trade_log.csv']
    assert b'162.9' not in (va / 'blend_ledger.json.enc').read_bytes()
    (st / 'blend_ledger.json').unlink()
    assert 'blend_ledger.json' in V.decrypt(st, va)
    assert (st / 'blend_ledger.json').read_text() == '{"cash": 162.9}'
    assert oct((st / 'blend_ledger.json').stat().st_mode & 0o777) == '0o600'


def test_unchanged_files_are_not_reencrypted(dirs):
    st, va = dirs
    V.encrypt(st, va)
    before = (va / 'blend_ledger.json.enc').read_bytes()
    assert V.encrypt(st, va) == []
    assert (va / 'blend_ledger.json.enc').read_bytes() == before        # no churn -> no commit
    (st / 'blend_ledger.json').write_text('{"cash": 1.0}')
    assert V.encrypt(st, va) == ['blend_ledger.json']


def test_wrong_key_and_tampering_fail(dirs, monkeypatch):
    st, va = dirs
    V.encrypt(st, va)
    enc = va / 'blend_ledger.json.enc'
    data = bytearray(enc.read_bytes()); data[40] ^= 1; enc.write_bytes(bytes(data))
    with pytest.raises(InvalidToken):
        V.decrypt(st, va)
    monkeypatch.setenv('BLEND_VAULT_KEY', Fernet.generate_key().decode())
    with pytest.raises(InvalidToken):
        V.decrypt(st, va)


def test_no_key_refuses(dirs, monkeypatch):
    st, va = dirs
    monkeypatch.delenv('BLEND_VAULT_KEY')
    with pytest.raises(SystemExit):
        V.encrypt(st, va)
