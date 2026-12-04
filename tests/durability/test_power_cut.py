"""Power-cut test (task A6): kill a writing process at random moments and check the database.

Each cycle starts ``writer.main`` in a new process, lets it write for a random moment and kills
it without warning (SIGKILL, or TerminateProcess on Windows: no chance to clean up, like a power
cut). Then it checks, on the same database:

* SQLite's ``integrity_check`` is ``ok``;
* no half-written transaction: every user has its insert outbox entry and its audit event, and
  there is no outbox entry or audit event without its user;
* batches are all-or-nothing (the writer inserts three users per transaction);
* every batch the writer acknowledged is present (synchronous=FULL: a commit survives);
* the audit hash chain is intact;
* a backup taken during the cycle is healthy.

The cycle count comes from ``VSHMS_KILL_CYCLES`` (default 25, to keep CI short). Before a
release run 500: ``VSHMS_KILL_CYCLES=500 uv run pytest tests/durability -m slow``.
"""

import multiprocessing
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from tests.durability import writer
from tests.durability.writer import BATCH
from vshms.config import Settings
from vshms.core import accounts, audit, backup
from vshms.db import make_engine, make_session_factory
from vshms.sync.outbox import Outbox

pytestmark = pytest.mark.slow

CYCLES = int(os.environ.get("VSHMS_KILL_CYCLES", "25"))


def run_and_kill(data_dir: Path, device: str, runtime: float) -> list[str]:
    """Start the writer, let it run for ``runtime`` seconds after it is ready, kill it, and
    return the batches it acknowledged."""
    context = multiprocessing.get_context("spawn")  # a fresh interpreter, as on Windows
    inbox, outbox = context.Pipe(duplex=False)
    process = context.Process(target=writer.main, args=(data_dir, device, outbox))
    process.start()
    outbox.close()
    assert inbox.recv() == "ready"
    process.join(timeout=runtime)  # the writer never exits by itself: the timeout is the delay
    process.kill()  # SIGKILL, or TerminateProcess on Windows: no chance to clean up
    process.join()
    acknowledged = []
    while True:
        try:  # on Windows a pipe whose writer was killed raises instead of reporting no data
            if not inbox.poll():
                break
            acknowledged.append(inbox.recv())
        except (EOFError, OSError):
            break
    inbox.close()
    return acknowledged


def check_database(settings: Settings, acknowledged: list[str]) -> int:
    """Assert every durability property; return the number of users now stored."""
    engine = make_engine(settings)
    try:
        with make_session_factory(engine)() as session:
            assert session.execute(text("pragma integrity_check")).scalars().all() == ["ok"]
            users = {u.id: u.username for u in session.scalars(select(accounts.User))}
            inserted = set(
                session.scalars(
                    select(Outbox.row_id).where(
                        Outbox.table_name == "core_user", Outbox.op == "insert"
                    )
                )
            )
            audited = {
                e.entity_id
                for e in session.scalars(
                    select(audit.AuditEvent).where(audit.AuditEvent.action == "user.created")
                )
            }
            assert set(users) == inserted == audited, "a row, its outbox entry and its audit event"
            assert audit.verify_chain(session).ok, "the audit chain is intact"
            # Audit events are syncable rows too, so each has its own outbox entry.
            outbox_entries = session.scalar(select(func.count()).select_from(Outbox))
            audit_events = session.scalar(select(func.count()).select_from(audit.AuditEvent))
            assert outbox_entries == len(users) + audit_events

            by_batch: dict[str, int] = {}
            for name in users.values():
                batch = name.rsplit("-", 1)[0]
                by_batch[batch] = by_batch.get(batch, 0) + 1
            assert set(by_batch.values()) <= {BATCH}, "a batch was half written"
            missing = set(acknowledged) - set(by_batch)
            assert not missing, f"acknowledged batches were lost: {sorted(missing)[:3]}"
            return len(users)
    finally:
        engine.dispose()


def test_a_database_survives_being_killed_in_the_middle_of_writing(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    import vshms.sync.outbox  # noqa: F401  (registers the outbox table)
    from vshms.db import Base

    engine = make_engine(settings)
    Base.metadata.create_all(engine)
    engine.dispose()
    rng = secrets.SystemRandom()  # when to kill: any moment, not repeatable by design
    acknowledged: list[str] = []
    stored = 0

    for cycle in range(CYCLES):
        device = f"K{cycle}"
        acknowledged += run_and_kill(settings.data_dir, device, rng.uniform(0.0, 0.4))
        stored = check_database(settings, acknowledged)
        if cycle % 50 == 10:  # a backup taken at an arbitrary moment is healthy too
            db_path = settings.data_dir / "vshms.db"
            snapshot = backup.create_snapshot(db_path, tmp_path / "b", now=datetime.now(UTC))
            backup.verify_snapshot(snapshot.path)

    assert stored >= len(acknowledged) * BATCH
