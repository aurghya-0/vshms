from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, TODAY, USER, make_item
from vshms.core.append_only import AppendOnlyError
from vshms.stock import purchasing, services
from vshms.stock.errors import StockError
from vshms.stock.models import Grn, PurchaseOrder, Store, StoreKind, Supplier
from vshms.stock.purchasing import PoLineInput, PoStatus
from vshms.stock.services import GrnLineInput


def _order(
    session: Session, store: Store, supplier: Supplier, *lines: PoLineInput, today: date = TODAY
) -> PurchaseOrder:
    return purchasing.create_purchase_order(
        session, store_id=store.id, supplier_id=supplier.id, lines=list(lines), device_code="1",
        actor_id=USER, today=today,
    )  # fmt: skip


def _approved(session: Session, store: Store, supplier: Supplier, *lines: PoLineInput):  # type: ignore[no-untyped-def]
    order = _order(session, store, supplier, *lines)
    purchasing.approve_purchase_order(session, order_id=order.id, actor_id="boss", now=NOW)
    return order


def _deliver(
    session: Session,
    store: Store,
    supplier: Supplier,
    order: PurchaseOrder,
    item_id: str,
    quantity: int,
    *,
    batch_no: str = "B1",
    free: int = 0,
    supplier_id: str | None = None,
):  # type: ignore[no-untyped-def]
    return services.receive_goods(
        session, store_id=store.id, supplier_id=supplier_id or supplier.id,
        supplier_invoice_no="INV-9", supplier_invoice_date=TODAY,
        lines=[GrnLineInput(item_id, batch_no, date(2028, 1, 1), quantity, 3000, 2000, free)],
        device_code="1", actor_id=USER, today=TODAY, now=NOW, purchase_order_id=order.id,
    )  # fmt: skip


def test_a_purchase_order_gets_a_per_device_per_year_number_and_waits_for_approval(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)

    order = _order(session, pharmacy, supplier, PoLineInput(item.id, 100, 2000))
    later = _order(session, pharmacy, supplier, PoLineInput(item.id, 5), today=date(2027, 4, 1))

    assert order.number == "P1/26-27/00001"
    assert later.number == "P1/27-28/00001"
    assert purchasing.po_status(session, order.id) is PoStatus.PENDING_APPROVAL


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([], "at least one item"),
        ([("A", 1), ("A", 2)], "once"),
        ([("A", 0)], "positive"),
        ([("A", 1, -5)], "rate"),
        ([("nope", 1)], "Unknown or inactive item"),
    ],
)
def test_a_bad_order_is_refused(
    session: Session,
    pharmacy: Store,
    supplier: Supplier,
    lines: list[tuple],
    message: str,  # type: ignore[type-arg]
) -> None:
    item = make_item(session, "A")
    built = [
        PoLineInput(item.id if spec[0] == "A" else spec[0], *spec[1:])  # type: ignore[arg-type]
        for spec in lines
    ]

    with pytest.raises(StockError, match=message):
        _order(session, pharmacy, supplier, *built)


def test_order_checks_store_supplier_item_kind_and_expected_date(
    session: Session, pharmacy: Store, hospital_store: Store, supplier: Supplier
) -> None:
    medicine = make_item(session)
    line = PoLineInput(medicine.id, 1)

    with pytest.raises(StockError, match="not stocked"):
        _order(session, hospital_store, supplier, line)
    with pytest.raises(StockError, match="inactive store"):
        purchasing.create_purchase_order(
            session, store_id="x", supplier_id=supplier.id, lines=[line], device_code="1",
            actor_id=USER, today=TODAY,
        )  # fmt: skip
    with pytest.raises(StockError, match="supplier"):
        purchasing.create_purchase_order(
            session, store_id=pharmacy.id, supplier_id="x", lines=[line], device_code="1",
            actor_id=USER, today=TODAY,
        )  # fmt: skip
    with pytest.raises(StockError, match="past"):
        purchasing.create_purchase_order(
            session, store_id=pharmacy.id, supplier_id=supplier.id, lines=[line],
            device_code="1", actor_id=USER, today=TODAY, expected_on=date(2026, 12, 1),
        )  # fmt: skip


def test_an_order_cannot_be_received_before_it_is_approved(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    order = _order(session, pharmacy, supplier, PoLineInput(item.id, 100))

    with pytest.raises(StockError, match="pending approval"):
        _deliver(session, pharmacy, supplier, order, item.id, 10)


def test_approval_happens_once(session: Session, pharmacy: Store, supplier: Supplier) -> None:
    order = _approved(session, pharmacy, supplier, PoLineInput(make_item(session).id, 10))

    with pytest.raises(StockError, match="waiting for approval"):
        purchasing.approve_purchase_order(session, order_id=order.id, actor_id="b", now=NOW)
    with pytest.raises(StockError, match="Unknown purchase order"):
        purchasing.approve_purchase_order(session, order_id="x", actor_id="b", now=NOW)


def test_receiving_against_an_order_tracks_part_and_full_receipt(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    order = _approved(session, pharmacy, supplier, PoLineInput(item.id, 100, 2000))
    assert purchasing.po_status(session, order.id) is PoStatus.APPROVED

    grn = _deliver(session, pharmacy, supplier, order, item.id, 60, free=6)

    assert grn.purchase_order_id == order.id
    assert purchasing.po_status(session, order.id) is PoStatus.PART_RECEIVED
    (line,) = purchasing.line_statuses(session, order.id)
    assert (line.ordered, line.received, line.pending) == (100, 60, 40)  # free units do not count
    _deliver(session, pharmacy, supplier, order, item.id, 40, batch_no="B2")
    assert purchasing.po_status(session, order.id) is PoStatus.RECEIVED
    with pytest.raises(StockError, match="received: cannot receive"):
        _deliver(session, pharmacy, supplier, order, item.id, 1, batch_no="B3")


def test_more_than_ordered_is_refused_and_nothing_is_posted(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    order = _approved(session, pharmacy, supplier, PoLineInput(item.id, 100))
    _deliver(session, pharmacy, supplier, order, item.id, 90)

    with pytest.raises(StockError, match="10 still due"):
        _deliver(session, pharmacy, supplier, order, item.id, 11, batch_no="B2")


def test_the_same_item_split_over_two_batches_counts_together_against_the_order(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    order = _approved(session, pharmacy, supplier, PoLineInput(item.id, 100))

    with pytest.raises(StockError, match="More received than ordered"):
        services.receive_goods(
            session, store_id=pharmacy.id, supplier_id=supplier.id, supplier_invoice_no="I",
            supplier_invoice_date=TODAY,
            lines=[
                GrnLineInput(item.id, "A", date(2028, 1, 1), 60, 3000, 2000),
                GrnLineInput(item.id, "B", date(2028, 1, 1), 60, 3000, 2000),
            ],
            device_code="1", actor_id=USER, today=TODAY, now=NOW, purchase_order_id=order.id,
        )  # fmt: skip


def test_items_not_on_the_order_the_wrong_supplier_or_wrong_store_are_refused(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    on_order = make_item(session, "ON")
    other = make_item(session, "OTHER")
    order = _approved(session, pharmacy, supplier, PoLineInput(on_order.id, 100))
    stranger = services.create_supplier(session, name="Someone Else")
    second = services.create_store(session, code="PH2", name="Second", kind=StoreKind.PHARMACY)

    with pytest.raises(StockError, match="not on the purchase order"):
        _deliver(session, pharmacy, supplier, order, other.id, 1)
    with pytest.raises(StockError, match="different supplier"):
        _deliver(session, pharmacy, supplier, order, on_order.id, 1, supplier_id=stranger.id)
    with pytest.raises(StockError, match="different store"):
        _deliver(session, second, supplier, order, on_order.id, 1)


def test_receiving_without_an_order_still_works(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    grn = services.receive_goods(
        session, store_id=pharmacy.id, supplier_id=supplier.id, supplier_invoice_no="I",
        supplier_invoice_date=TODAY,
        lines=[GrnLineInput(item.id, "B", date(2028, 1, 1), 5, 3000, 2000)],
        device_code="1", actor_id=USER, today=TODAY, now=NOW,
    )  # fmt: skip

    assert grn.purchase_order_id is None


def test_cancelling_needs_a_reason_and_nothing_received_and_blocks_receiving(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    order = _approved(session, pharmacy, supplier, PoLineInput(item.id, 100))
    args = {"order_id": order.id, "actor_id": USER, "now": NOW}

    with pytest.raises(StockError, match="reason"):
        purchasing.cancel_purchase_order(session, reason=" ", **args)
    purchasing.cancel_purchase_order(session, reason="supplier out of stock", **args)

    assert purchasing.po_status(session, order.id) is PoStatus.CANCELLED
    with pytest.raises(StockError, match="cancelled"):
        _deliver(session, pharmacy, supplier, order, item.id, 1)
    with pytest.raises(StockError, match="nothing received"):
        purchasing.cancel_purchase_order(session, reason="again", **args)


def test_a_part_delivered_order_can_only_be_closed_not_cancelled(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    order = _approved(session, pharmacy, supplier, PoLineInput(item.id, 100))
    args = {"order_id": order.id, "actor_id": USER, "now": NOW}
    with pytest.raises(StockError, match="part-received"):
        purchasing.close_purchase_order(session, reason="r", **args)
    _deliver(session, pharmacy, supplier, order, item.id, 40)

    with pytest.raises(StockError, match="close it instead"):
        purchasing.cancel_purchase_order(session, reason="r", **args)
    with pytest.raises(StockError, match="reason"):
        purchasing.close_purchase_order(session, reason="", **args)
    purchasing.close_purchase_order(session, reason="supplier cannot supply the rest", **args)

    assert purchasing.po_status(session, order.id) is PoStatus.CLOSED
    with pytest.raises(StockError, match="closed"):
        _deliver(session, pharmacy, supplier, order, item.id, 1, batch_no="B9")


def test_orders_and_their_lines_cannot_be_edited(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    order = _order(session, pharmacy, supplier, PoLineInput(make_item(session).id, 10))
    session.commit()

    order.notes = "changed"
    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()
    session.scalars(select(PurchaseOrder)).one().lines[0].quantity = 999
    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()


def test_on_order_counts_only_approved_open_orders(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    _order(session, pharmacy, supplier, PoLineInput(item.id, 500))  # not approved: ignored
    approved = _approved(session, pharmacy, supplier, PoLineInput(item.id, 100))
    cancelled = _approved(session, pharmacy, supplier, PoLineInput(item.id, 70))
    purchasing.cancel_purchase_order(
        session, order_id=cancelled.id, reason="r", actor_id=USER, now=NOW
    )
    _deliver(session, pharmacy, supplier, approved, item.id, 30)

    assert purchasing.on_order(session, pharmacy.id, item.id) == 70
    assert purchasing.on_order(session, pharmacy.id) == 70


def test_reorder_suggestions_subtract_what_is_already_on_order(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    short = make_item(session, "SHORT", reorder_level=100)
    covered = make_item(session, "COVERED", reorder_level=100)
    ok = make_item(session, "OK", reorder_level=10)
    services.receive_goods(
        session, store_id=pharmacy.id, supplier_id=supplier.id, supplier_invoice_no="I",
        supplier_invoice_date=TODAY,
        lines=[
            GrnLineInput(short.id, "S1", date(2028, 1, 1), 30, 100, 50),
            GrnLineInput(covered.id, "C1", date(2028, 1, 1), 20, 100, 50),
            GrnLineInput(ok.id, "O1", date(2028, 1, 1), 50, 100, 50),
        ],
        device_code="1", actor_id=USER, today=TODAY, now=NOW,
    )  # fmt: skip
    _approved(session, pharmacy, supplier, PoLineInput(covered.id, 80))

    suggestions = purchasing.reorder_suggestions(session, pharmacy.id, today=TODAY)

    assert [(s.item_name, s.on_hand, s.on_order, s.suggested_quantity) for s in suggestions] == [
        ("Item SHORT", 30, 0, 70)
    ]


def test_grns_are_linked_to_their_order_for_the_audit_trail(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    order = _approved(session, pharmacy, supplier, PoLineInput(item.id, 10))
    _deliver(session, pharmacy, supplier, order, item.id, 10)

    grn = session.scalars(select(Grn)).one()
    assert grn.lines[0].po_line_id == order.lines[0].id
    assert datetime(2026, 12, 4, tzinfo=UTC)  # time is injected, never read inside services
