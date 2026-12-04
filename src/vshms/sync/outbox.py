"""Outbox capture (PLAN.md section 5.4, task A3; format in docs/adr/0003-outbox-format.md).

Every syncable row (a ``SyncBase`` model) that a session inserts, changes or tombstones is
stamped with a hybrid logical clock value and the device that made it, and one ``Outbox`` row
records the change. The outbox row is written inside the same flush, in the same transaction,
so the row and its outbox entry commit together or roll back together.

Two guards keep nothing from slipping past the outbox:

* bulk ``update()`` / ``delete()`` statements on syncable tables are rejected (they skip the
  flush, so they would change data without an outbox entry);
* hard-deleting a syncable row is rejected (rows are tombstoned, never removed).

Raw ``text()`` SQL is not inspected; it is for maintenance and tests only. Application code
changes syncable rows through the ORM.

``install_capture`` attaches the events to one session factory (created per app), so nothing is
global and every test database is isolated.
"""

import json
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import DateTime, Integer, String, Text, event, func, insert, inspect, select
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, mapped_column, sessionmaker

from vshms.core.append_only import is_append_only
from vshms.core.hlc import HybridClock
from vshms.core.sync_base import SyncBase, utc_now
from vshms.db import Base

PENDING_KEY = "vshms_outbox_pending"
INSERT, UPDATE, DELETE = "insert", "update", "delete"


class SyncCaptureError(Exception):
    """A write that would bypass the outbox was refused."""


class Outbox(Base):
    """One local change waiting to be pushed to the hub. Not itself syncable."""

    __tablename__ = "sync_outbox"
    __table_args__ = ({"sqlite_autoincrement": True},)

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_name: Mapped[str] = mapped_column(String(64))
    row_id: Mapped[str] = mapped_column(String(36))
    op: Mapped[str] = mapped_column(String(8))  # insert, update or delete (a tombstone)
    hlc: Mapped[str] = mapped_column(String(40), index=True)
    snapshot: Mapped[str] = mapped_column(Text)  # canonical JSON of every column of the row
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    pushed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


def _json_value(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    return value


def snapshot_of(obj: Any) -> str:
    """The row as canonical JSON: column name -> value, keys sorted, no spaces."""
    mapper = inspect(obj).mapper
    data = {
        column.key: _json_value(getattr(obj, attr.key))
        for attr in mapper.column_attrs
        for column in attr.columns
    }
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def syncable_tables() -> set[Any]:
    return {
        mapper.local_table
        for mapper in Base.registry.mappers
        if issubclass(mapper.class_, SyncBase)
    }


class _Capture:
    def __init__(self, clock: HybridClock, site_id: str, device_id: str) -> None:
        self.clock = clock
        self.site_id = site_id
        self.device_id = device_id
        self._restored = False

    def _restore_clock(self, session: Session) -> None:
        """Start the clock after the newest stamp already stored (once, on first use)."""
        if self._restored:
            return
        connection = session.connection()
        if inspect(connection).has_table(Outbox.__tablename__):
            newest = connection.execute(select(func.max(Outbox.hlc))).scalar()
            if newest:
                self.clock.restore(newest)
        self._restored = True

    def before_flush(self, session: Session, _context: Any, _instances: Any) -> None:
        pending: list[tuple[SyncBase, str]] = []
        for obj in session.deleted:
            if isinstance(obj, SyncBase) and not is_append_only(obj):
                raise SyncCaptureError(
                    f"{type(obj).__name__} rows are never deleted: set deleted=True (a tombstone)"
                )
        changed_new = [o for o in session.new if isinstance(o, SyncBase)]
        changed_old = [
            o for o in session.dirty if isinstance(o, SyncBase) and session.is_modified(o)
        ]
        if changed_new or changed_old:
            self._restore_clock(session)
        for obj in changed_new:
            self._stamp(obj, first=True)
            pending.append((obj, INSERT))
        for obj in changed_old:
            self._stamp(obj, first=False)
            tombstoned = obj.deleted and inspect(obj).attrs.deleted.history.has_changes()
            pending.append((obj, DELETE if tombstoned else UPDATE))
        session.info[PENDING_KEY] = pending

    def _stamp(self, obj: SyncBase, *, first: bool) -> None:
        obj.updated_hlc = self.clock.now().encode()
        if first and not obj.site_id:
            obj.site_id = self.site_id
        if first and not obj.device_id:
            obj.device_id = self.device_id

    def after_flush(self, session: Session, _context: Any) -> None:
        pending: list[tuple[SyncBase, str]] = session.info.pop(PENDING_KEY, [])
        if not pending:
            return
        now = utc_now()
        rows = [
            {
                "table_name": inspect(obj).mapper.local_table.name,
                "row_id": obj.id,
                "op": op,
                "hlc": obj.updated_hlc,
                "snapshot": snapshot_of(obj),
                "created_at": now,
            }
            for obj, op in pending
        ]
        # A Core insert on the session's own connection: same transaction, no second flush.
        session.connection().execute(insert(Outbox), rows)

    def reject_bulk(self, state: ORMExecuteState) -> None:
        if not (state.is_update or state.is_delete):
            return
        table = getattr(state.statement, "table", None)
        if table is not None and table in syncable_tables():
            verb = "update()" if state.is_update else "delete()"
            raise SyncCaptureError(
                f"Bulk {verb} on {table.name} would skip the sync outbox. "
                "Load the rows and change them through the ORM instead."
            )


def install_capture(
    factory: sessionmaker[Session], *, clock: HybridClock, site_id: str = "", device_id: str = ""
) -> None:
    """Attach the capture events to every session ``factory`` makes."""
    capture = _Capture(clock, site_id, device_id or clock.device)
    event.listen(factory, "before_flush", capture.before_flush)
    event.listen(factory, "after_flush", capture.after_flush)
    event.listen(factory, "do_orm_execute", capture.reject_bulk)


# ---- reading the outbox (used by the sync engine, and by tests) --------------------------------


def pending(session: Session, limit: int = 500) -> list[Outbox]:
    """Changes not yet pushed, oldest first."""
    return list(
        session.scalars(
            select(Outbox).where(Outbox.pushed_at.is_(None)).order_by(Outbox.seq).limit(limit)
        )
    )


def mark_pushed(session: Session, seqs: list[int], *, now: datetime) -> None:
    for entry in session.scalars(select(Outbox).where(Outbox.seq.in_(seqs))):
        entry.pushed_at = now
