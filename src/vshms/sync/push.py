"""Pushing this computer's outbox to the relay (docs/SYNC.md, part 5).

``push_pending`` sends unpushed outbox entries, oldest first, in batches, and marks each batch
pushed when the relay confirms it. The relay ignores an entry it already holds (by device and
outbox ``seq``), so a batch that was stored but whose answer was lost is simply sent again.

Before the first push, ``backfill`` gives every syncable row that has no outbox entry one: rows
written by raw SQL, by migrations, or before capture existed (ADR 0003, consequences).

Nothing here touches a request; the background runner (``vshms.sync.runner``) and tests call it.
Each call records how it went on the enrolment row, for the sidebar status.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import exists, func, insert, select
from sqlalchemy.orm import Session

from vshms.core.hlc import HybridClock
from vshms.core.sync_base import SyncBase
from vshms.db import Base
from vshms.sync import device, logins
from vshms.sync.outbox import DELETE, INSERT, Outbox, mark_pushed, pending, snapshot_of
from vshms.sync.relay import RelayClient, RelayError

BATCH = 500  # the relay's MAX_BATCH
BACKFILL_CHUNK = 1000


@dataclass(frozen=True)
class Pushed:
    sent: int
    error: str = ""  # the relay's reason, "offline", or "" when everything went


def _syncable_models() -> list[tuple[str, type[SyncBase]]]:
    found = [
        (str(m.local_table.name), m.class_)  # type: ignore[attr-defined]
        for m in Base.registry.mappers
        if issubclass(m.class_, SyncBase)
    ]
    return sorted(found, key=lambda pair: pair[0])


def backfill(session: Session, clock: HybridClock, now: datetime) -> int:
    """Give every syncable row without an outbox entry one. Does not commit. Returns how many."""
    added = 0
    for table, model in _syncable_models():
        missing = select(model).where(
            ~exists().where(Outbox.table_name == table, Outbox.row_id == model.id)
        )
        rows: list[dict[str, Any]] = []
        for obj in session.scalars(missing):
            rows.append({
                "table_name": table, "row_id": obj.id, "op": DELETE if obj.deleted else INSERT,
                "hlc": obj.updated_hlc or clock.now().encode(), "snapshot": snapshot_of(obj),
                "created_at": now,
            })  # fmt: skip
            if len(rows) >= BACKFILL_CHUNK:
                session.execute(insert(Outbox), rows)
                added += len(rows)
                rows = []
        if rows:
            session.execute(insert(Outbox), rows)
            added += len(rows)
    return added


def _wire(entry: Outbox) -> dict[str, Any]:
    return {"outbox_seq": entry.seq, "tbl": entry.table_name, "row_id": entry.row_id,
            "hlc": entry.hlc, "op": entry.op, "snapshot": entry.snapshot}  # fmt: skip


def push_pending(
    session: Session, client: RelayClient, clock: HybridClock, now: datetime
) -> Pushed:
    """Send everything waiting, committing after each confirmed batch."""
    enrolment = device.current(session)
    if enrolment is None or enrolment.revoked_at is not None:
        return Pushed(0, "not_connected")
    if enrolment.backfilled_at is None:
        backfill(session, clock, now)
        enrolment.backfilled_at = now
        session.commit()
    sent = 0
    while entries := pending(session, BATCH):
        try:
            client.push([_wire(e) for e in entries])
        except RelayError as error:
            session.rollback()
            note_failure(session, error.code, now)
            session.commit()
            return Pushed(sent, error.code)
        mark_pushed(session, [e.seq for e in entries], now=now)
        note_contact(session, now)
        session.commit()
        sent += len(entries)
    if sent == 0:
        _reached_if_quiet(session, client, now)
        session.commit()
    return Pushed(sent)


def note_contact(session: Session, now: datetime) -> None:
    enrolment = device.current(session)
    if enrolment is not None:
        enrolment.last_contact_at = now
        enrolment.offline_since = None
        enrolment.last_error = ""


def _reached_if_quiet(session: Session, client: RelayClient, now: datetime) -> None:
    """Nothing to send: still check the relay answers, so the status stays honest."""
    try:
        client.ping()
    except RelayError as error:
        note_failure(session, error.code, now)
        return
    note_contact(session, now)


def note_failure(session: Session, code: str, now: datetime) -> None:
    if code == "device_revoked":
        logins.mark_revoked(session, now)
    enrolment = device.current(session)
    if enrolment is not None:
        enrolment.last_error = code
        if enrolment.offline_since is None:
            enrolment.offline_since = now


def waiting(session: Session) -> int:
    """How many changes are still to be sent."""
    unsent = select(func.count()).select_from(Outbox).where(Outbox.pushed_at.is_(None))
    return session.scalar(unsent) or 0
