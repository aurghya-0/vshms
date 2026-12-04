"""Hash-chained audit log (PLAN.md section 6, task A4).

Every important action (sign-in, a stock adjustment, a module switch, a read of a sensitive
register) adds one ``AuditEvent``. Each event stores the SHA-256 of the previous event's hash
plus its own canonical JSON, so changing, deleting, inserting or reordering any past event
breaks the chain and ``verify_chain`` finds it. The table is append-only in the ORM; the chain
is what catches edits made behind the ORM's back (a direct SQL change, or a restored file).

Privacy: ``detail`` holds identifiers and short codes only, never names, mobile numbers or
diagnoses (CLAUDE.md). ``record`` refuses anything that is not a short scalar.

Concurrency: one chain per database. SQLite allows a single writer; on PostgreSQL the unique
``seq`` makes a racing writer fail rather than fork the chain, and the caller retries.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, Integer, String, select, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from vshms.core.append_only import append_only
from vshms.core.sync_base import SyncBase
from vshms.db import Base

GENESIS = "0" * 64
MAX_DETAIL_VALUE = 200


class AuditError(Exception):
    """An event was refused (for example, detail that could carry personal data)."""


@append_only
class AuditEvent(SyncBase, Base):
    __tablename__ = "core_audit_event"

    seq: Mapped[int] = mapped_column(Integer, unique=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[str] = mapped_column(String(36), default="")
    action: Mapped[str] = mapped_column(String(48), index=True)  # e.g. "login.failed"
    entity_type: Mapped[str] = mapped_column(String(32), default="")
    entity_id: Mapped[str] = mapped_column(String(36), default="")
    detail: Mapped[str] = mapped_column(String(1000), default="{}")  # canonical JSON
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


def _canonical(
    seq: int,
    occurred_at: datetime,
    actor_id: str,
    action: str,
    entity_type: str,
    entity_id: str,
    detail: str,
) -> str:
    return json.dumps(
        [seq, _iso(occurred_at), actor_id,
         action, entity_type, entity_id, detail],
        ensure_ascii=False, separators=(",", ":"),
    )  # fmt: skip


def _iso(moment: datetime) -> str:
    """The same text whether the database hands back an aware or a naive UTC datetime."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


def _hash(prev_hash: str, canonical: str) -> str:
    return hashlib.sha256((prev_hash + canonical).encode("utf-8")).hexdigest()


def _clean_detail(detail: dict[str, Any] | None) -> str:
    clean: dict[str, Any] = {}
    for key, value in (detail or {}).items():
        if not isinstance(value, str | int | bool) and value is not None:
            raise AuditError(
                f"Audit detail '{key}' must be a short value, not {type(value).__name__}"
            )
        if isinstance(value, str) and len(value) > MAX_DETAIL_VALUE:
            raise AuditError(f"Audit detail '{key}' is too long; record an id, not text")
        clean[key] = value
    return json.dumps(clean, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def record(
    session: Session,
    *,
    action: str,
    now: datetime,
    actor_id: str = "",
    entity_type: str = "",
    entity_id: str = "",
    detail: dict[str, Any] | None = None,
) -> AuditEvent:
    """Add one event to the chain. Call it in the same transaction as the action it records,
    so the action and its audit entry commit or roll back together."""
    if not action:
        raise AuditError("An audit event needs an action")
    last = session.execute(
        select(AuditEvent.seq, AuditEvent.hash).order_by(AuditEvent.seq.desc()).limit(1)
    ).first()
    seq, prev_hash = (last[0] + 1, last[1]) if last else (1, GENESIS)
    detail_json = _clean_detail(detail)
    canonical = _canonical(seq, now, actor_id, action, entity_type, entity_id, detail_json)
    event = AuditEvent(
        seq=seq, occurred_at=now, actor_id=actor_id, action=action, entity_type=entity_type,
        entity_id=entity_id, detail=detail_json, prev_hash=prev_hash,
        hash=_hash(prev_hash, canonical),
    )  # fmt: skip
    session.add(event)
    session.flush()
    return event


@dataclass(frozen=True)
class ChainResult:
    ok: bool
    checked: int
    bad_seq: int | None = None
    reason: str = ""


def verify_chain(session: Session) -> ChainResult:
    """Walk the chain from the start. Reports the first event that does not fit."""
    expected_seq, prev_hash, checked = 1, GENESIS, 0
    for event in session.scalars(select(AuditEvent).order_by(AuditEvent.seq)):
        if event.seq != expected_seq:
            return ChainResult(False, checked, event.seq, "an event is missing or out of order")
        if event.prev_hash != prev_hash:
            return ChainResult(
                False, checked, event.seq, "the link to the previous event is broken"
            )
        canonical = _canonical(
            event.seq, event.occurred_at, event.actor_id, event.action, event.entity_type,
            event.entity_id, event.detail,
        )  # fmt: skip
        if event.hash != _hash(prev_hash, canonical):
            return ChainResult(False, checked, event.seq, "the event was changed")
        prev_hash, expected_seq, checked = event.hash, expected_seq + 1, checked + 1
    return ChainResult(True, checked)


def count(session: Session) -> int:
    return int(session.scalar(text("select count(*) from core_audit_event")) or 0)
