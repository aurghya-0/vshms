"""Hash-chained audit log (PLAN.md section 6, task A4).

Every important action (sign-in, a stock adjustment, a module switch, a read of a sensitive
register) adds one ``AuditEvent``. Each event stores the SHA-256 of the previous event's hash
plus its own canonical JSON, so changing, deleting, inserting or reordering any past event
breaks the chain and ``verify_chain`` finds it. The table is append-only in the ORM; the chain
is what catches edits made behind the ORM's back (a direct SQL change, or a restored file).

Privacy: ``detail`` holds identifiers and short codes only, never names, mobile numbers or
diagnoses (CLAUDE.md). ``record`` refuses anything that is not a short scalar.

Chains: one per database, named by a random id kept in ``core_audit_chain`` (never synced).
Events pulled from the hospital's other computers keep their own chain, so every computer's
log can be checked on any computer (docs/SYNC.md, part 6). ``seq`` counts within a chain.

Concurrency: SQLite allows a single writer; on PostgreSQL the unique (chain, seq) makes a racing
writer fail rather than fork the chain, and the caller retries.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, Integer, String, UniqueConstraint, select, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from vshms.core.append_only import append_only
from vshms.core.clock import INDIA
from vshms.core.sync_base import SyncBase
from vshms.db import Base

GENESIS = "0" * 64
MAX_DETAIL_VALUE = 200


class AuditError(Exception):
    """An event was refused (for example, detail that could carry personal data)."""


@append_only
class AuditEvent(SyncBase, Base):
    __tablename__ = "core_audit_event"
    __table_args__ = (UniqueConstraint("chain", "seq", name="uq_core_audit_event_chain_seq"),)

    chain: Mapped[str] = mapped_column(String(40), default="", server_default="")
    seq: Mapped[int] = mapped_column(Integer)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[str] = mapped_column(String(36), default="")
    action: Mapped[str] = mapped_column(String(48), index=True)  # e.g. "login.failed"
    entity_type: Mapped[str] = mapped_column(String(32), default="")
    entity_id: Mapped[str] = mapped_column(String(36), default="")
    detail: Mapped[str] = mapped_column(String(1000), default="{}")  # canonical JSON
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class AuditChain(Base):
    """This database's own chain id. One row; local, not synced."""

    __tablename__ = "core_audit_chain"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chain: Mapped[str] = mapped_column(String(40))


def own_chain(session: Session) -> str:
    found = session.get(AuditChain, 1)
    if found is None:
        found = AuditChain(id=1, chain=uuid.uuid4().hex)
        session.add(found)
        session.flush()
    return found.chain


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


def _readings(stored: datetime) -> list[datetime]:
    """The moments a stored time may stand for: as UTC, and (for an event recorded with an
    Indian-time clock before times were kept in UTC) as Indian wall-clock time."""
    if stored.tzinfo is not None:
        return [stored]
    return [stored.replace(tzinfo=UTC), stored.replace(tzinfo=INDIA)]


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
    chain = own_chain(session)
    last = session.execute(
        select(AuditEvent.seq, AuditEvent.hash)
        .where(AuditEvent.chain == chain)
        .order_by(AuditEvent.seq.desc())
        .limit(1)
    ).first()
    seq, prev_hash = (last[0] + 1, last[1]) if last else (1, GENESIS)
    # Kept in UTC: SQLite stores a timestamp's wall-clock time without its zone and reads it
    # back as UTC, so any other zone would no longer match the hash.
    if now.tzinfo is not None:
        now = now.astimezone(UTC)
    detail_json = _clean_detail(detail)
    canonical = _canonical(seq, now, actor_id, action, entity_type, entity_id, detail_json)
    event = AuditEvent(
        chain=chain, seq=seq, occurred_at=now, actor_id=actor_id, action=action,
        entity_type=entity_type,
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
    """Walk every chain (this computer's and those pulled from others) from the start. Reports
    the first event that does not fit."""
    names = session.scalars(select(AuditEvent.chain).distinct().order_by(AuditEvent.chain))
    checked = 0
    chains = list(names)
    for chain in chains:
        result = _verify_one(session, chain)
        checked += result.checked
        if not result.ok:
            return ChainResult(False, checked, result.bad_seq, result.reason)
    return ChainResult(True, checked)


def _verify_one(session: Session, chain: str) -> ChainResult:
    expected_seq, prev_hash, checked = 1, GENESIS, 0
    events = select(AuditEvent).where(AuditEvent.chain == chain).order_by(AuditEvent.seq)
    for event in session.scalars(events):
        if event.seq != expected_seq:
            return ChainResult(False, checked, event.seq, "an event is missing or out of order")
        if event.prev_hash != prev_hash:
            return ChainResult(
                False, checked, event.seq, "the link to the previous event is broken"
            )
        if not any(event.hash == _hash(prev_hash, _canonical(
            event.seq, moment, event.actor_id, event.action, event.entity_type,
            event.entity_id, event.detail,
        )) for moment in _readings(event.occurred_at)):  # fmt: skip
            return ChainResult(False, checked, event.seq, "the event was changed")
        prev_hash, expected_seq, checked = event.hash, expected_seq + 1, checked + 1
    return ChainResult(True, checked)


def count(session: Session) -> int:
    return int(session.scalar(text("select count(*) from core_audit_event")) or 0)
