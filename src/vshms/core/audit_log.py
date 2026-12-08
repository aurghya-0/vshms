"""Reading the audit log for the viewer (Settings → Audit log): who did what and when, filtered
by day, person and area, a page at a time. Reading only; the log itself is vshms.core.audit.

Event details hold ids and short codes only (never names or diagnoses), so the viewer shows them
as they are. The person is the staff member's name from the user list.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from vshms.core.accounts import User
from vshms.core.audit import AuditEvent
from vshms.core.clock import INDIA

PAGE = 100  # events on one page
EXPORT_LIMIT = 20_000  # events in one CSV download


@dataclass(frozen=True)
class Entry:
    event: AuditEvent
    who: str
    what: str  # the action in words: "invoice.created" -> "Invoice created"
    detail: str  # "number: R1/26-27/00012 · reason: ..."

    @property
    def when(self) -> datetime:
        return self.event.occurred_at.astimezone(INDIA)


@dataclass(frozen=True)
class Found:
    entries: list[Entry]
    total: int
    page: int

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // PAGE))


def in_words(action: str) -> str:
    words = action.replace(".", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def detail_text(raw: str) -> str:
    try:
        values = json.loads(raw or "{}")
    except ValueError:
        return raw
    if not isinstance(values, dict):
        return raw
    return " · ".join(f"{key.replace('_', ' ')}: {value}" for key, value in values.items())


def areas(session: Session) -> list[str]:
    """The parts of the system the log has events for: the action's first word."""
    actions = session.scalars(select(AuditEvent.action).distinct()).all()
    return sorted({a.split(".", 1)[0] for a in actions if a})


def people(session: Session) -> list[User]:
    return list(session.scalars(select(User).order_by(User.full_name)))


def _query(since: date | None, until: date | None, actor_id: str, area: str) -> Select[AuditEvent]:
    query = select(AuditEvent)
    if since is not None:
        query = query.where(AuditEvent.occurred_at >= datetime.combine(since, time(), INDIA))
    if until is not None:
        end = datetime.combine(until + timedelta(days=1), time(), INDIA)
        query = query.where(AuditEvent.occurred_at < end)
    if actor_id == "system":
        query = query.where(AuditEvent.actor_id == "")
    elif actor_id:
        query = query.where(AuditEvent.actor_id == actor_id)
    if area:
        query = query.where((AuditEvent.action == area) | AuditEvent.action.startswith(f"{area}."))
    return query


def search(
    session: Session, *, since: date | None = None, until: date | None = None,
    actor_id: str = "", area: str = "", page: int = 1, limit: int = PAGE,
) -> Found:  # fmt: skip
    """Matching events, newest first, one page of them."""
    query = _query(since, until, actor_id, area)
    total = int(session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    page = max(1, page)
    events = session.scalars(
        query.order_by(AuditEvent.occurred_at.desc(), AuditEvent.seq.desc())
        .offset((page - 1) * limit).limit(limit)
    ).all()  # fmt: skip
    names = {u.id: u.full_name for u in people(session)}
    entries = [
        Entry(e, names.get(e.actor_id, e.actor_id[:8]) if e.actor_id else "System",
              in_words(e.action), detail_text(e.detail))
        for e in events
    ]  # fmt: skip
    return Found(entries, total, page)
