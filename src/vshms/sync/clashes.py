"""Changes set aside because a row here already holds the same code (docs/SYNC.md, "Known gaps").

Two computers that are apart can each make, say, a department with code GEN. The second to
arrive is set aside (``sync_parked``, reason ``clash``) and retried at every pull. This module
finds those real clashes (a set-aside change can also be waiting for a row it points at, which
sorts itself out) and lets an administrator give the row made here a new code. The rename is an
ordinary edit through the ORM, so it reaches the other computers too; then the set-aside change
fits and is applied.

Only codes nothing else depends on may be renamed here. Usernames and role codes are used to
sign in and to grant access, so a clash in those is listed but not renamed: online, the relay
already keeps usernames unique, and roles come from one computer only.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Table, UniqueConstraint, select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.hlc import HybridClock
from vshms.sync import device
from vshms.sync.inbox import CannotApply, Parked, decode_snapshot, retry_parked, synced_models

# table -> (the code column that may be renamed here, what the rows are called)
RENAMEABLE: dict[str, tuple[str, str]] = {
    "master_department": ("code", "Department"),
    "billing_service_rate": ("code", "Service"),
    "stock_item": ("code", "Stock item"),
    "stock_store": ("code", "Store"),
}
LISTED_ONLY: dict[str, str] = {
    "core_user": "Staff member",
    "core_role": "Role",
}


class ClashError(Exception):
    """A rename that can't be done, in words for the administrator."""


@dataclass(frozen=True)
class Clash:
    parked_id: int
    table: str
    kind: str  # what the rows are called, in English (translated on the page)
    field: str
    value: str
    theirs_name: str
    ours_id: str
    ours_name: str
    can_rename: bool


def _unique_sets(table: Table) -> list[tuple[str, ...]]:
    found = [tuple(c.name for c in u.columns) for u in table.constraints
             if isinstance(u, UniqueConstraint)]  # fmt: skip
    found += [(c.name,) for c in table.columns if c.unique]
    found += [tuple(c.name for c in i.columns) for i in table.indexes if i.unique]
    return list(dict.fromkeys(found))


def _label(row: Any) -> str:
    for name in ("name", "full_name", "username"):
        value = getattr(row, name, None)
        if value:
            return str(value)
    return ""


def _find(session: Session, parked: Parked) -> Clash | None:
    known = synced_models().get(parked.table_name)
    if known is None:
        return None
    table, model = known
    try:
        theirs = decode_snapshot(table, parked.snapshot)
    except CannotApply:
        return None
    for columns in _unique_sets(table):
        if not all(c in theirs for c in columns):
            continue
        ours = session.scalars(
            select(model).where(
                *(table.c[c] == theirs[c] for c in columns), table.c.id != parked.row_id
            )
        ).first()
        if ours is None:
            continue
        field = columns[-1]
        renameable = RENAMEABLE.get(table.name)
        kind = renameable[1] if renameable else LISTED_ONLY.get(table.name, table.name)
        return Clash(
            parked_id=parked.id, table=table.name, kind=kind, field=field,
            value=str(theirs[field]), theirs_name=str(theirs.get("name") or
                                                     theirs.get("full_name") or ""),
            ours_id=ours.id, ours_name=_label(ours),
            can_rename=renameable is not None and renameable[0] == field and len(columns) == 1,
        )  # fmt: skip
    return None


def clashes(session: Session) -> list[Clash]:
    """Set-aside changes whose code (or other unique value) is already used by a row here."""
    parked = session.scalars(
        select(Parked).where(Parked.reason == "clash").order_by(Parked.id)
    ).all()
    return [found for p in parked if (found := _find(session, p)) is not None]


def rename_ours(
    session: Session, *, parked_id: int, new_code: str, clock: HybridClock, actor_id: str,
    now: datetime,
) -> bool:  # fmt: skip
    """Give the row made here a new code, then retry what was set aside. Returns whether the
    other computer's row now fits. Does not commit."""
    parked = session.get(Parked, parked_id)
    found = _find(session, parked) if parked is not None else None
    if found is None or not found.can_rename:
        raise ClashError("This clash is already sorted out, or its code can't be changed here")
    table, model = synced_models()[found.table]
    code = new_code.strip().upper()
    limit = getattr(table.c[found.field].type, "length", None) or 24
    if not code or len(code) > limit or any(ch.isspace() for ch in code):
        raise ClashError(f"Type a new code of up to {limit} letters or digits, without spaces")
    if code == found.value:
        raise ClashError("Type a different code")
    taken = session.scalars(select(model.id).where(table.c[found.field] == code)).first()
    if taken is not None:
        raise ClashError(f"The code {code} is already used here")
    ours = session.get(model, found.ours_id)
    if ours is None:
        raise ClashError("This clash is already sorted out, or its code can't be changed here")
    setattr(ours, found.field, code)
    session.flush()
    audit.record(session, action="sync.clash_renamed", now=now, actor_id=actor_id,
                 entity_type=found.table, entity_id=found.ours_id,
                 detail={"from": found.value, "to": code})  # fmt: skip
    enrolment = device.current(session)
    my_site = enrolment.site_code if enrolment is not None else ""
    retry_parked(session, my_site, clock)
    session.flush()
    return session.get(Parked, parked_id) is None
