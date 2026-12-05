"""Applying changes pulled from the relay (docs/SYNC.md, part 6).

``pull_pending`` asks the relay for the hospital's changes after the last server sequence this
computer saw, page by page, and applies each through ``apply_change``:

* rows of a branch-only table made at another branch are skipped (``vshms.sync.scope``);
* a row this computer doesn't have is inserted;
* append-only rows (clinical, financial, stock, audit) never conflict: one already here is kept;
* other rows take the incoming version only if its HLC is higher (last writer wins).

Rows are written with Core statements on the session's connection, so outbox capture doesn't
see them and they aren't pushed back. The clock follows every stamp received.

A change that can't be applied (a unique code another computer also used, a row whose parent
hasn't arrived, a table from a newer version of VSHMS) is set aside in ``sync_parked`` with its
reason, and tried again on every later pull. Each page commits with the new server sequence, so
an interrupted pull starts again where it stopped.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import DateTime, Integer, String, Table, Text, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from vshms.core.append_only import is_append_only_model
from vshms.core.hlc import HlcError, HybridClock
from vshms.core.sync_base import SyncBase, utc_now
from vshms.db import Base
from vshms.sync import device, scope
from vshms.sync.push import note_contact, note_failure
from vshms.sync.relay import RelayClient, RelayError

APPLIED, SKIPPED = "applied", "skipped"


class Parked(Base):
    """A pulled change that could not be applied yet. Local; not synced."""

    __tablename__ = "sync_parked"
    __table_args__ = ({"sqlite_autoincrement": True},)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    relay_seq: Mapped[int] = mapped_column(Integer)
    table_name: Mapped[str] = mapped_column(String(64))
    row_id: Mapped[str] = mapped_column(String(64))
    hlc: Mapped[str] = mapped_column(String(40))
    op: Mapped[str] = mapped_column(String(8))
    snapshot: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(String(40))
    parked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


@dataclass(frozen=True)
class Pulled:
    applied: int
    parked: int
    error: str = ""


class CannotApply(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def synced_models() -> dict[str, tuple[Table, type[SyncBase]]]:
    found: dict[str, tuple[Table, type[SyncBase]]] = {}
    for mapper in Base.registry.mappers:
        if issubclass(mapper.class_, SyncBase):
            table: Table = mapper.local_table  # type: ignore[assignment]
            found[table.name] = (table, mapper.class_)
    return found


def _value(column: Any, raw: Any) -> Any:
    """A snapshot value (as ``vshms.sync.outbox.snapshot_of`` wrote it) back to Python."""
    if raw is None:
        return None
    try:
        kind = column.type.python_type
    except NotImplementedError:
        return raw
    if isinstance(kind, type) and issubclass(kind, Enum):
        return kind(raw)
    if kind is datetime:
        return datetime.fromisoformat(raw)
    if kind is date:
        return date.fromisoformat(raw)
    if kind is Decimal:
        return Decimal(str(raw))
    if kind is bool:
        return bool(raw)
    return raw


def decode_snapshot(table: Table, snapshot: str) -> dict[str, Any]:
    try:
        data = json.loads(snapshot)
        return {key: _value(table.c[key], raw) for key, raw in data.items() if key in table.c}
    except (ValueError, TypeError, KeyError) as error:
        raise CannotApply("bad_row") from error


def apply_change(session: Session, change: dict[str, Any], my_site: str) -> str:
    """Apply one pulled change. Returns ``applied`` or ``skipped``; raises ``CannotApply``."""
    known = synced_models().get(str(change["tbl"]))
    if known is None:
        raise CannotApply("unknown_table")
    table, model = known
    values = decode_snapshot(table, str(change["snapshot"]))
    if values.get("id") != change["row_id"]:
        raise CannotApply("bad_row")
    if not scope.receives(table.name, str(values.get("site_id", "")), my_site):
        return SKIPPED
    connection = session.connection()
    here = connection.execute(
        select(table.c.updated_hlc).where(table.c.id == change["row_id"])
    ).first()
    try:
        with session.begin_nested():
            if here is None:
                connection.execute(insert(table).values(**values))
            elif is_append_only_model(model) or (here[0] or "") >= change["hlc"]:
                return SKIPPED
            else:
                changed = {k: v for k, v in values.items() if k != "id"}
                connection.execute(
                    update(table).where(table.c.id == change["row_id"]).values(**changed)
                )
    except IntegrityError as error:
        raise CannotApply("clash") from error
    return APPLIED


def _try(session: Session, change: dict[str, Any], my_site: str, clock: HybridClock) -> str:
    try:
        clock.receive(str(change["hlc"]))
    except HlcError:
        return "bad_row"
    try:
        apply_change(session, change, my_site)
    except CannotApply as refused:
        return refused.reason
    return ""


def _park(session: Session, change: dict[str, Any], reason: str, now: datetime) -> None:
    session.add(Parked(relay_seq=int(change["seq"]), table_name=str(change["tbl"]),
                       row_id=str(change["row_id"]), hlc=str(change["hlc"]), op=str(change["op"]),
                       snapshot=str(change["snapshot"]), reason=reason, parked_at=now))  # fmt: skip


def retry_parked(session: Session, my_site: str, clock: HybridClock) -> int:
    done = 0
    for parked in session.scalars(select(Parked).order_by(Parked.id)).all():
        change = {"seq": parked.relay_seq, "tbl": parked.table_name, "row_id": parked.row_id,
                  "hlc": parked.hlc, "op": parked.op, "snapshot": parked.snapshot}  # fmt: skip
        reason = _try(session, change, my_site, clock)
        if reason:
            parked.reason = reason
        else:
            session.delete(parked)
            done += 1
    return done


def pull_pending(
    session: Session, client: RelayClient, clock: HybridClock, now: datetime
) -> Pulled:
    """Fetch and apply every change after the last server sequence seen. Commits per page."""
    enrolment = device.current(session)
    if enrolment is None or enrolment.revoked_at is not None:
        return Pulled(0, 0, "not_connected")
    my_site = enrolment.site_code
    applied = retry_parked(session, my_site, clock)
    parked = 0
    session.commit()
    while True:
        try:
            answer = client.pull(after=enrolment.pulled_seq)
        except RelayError as error:
            session.rollback()
            note_failure(session, error.code, now)
            session.commit()
            return Pulled(applied, parked, error.code)
        for change in answer.get("changes", []):
            reason = _try(session, change, my_site, clock)
            if reason:
                _park(session, change, reason, now)
                parked += 1
            else:
                applied += 1
        enrolment.pulled_seq = int(answer.get("last", enrolment.pulled_seq))
        note_contact(session, now)
        session.commit()
        if not answer.get("more"):
            enrolment.pulled_at = now
            session.commit()
            return Pulled(applied, parked)


def parked_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Parked)) or 0


def parked_reasons(session: Session) -> dict[str, int]:
    """How many pulled changes are set aside, by reason."""
    rows = session.execute(select(Parked.reason, func.count()).group_by(Parked.reason))
    return {str(reason): int(n) for reason, n in rows}
