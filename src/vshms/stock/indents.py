"""Indents: a ward or department asks a store for stock; the store approves and issues.

An indent and its lines are never edited. Its status comes from events (approved, rejected,
cancelled, closed) and from the stock issued against it: every issue is an ordinary FEFO
``ISSUE`` movement whose reference names the indent line, so a voided issue shows up as stock
still owed with no extra bookkeeping.
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.stock.errors import StockError
from vshms.stock.models import (
    Indent,
    IndentEvent,
    IndentLine,
    Item,
    MovementKind,
    OrderEventKind,
    StockMovement,
    Store,
)
from vshms.stock.numbers import indent_number
from vshms.stock.services import Allocation, draw_fefo


class IndentStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"  # nothing issued yet
    PART_ISSUED = "part_issued"
    ISSUED = "issued"  # every line fully issued
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    CLOSED = "closed"  # stopped early


@dataclass(frozen=True)
class IndentLineInput:
    item_id: str
    quantity: int  # base units


@dataclass(frozen=True)
class IndentLineStatus:
    line_id: str
    item_id: str
    requested: int
    issued: int

    @property
    def pending(self) -> int:
        return max(self.requested - self.issued, 0)


def _ref(line_id: str) -> str:
    return f"indent:{line_id}"


def create_indent(
    session: Session,
    *,
    store_id: str,
    department: str,
    lines: list[IndentLineInput],
    device_code: str,
    requested_by: str,
    today: date,
    notes: str = "",
) -> Indent:
    store = session.get(Store, store_id)
    if store is None or not store.active:
        raise StockError("Unknown or inactive store")
    if not department.strip():
        raise StockError("Say which department is asking")
    if not lines:
        raise StockError("An indent needs at least one item")
    if len({line.item_id for line in lines}) != len(lines):
        raise StockError("List each item once; add the quantities together")
    for line in lines:
        item = session.get(Item, line.item_id)
        if item is None or not item.active:
            raise StockError("Unknown or inactive item")
        if item.store_kind != store.kind:
            raise StockError(f"{item.name} is not stocked in a {store.kind} store")
        if line.quantity <= 0:
            raise StockError(f"{item.name}: quantity must be positive")
    indent = Indent(
        number=indent_number(session, device_code, today),
        store_id=store_id,
        department=department.strip(),
        requested_by=requested_by,
        requested_on=today,
        notes=notes.strip(),
    )
    session.add(indent)
    session.flush()
    for line in lines:
        session.add(IndentLine(indent_id=indent.id, item_id=line.item_id, quantity=line.quantity))
    session.flush()
    return indent


def _get_indent(session: Session, indent_id: str) -> Indent:
    indent = session.get(Indent, indent_id)
    if indent is None:
        raise StockError("Unknown indent")
    return indent


def line_statuses(session: Session, indent_id: str) -> list[IndentLineStatus]:
    lines = session.scalars(
        select(IndentLine)
        .where(IndentLine.indent_id == indent_id)
        .order_by(IndentLine.created_at, IndentLine.id)
    ).all()
    statuses = []
    for line in lines:
        net = session.scalar(
            select(func.coalesce(func.sum(StockMovement.quantity), 0)).where(
                StockMovement.reference == _ref(line.id)
            )
        )
        statuses.append(IndentLineStatus(line.id, line.item_id, line.quantity, -int(net or 0)))
    return statuses


def indent_status(session: Session, indent_id: str) -> IndentStatus:
    _get_indent(session, indent_id)
    events = set(
        session.scalars(select(IndentEvent.kind).where(IndentEvent.indent_id == indent_id))
    )
    for kind, status in (
        (OrderEventKind.REJECTED, IndentStatus.REJECTED),
        (OrderEventKind.CANCELLED, IndentStatus.CANCELLED),
        (OrderEventKind.CLOSED, IndentStatus.CLOSED),
    ):
        if kind in events:
            return status
    statuses = line_statuses(session, indent_id)
    if OrderEventKind.APPROVED not in events:
        return IndentStatus.PENDING_APPROVAL
    if all(s.pending == 0 for s in statuses):
        return IndentStatus.ISSUED
    if any(s.issued > 0 for s in statuses):
        return IndentStatus.PART_ISSUED
    return IndentStatus.APPROVED


def _event(
    session: Session,
    indent_id: str,
    kind: OrderEventKind,
    actor_id: str,
    now: datetime,
    reason: str,
) -> IndentEvent:
    event = IndentEvent(
        indent_id=indent_id, kind=kind, actor_id=actor_id, occurred_at=now, reason=reason.strip()
    )
    session.add(event)
    session.flush()
    return event


def approve_indent(
    session: Session, *, indent_id: str, actor_id: str, now: datetime
) -> IndentEvent:
    if indent_status(session, indent_id) is not IndentStatus.PENDING_APPROVAL:
        raise StockError("Only an indent waiting for approval can be approved")
    return _event(session, indent_id, OrderEventKind.APPROVED, actor_id, now, "")


def reject_indent(
    session: Session, *, indent_id: str, reason: str, actor_id: str, now: datetime
) -> IndentEvent:
    """The store refuses the request. A reason is required so the ward knows why."""
    if not reason.strip():
        raise StockError("A reason is required to reject an indent")
    if indent_status(session, indent_id) is not IndentStatus.PENDING_APPROVAL:
        raise StockError("Only an indent waiting for approval can be rejected")
    return _event(session, indent_id, OrderEventKind.REJECTED, actor_id, now, reason)


def cancel_indent(
    session: Session, *, indent_id: str, reason: str, actor_id: str, now: datetime
) -> IndentEvent:
    """The department withdraws a request before anything was issued."""
    if not reason.strip():
        raise StockError("A reason is required to cancel an indent")
    allowed = {IndentStatus.PENDING_APPROVAL, IndentStatus.APPROVED}
    if indent_status(session, indent_id) not in allowed:
        raise StockError("Only an indent with nothing issued can be cancelled; close it instead")
    return _event(session, indent_id, OrderEventKind.CANCELLED, actor_id, now, reason)


def close_indent(
    session: Session, *, indent_id: str, reason: str, actor_id: str, now: datetime
) -> IndentEvent:
    """Stop owing the rest of a part-issued indent."""
    if not reason.strip():
        raise StockError("A reason is required to close an indent")
    if indent_status(session, indent_id) is not IndentStatus.PART_ISSUED:
        raise StockError("Only a part-issued indent can be closed")
    return _event(session, indent_id, OrderEventKind.CLOSED, actor_id, now, reason)


def issue_against_indent(
    session: Session,
    *,
    indent_id: str,
    quantities: dict[str, int],
    issuer_id: str,
    today: date,
    now: datetime,
) -> dict[str, list[Allocation]]:
    """Issue stock for an approved indent, FEFO. ``quantities`` maps item id to units to issue.

    Nothing may exceed what the indent still needs. If the store cannot cover one line the whole
    call raises ``InsufficientStock``; the caller rolls back and may issue a smaller quantity.
    """
    indent = _get_indent(session, indent_id)
    status = indent_status(session, indent_id)
    if status not in {IndentStatus.APPROVED, IndentStatus.PART_ISSUED}:
        raise StockError(
            f"Indent {indent.number} is {status.value.replace('_', ' ')}: nothing can be issued"
        )
    if not quantities:
        raise StockError("Nothing to issue")
    # Lock the lines so two issuers cannot both fill the same need (PostgreSQL; SQLite has one
    # writer at a time).
    session.execute(
        select(IndentLine.id).where(IndentLine.indent_id == indent_id).with_for_update()
    )
    pending = {s.item_id: s for s in line_statuses(session, indent_id)}
    for item_id, quantity in quantities.items():
        if item_id not in pending:
            raise StockError("That item is not on the indent")
        if quantity <= 0:
            raise StockError("Quantity must be positive")
        if quantity > pending[item_id].pending:
            raise StockError(f"Only {pending[item_id].pending} still needed on the indent")
    issued: dict[str, list[Allocation]] = {}
    for item_id, quantity in quantities.items():
        issued[item_id] = draw_fefo(
            session,
            store_id=indent.store_id,
            item_id=item_id,
            quantity=quantity,
            kind=MovementKind.ISSUE,
            actor_id=issuer_id,
            today=today,
            now=now,
            reference=_ref(pending[item_id].line_id),
            reason=f"Indent {indent.number} to {indent.department}"[:200],
        )
    return issued


def list_indents(
    session: Session, *, store_id: str | None = None, limit: int = 200
) -> list[tuple[Indent, IndentStatus]]:
    """Newest first, each with its derived status."""
    query = select(Indent).order_by(Indent.created_at.desc(), Indent.id.desc())
    if store_id is not None:
        query = query.where(Indent.store_id == store_id)
    return [(i, indent_status(session, i.id)) for i in session.scalars(query.limit(limit))]
