# 0005. SQLCipher spike (C2): NOT RUN

Status: **open. Nothing here has been run or verified.**

## What exists

`spikes/sqlcipher_spike.py` checks, against the `sqlcipher3` driver and SQLAlchemy: create and reopen with the right key, refusal with a wrong key, and that the file header is not plain SQLite. It adds no dependency to the project.

## Why it was not run

`sqlcipher3` is not an approved dependency (CLAUDE.md: ask before adding one), and the attempt to fetch it for a one-off run was refused. No result, success or failure, is claimed.

## To finish C2

1. Approve a driver (`sqlcipher3-binary` has Linux wheels; whether a Windows wheel exists for Python 3.12+ is **unknown**: check, and if not, build one in the `windows-latest` CI job).
2. Run the spike on Windows and Linux and record the outcome here.
3. Decide key storage. Proposal, unverified: a random key held in the Windows DPAPI-protected store (or OS keyring), plus a printed recovery key that derives the same database key (PLAN.md section 7). The backup code in `core/backup.py` uses SQLite's online backup API, which must be re-checked against an encrypted database.
4. If it works, add an encryption setting to `db.py`.
