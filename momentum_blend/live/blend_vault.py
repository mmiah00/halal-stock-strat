"""Encrypted storage for the blend's private files (LIVE_SETUP_PLAN.md, Step 6).

GitHub Actions runners keep nothing between runs, so the ledger, state and trade log have to live in
the repo. The repo is going public and those files hold account values, so they're committed only
as Fernet-encrypted copies in vault/ (AES-128-CBC + HMAC-SHA256; tampering makes decryption fail).
The plaintext stays in state/ (gitignored).

Key: env BLEND_VAULT_KEY (the GitHub secret), else conf/vault.key (gitignored, local).

    python momentum_blend/live/blend_vault.py keygen     # once: writes conf/vault.key, prints the gh command
    python momentum_blend/live/blend_vault.py decrypt    # vault/*.enc -> state/   (after git pull)
    python momentum_blend/live/blend_vault.py encrypt    # state/ -> vault/*.enc, only files whose content changed
    python momentum_blend/live/blend_vault.py status
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_DIR = HERE / 'state'
VAULT_DIR = HERE / 'vault'
KEY_PATH = HERE / 'conf' / 'vault.key'
FILES = ['blend_ledger.json', 'blend_state.json', 'blend_trade_log.csv']


def _fernet():
    from cryptography.fernet import Fernet
    key = os.environ.get('BLEND_VAULT_KEY', '').strip()
    if not key and KEY_PATH.exists():
        key = KEY_PATH.read_text().strip()
    if not key:
        raise SystemExit('no vault key: set BLEND_VAULT_KEY or run `blend_vault.py keygen`')
    return Fernet(key.encode())


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    os.replace(tmp, path)


def decrypt(state_dir: Path = STATE_DIR, vault_dir: Path = VAULT_DIR) -> list[str]:
    f = _fernet()
    done = []
    for name in FILES:
        enc = vault_dir / f'{name}.enc'
        if enc.exists():
            _write_private(state_dir / name, f.decrypt(enc.read_bytes()))
            done.append(name)
    return done


def encrypt(state_dir: Path = STATE_DIR, vault_dir: Path = VAULT_DIR) -> list[str]:
    """Re-encrypt only files whose plaintext differs from what the vault holds (Fernet output is
    randomized, so re-encrypting unchanged files would make a commit every run)."""
    f = _fernet()
    changed = []
    for name in FILES:
        plain, enc = state_dir / name, vault_dir / f'{name}.enc'
        if not plain.exists():
            continue
        data = plain.read_bytes()
        if enc.exists() and f.decrypt(enc.read_bytes()) == data:
            continue
        _write_private(enc, f.encrypt(data))
        changed.append(name)
    return changed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('cmd', choices=['keygen', 'decrypt', 'encrypt', 'status'])
    args = ap.parse_args(argv)
    if args.cmd == 'keygen':
        from cryptography.fernet import Fernet
        if KEY_PATH.exists():
            print(f'{KEY_PATH} already exists; not overwriting'); return 1
        _write_private(KEY_PATH, Fernet.generate_key() + b'\n')
        print(f'key written to {KEY_PATH}\nnow store it as the GitHub secret:\n'
              f'    gh secret set BLEND_VAULT_KEY < {KEY_PATH.relative_to(HERE.parents[1])}')
        return 0
    if args.cmd == 'decrypt':
        print('decrypted:', decrypt() or 'nothing in the vault')
    elif args.cmd == 'encrypt':
        print('encrypted:', encrypt() or 'no changes')
    else:
        f = _fernet()
        for name in FILES:
            plain, enc = STATE_DIR / name, VAULT_DIR / f'{name}.enc'
            st = ('missing' if not enc.exists() else
                  'no plaintext' if not plain.exists() else
                  'in sync' if f.decrypt(enc.read_bytes()) == plain.read_bytes() else 'CHANGED (run encrypt)')
            print(f'{name:22s} {st}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
