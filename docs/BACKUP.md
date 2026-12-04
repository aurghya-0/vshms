# Backup and restore (task A5)

```bash
uv run vshms backup                     # snapshot into <data folder>/backups, then tidy old ones
uv run vshms backup --to /media/usb     # snapshot into a folder you choose (a USB drive); never tidied
uv run vshms verify-backup <file>       # checksum and integrity check, changes nothing
uv run vshms restore <file>             # asks first; add --yes to skip the question
```

- A snapshot is taken with SQLite's online backup API, so it is consistent while the app is running. It is a file `vshms-YYYYMMDD-HHMMSS.db` (UTC) next to `vshms-….db.manifest.json`, which holds the SHA-256, the size and the time.
- A snapshot is trusted only when the checksum matches **and** SQLite's `integrity_check` says `ok`. A copy that fails either check is refused with a plain message.
- **Tidying** (`data_dir/backups` only) keeps the newest snapshot of each of the last 24 hours and of each of the last 30 hospital days (IST). Change with `VSHMS_BACKUP_HOURLY_KEEP` and `VSHMS_BACKUP_DAILY_KEEP`. The newest snapshot is never removed. Files that are not snapshots are left alone.
- **Restore** verifies the snapshot first, refuses while the app has the database open (close it first), and never deletes the current database: it is kept as `vshms.db.before-restore-<time>`, with any leftover WAL files beside it. The restore is recorded in the audit log (`backup.restored`); `backup --to` is recorded as `backup.exported`.
- The hourly schedule itself belongs to the background job queue (not built yet). Until then run `vshms backup` from the operating system's scheduler.
- Backups are **not encrypted yet**. How they are protected is decided by the SQLCipher spike (C2) and the recovery-key design; treat the backups folder like the database itself.
- Only SQLite is covered. The cloud relay's PostgreSQL is backed up with the PostgreSQL tools.

## Power-cut test (task A6)

`tests/durability/` starts a writer process that adds users (three per transaction, each with its outbox entry and audit event), kills it at a random moment with no warning, and checks the database: `integrity_check`, no half-written transaction, every acknowledged commit present, audit chain intact. It runs 25 cycles by default (marked `slow`); for a release run 500:

```bash
VSHMS_KILL_CYCLES=500 uv run pytest tests/durability -m slow
```

Run it before every release and after any change to `db.py`, the outbox, the audit log or the backup code. Results of release runs are in [docs/adr/0004-durability-results.md](adr/0004-durability-results.md).
