"""Purchase orders: raise, approve, cancel, close, and receive goods against them.

A purchase order and its lines are never edited (CLAUDE.md rule 2). Its status is worked out from
its events (approved, cancelled, closed) and from the goods received notes posted against it,
so a change of mind is a new event or a new order, and offline devices cannot disagree.
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.stock.errors import StockError
from vshms.stock.models import (
    GrnLine,
    Item,
    OrderEventKind,
    PurchaseOrder,
    PurchaseOrderEvent,
    PurchaseOrderLine,
    Store,
    Supplier,
)
from vshms.stock.numbers import po_number
from vshms.stock.queries import on_hand


class PoStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"  # open, nothing received yet
    PART_RECEIVED = "part_received"
    RECEIVED = "received"  # every line fully received
    CLOSED = "closed"  # stopped early; the rest will not come
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class PoLineInput:
    item_id: str
    quantity: int  # base units
    rate_paise: int = 0  # expected price per pack, before GST


@dataclass(frozen=True)
class PoLineStatus:
    line_id: str
    item_id: str
    ordered: int
    received: int

    @property
    def pending(self) -> int:
        return max(self.ordered - self.received, 0)


@dataclass(frozen=True)
class Suggestion:
    item_id: str
    item_name: str
    on_hand: int
    on_order: int
    reorder_level: int
    suggested_quantity: int  # enough to bring stock plus orders back up to the reorder level


def create_purchase_order(
    session: Session,
    *,
    store_id: str,
    supplier_id: str,
    lines: list[PoLineInput],
    device_code: str,
    actor_id: str,
    today: date,
    expected_on: date | None = None,
    notes: str = "",
) -> PurchaseOrder:
    store = session.get(Store, store_id)
    if store is None or not store.active:
        raise StockError("Unknown or inactive store")
    supplier = session.get(Supplier, supplier_id)
    if supplier is None or not supplier.active:
        raise StockError("Unknown or inactive supplier")
    if not lines:
        raise StockError("An order needs at least one item")
    if len({line.item_id for line in lines}) != len(lines):
        raise StockError("List each item once; add the quantities together")
    if expected_on is not None and expected_on < today:
        raise StockError("The expected delivery date is in the past")
    for line in lines:
        item = session.get(Item, line.item_id)
        if item is None or not item.active:
            raise StockError("Unknown or inactive item")
        if item.store_kind != store.kind:
            raise StockError(f"{item.name} is not stocked in a {store.kind} store")
        if line.quantity <= 0:
            raise StockError(f"{item.name}: quantity must be positive")
        if line.rate_paise < 0:
            raise StockError(f"{item.name}: the rate cannot be negative")
    order = PurchaseOrder(
        number=po_number(session, device_code, today),
        store_id=store_id,
        supplier_id=supplier_id,
        ordered_on=today,
        expected_on=expected_on,
        created_by=actor_id,
        notes=notes.strip(),
    )
    session.add(order)
    session.flush()
    for line in lines:
        session.add(
            PurchaseOrderLine(
                order_id=order.id,
                item_id=line.item_id,
                quantity=line.quantity,
                rate_paise=line.rate_paise,
            )
        )
    session.flush()
    return order


def _get_order(session: Session, order_id: str) -> PurchaseOrder:
    order = session.get(PurchaseOrder, order_id)
    if order is None:
        raise StockError("Unknown purchase order")
    return order


def _events(session: Session, order_id: str) -> set[OrderEventKind]:
    return set(
        session.scalars(
            select(PurchaseOrderEvent.kind).where(PurchaseOrderEvent.order_id == order_id)
        )
    )


def line_statuses(session: Session, order_id: str) -> list[PoLineStatus]:
    received = {
        po_line_id: int(total)
        for po_line_id, total in session.execute(
            select(GrnLine.po_line_id, func.sum(GrnLine.quantity))
            .join(PurchaseOrderLine, PurchaseOrderLine.id == GrnLine.po_line_id)
            .where(PurchaseOrderLine.order_id == order_id)
            .group_by(GrnLine.po_line_id)
        )
    }
    lines = session.scalars(
        select(PurchaseOrderLine)
        .where(PurchaseOrderLine.order_id == order_id)
        .order_by(PurchaseOrderLine.created_at, PurchaseOrderLine.id)
    )
    return [
        PoLineStatus(line.id, line.item_id, line.quantity, received.get(line.id, 0))
        for line in lines
    ]


def po_status(session: Session, order_id: str) -> PoStatus:
    _get_order(session, order_id)
    events = _events(session, order_id)
    if OrderEventKind.CANCELLED in events:
        return PoStatus.CANCELLED
    if OrderEventKind.CLOSED in events:
        return PoStatus.CLOSED
    if OrderEventKind.APPROVED not in events:
        return PoStatus.PENDING_APPROVAL
    statuses = line_statuses(session, order_id)
    if all(s.pending == 0 for s in statuses):
        return PoStatus.RECEIVED
    if any(s.received > 0 for s in statuses):
        return PoStatus.PART_RECEIVED
    return PoStatus.APPROVED


def _event(
    session: Session, order_id: str, kind: OrderEventKind, actor_id: str, now: datetime, reason: str
) -> PurchaseOrderEvent:
    event = PurchaseOrderEvent(
        order_id=order_id, kind=kind, actor_id=actor_id, occurred_at=now, reason=reason.strip()
    )
    session.add(event)
    session.flush()
    return event


def approve_purchase_order(
    session: Session, *, order_id: str, actor_id: str, now: datetime
) -> PurchaseOrderEvent:
    if po_status(session, order_id) is not PoStatus.PENDING_APPROVAL:
        raise StockError("Only an order waiting for approval can be approved")
    return _event(session, order_id, OrderEventKind.APPROVED, actor_id, now, "")


def cancel_purchase_order(
    session: Session, *, order_id: str, reason: str, actor_id: str, now: datetime
) -> PurchaseOrderEvent:
    """Withdraw an order before anything arrives. After a partial delivery, close it instead."""
    if not reason.strip():
        raise StockError("A reason is required to cancel an order")
    if po_status(session, order_id) not in {PoStatus.PENDING_APPROVAL, PoStatus.APPROVED}:
        raise StockError("Only an order with nothing received can be cancelled; close it instead")
    return _event(session, order_id, OrderEventKind.CANCELLED, actor_id, now, reason)


def close_purchase_order(
    session: Session, *, order_id: str, reason: str, actor_id: str, now: datetime
) -> PurchaseOrderEvent:
    """Stop waiting for the rest of a part-delivered order."""
    if not reason.strip():
        raise StockError("A reason is required to close an order")
    if po_status(session, order_id) is not PoStatus.PART_RECEIVED:
        raise StockError("Only a part-received order can be closed")
    return _event(session, order_id, OrderEventKind.CLOSED, actor_id, now, reason)


def check_receipt(
    session: Session,
    *,
    order_id: str,
    store_id: str,
    supplier_id: str,
    paid_by_item: dict[str, int],
) -> dict[str, PurchaseOrderLine]:
    """Check a delivery against its order; returns the order line for each delivered item."""
    order = _get_order(session, order_id)
    status = po_status(session, order_id)
    if status not in {PoStatus.APPROVED, PoStatus.PART_RECEIVED}:
        raise StockError(
            f"Order {order.number} is {status.value.replace('_', ' ')}: cannot receive"
        )
    if order.store_id != store_id:
        raise StockError(f"Order {order.number} is for a different store")
    if order.supplier_id != supplier_id:
        raise StockError(f"Order {order.number} is with a different supplier")
    # Lock the lines so two deliveries cannot both use up the same balance (PostgreSQL).
    session.execute(
        select(PurchaseOrderLine.id).where(PurchaseOrderLine.order_id == order_id).with_for_update()
    )
    by_item = {line.item_id: line for line in order.lines}
    received = {s.line_id: s.received for s in line_statuses(session, order_id)}
    for item_id, quantity in paid_by_item.items():
        line = by_item.get(item_id)
        if line is None:
            raise StockError("That item is not on the purchase order")
        if received[line.id] + quantity > line.quantity:
            raise StockError(
                f"More received than ordered ({line.quantity - received[line.id]} still due)"
            )
    return by_item


def on_order(session: Session, store_id: str, item_id: str | None = None) -> int:
    """Units still to arrive on approved, open orders for the store."""
    orders = session.scalars(
        select(PurchaseOrder.id).where(PurchaseOrder.store_id == store_id)
    ).all()
    total = 0
    for order_id in orders:
        if po_status(session, order_id) not in {PoStatus.APPROVED, PoStatus.PART_RECEIVED}:
            continue
        total += sum(
            s.pending for s in line_statuses(session, order_id) if item_id in (None, s.item_id)
        )
    return total


def reorder_suggestions(session: Session, store_id: str, *, today: date) -> list[Suggestion]:
    """Items to order: usable stock plus open orders at or under the reorder level.

    The suggestion brings stock plus orders back up to the reorder level and nothing more; the
    buyer decides the real quantity (pack sizes, discounts, lead time).
    """
    from vshms.stock.queries import reorder_report

    suggestions = []
    for row in reorder_report(session, store_id, today=today):
        ordered = on_order(session, store_id, row.item_id)
        gap = row.reorder_level - row.on_hand - ordered
        if gap > 0:
            suggestions.append(
                Suggestion(
                    row.item_id,
                    row.item_name,
                    on_hand(session, store_id, row.item_id),
                    ordered,
                    row.reorder_level,
                    gap,
                )
            )
    return suggestions


def list_orders(
    session: Session, *, store_id: str | None = None, limit: int = 200
) -> list[tuple[PurchaseOrder, PoStatus]]:
    """Newest first, each with its derived status."""
    query = select(PurchaseOrder).order_by(PurchaseOrder.created_at.desc(), PurchaseOrder.id.desc())
    if store_id is not None:
        query = query.where(PurchaseOrder.store_id == store_id)
    return [(o, po_status(session, o.id)) for o in session.scalars(query.limit(limit))]
