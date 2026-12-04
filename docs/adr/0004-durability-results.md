# ADR 0004: Power-cut durability results

Status: accepted (task A6). Append a new dated section for each release run.

## Method

`tests/durability/test_power_cut.py` (see [docs/BACKUP.md](../BACKUP.md)): a writer process adds users three to a transaction, each with its outbox entry and audit event, over a database in WAL mode with `synchronous=FULL`. Each cycle the test starts a fresh process, kills it after a random 0 to 0.4 s of writing (SIGKILL, no clean-up), then checks: `PRAGMA integrity_check`; every user, its insert outbox entry and its audit event exist together or not at all; no batch is half written; every batch the writer acknowledged is present; the audit hash chain verifies. A backup is taken and verified at cycles 10, 60, 110 and so on. The same database carries over from cycle to cycle, so damage would accumulate.

## Results

| Date | Cycles | Result | Environment |
|---|---|---|---|
| 4 Dec 2026 | 500 | **Passed**: no corruption, no half-written batch, no lost acknowledged commit, audit chain intact at every cycle | Linux (container), Python 3.13, SQLite 3.53.1, code at commit 77ccf00 plus the A5 backup module |

## Limits of this evidence

- A process kill is not a power cut. It proves that SQLite's journalling and our transaction boundaries are sound; it cannot prove the disk honours `fsync`. That is a hardware property: cheap USB sticks, some SSDs without power-loss protection and some virtual disks can lie.
- The run was on Linux. **The Windows run has not been done** and is required before the Phase 0 exit (cycles use `TerminateProcess` there). Repeat on a Windows 10 PC with a real disk, ideally including a few real pulls of the plug, and add a row.
- The kill lands wherever the writer happens to be; the test does not measure how often that was inside a commit.
