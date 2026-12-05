# 0005. SQLCipher spike (C2)

Status: **works on Linux. On Windows there is no ready-made driver wheel. Decided 05-12-2026 by the project owner: SQLCipher will not be used on Windows, and the Windows run of the `encrypted-db` CI job is removed.**

## What was run (Linux, Python 3.13, `sqlcipher3-binary` 0.6.0, SQLCipher on SQLite 3.51)

`spikes/sqlcipher_spike.py` and `tests/unit/core/test_encrypted_db.py` pass:

- SQLAlchemy works through `create_engine(..., module=sqlcipher3)` with `PRAGMA key` as the first statement on every new connection. (The `sqlite+pysqlcipher` dialect named in TASKS.md is not needed.)
- A wrong key is refused; the file header is not plain SQLite.
- SQLite's online backup API works between two encrypted files, the copy is itself encrypted, `integrity_check` passes on it, and `PRAGMA rekey` works. So `core/backup.py` (snapshot, verify, restore) works unchanged apart from opening connections through `vshms.db.raw_connect`.

## What it means for the code

- `Settings.database_key` (env `VSHMS_DATABASE_KEY`): 64 hex digits. Empty means a plain database. When set, `make_engine`, backup, verify and restore use SQLCipher. The key goes in as a hex literal after validation, so it cannot carry SQL.
- `sqlcipher3-binary` is the optional extra `encrypted`.
- Not done: converting an existing plain database to encrypted (`sqlcipher_export`); starting with a key on a plain file fails ("not a database"). Needed before anyone enables it on a live hospital.

## Not decided or verified

1. **Windows (checked in CI, run 47331727117).** `sqlcipher3-binary` 0.6.0 publishes wheels only for `manylinux x86_64`; uv reports there is no wheel or source distribution for `win_amd64`. So the `encrypted-db` job passes on Ubuntu and fails to install on Windows. Options, not yet tried: (a) build SQLCipher and its Python binding from source in a `windows-latest` job (needs OpenSSL; a sizeable task), (b) look for another maintained Windows-capable binding, (c) leave the Windows install unencrypted and rely on BitLocker for disk encryption. **Decided 05-12-2026: not going ahead with SQLCipher on Windows.** How a Windows install protects data at rest instead is still open.
2. **Where the key lives.** Proposal, unverified: generate a random key at setup; keep it in the Windows DPAPI-protected store for the current user (OS keyring on Linux); print a recovery key at setup that is the same key, so a lost machine can be restored from a backup. Env var is for development only. This needs the mentor's decision (PLAN.md section 7).
3. Performance cost of encryption on a 4 GB PC: not measured.
