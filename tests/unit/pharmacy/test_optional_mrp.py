"""MRP is optional per batch (owner's decision, 06-12-2026): an unpriced batch is dispensed with
no amount, a sale keeps the MRP it was sold at, and an MRP can be set or corrected later
(synthetic data only)."""

from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, TODAY, USER, make_item, receive
from vshms.core.audit import AuditEvent
from vshms.pharmacy import services as ph
from vshms.pharmacy.services import DispenseRequest
from vshms.stock import services
from vshms.stock.models import MovementKind, StockMovement, Store, Supplier
from vshms.stock.services import StockError


def sell(session: Session, store: Store, *requests: DispenseRequest, **kwargs):  # type: ignore[no-untyped-def]
    return ph.dispense(
        session, store_id=store.id, requests=list(requests), pharmacist_id=USER, today=TODAY,
        now=NOW, may_dispense_scheduled=True, **kwargs,
    )  # fmt: skip


def set_mrp(session: Session, batch_id: str, mrp_paise: int, reason: str = "") -> bool:
    return services.set_batch_mrp(
        session, batch_id=batch_id, mrp_paise=mrp_paise, reason=reason, actor_id=USER, now=NOW
    )


def test_an_unpriced_batch_is_dispensed_with_no_amount(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=20, mrp_paise=0)

    sale = sell(session, pharmacy, DispenseRequest(item.id, 4))

    line = sale.lines[0]
    assert (line.quantity, line.amount_paise, line.priced) == (4, 0, False)
    assert line.gst_rate_bp is None and not sale.priced and sale.total_paise == 0


def test_an_unpriced_medicine_needs_no_gst_rate(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, gst_rate_bp=None)
    receive(session, pharmacy, supplier, item, quantity=20, mrp_paise=0)

    sale = sell(session, pharmacy, DispenseRequest(item.id, 2))

    assert sale.lines[0].quantity == 2


def test_a_priced_batch_still_needs_the_gst_rate(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, gst_rate_bp=None)
    receive(session, pharmacy, supplier, item, quantity=20)

    with pytest.raises(StockError, match="set the GST rate"):
        sell(session, pharmacy, DispenseRequest(item.id, 2))


def test_a_sale_across_priced_and_unpriced_batches_totals_the_priced_part_only(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, pack_size=10)
    receive(session, pharmacy, supplier, item, quantity=5, batch_no="OLD", mrp_paise=0,
            expiry=date(2027, 1, 31))  # fmt: skip
    receive(session, pharmacy, supplier, item, quantity=50, batch_no="NEW", mrp_paise=3000)

    sale = sell(session, pharmacy, DispenseRequest(item.id, 8))

    assert [(x.batch_no, x.priced, x.amount_paise) for x in sale.lines] == [
        ("OLD", False, 0), ("NEW", True, 900)]  # fmt: skip
    assert sale.priced and sale.total_paise == 900


def test_the_quote_counts_units_without_a_price(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, pack_size=10)
    receive(session, pharmacy, supplier, item, quantity=5, batch_no="OLD", mrp_paise=0,
            expiry=date(2027, 1, 31))  # fmt: skip
    receive(session, pharmacy, supplier, item, quantity=50, batch_no="NEW", mrp_paise=3000)

    (line,) = ph.quote_dispense(
        session, store_id=pharmacy.id, requests=[DispenseRequest(item.id, 8)], today=TODAY
    )

    assert (line.unpriced, line.amount_paise) == (5, 900)


def test_an_inpatient_sale_refuses_an_unpriced_batch_before_any_stock_moves(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=20, batch_no="NOPRICE", mrp_paise=0)

    with pytest.raises(StockError, match="set the MRP for batch NOPRICE first"):
        sell(session, pharmacy, DispenseRequest(item.id, 2), priced_only=True)

    sales = select(StockMovement).where(StockMovement.kind == MovementKind.SALE)
    assert session.scalars(sales).all() == []


def test_a_past_sale_keeps_the_mrp_it_was_sold_at(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    """Invariant: setting or correcting a batch's MRP never changes a sale already made."""
    item = make_item(session, pack_size=10)
    batch = receive(session, pharmacy, supplier, item, quantity=50, mrp_paise=0)
    unpriced = sell(session, pharmacy, DispenseRequest(item.id, 10))
    set_mrp(session, batch.id, 3000)
    priced = sell(session, pharmacy, DispenseRequest(item.id, 10))

    set_mrp(session, batch.id, 3500, reason="Typed wrong at receiving")

    before = ph.sale_lines(session, unpriced.dispense_id)[0]
    after = ph.sale_lines(session, priced.dispense_id)[0]
    assert (before.priced, before.amount_paise) == (False, 0)
    assert (after.priced, after.amount_paise) == (True, 3000)


def test_setting_an_mrp_is_audited(session: Session, pharmacy: Store, supplier: Supplier) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=0)

    changed = set_mrp(session, batch.id, 4250)

    event = session.scalars(
        select(AuditEvent).where(AuditEvent.action == "stock.batch_mrp_set")
    ).one()
    assert changed and batch.mrp_paise == 4250
    assert event.entity_id == batch.id and event.actor_id == USER


def test_correcting_an_mrp_needs_a_reason(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=3000)

    with pytest.raises(StockError, match="Say why"):
        set_mrp(session, batch.id, 3200)

    assert batch.mrp_paise == 3000


@pytest.mark.parametrize("mrp", [0, -100])
def test_an_mrp_must_be_above_zero(
    session: Session, pharmacy: Store, supplier: Supplier, mrp: int
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=0)

    with pytest.raises(StockError, match="above 0"):
        set_mrp(session, batch.id, mrp)


def test_the_same_mrp_again_changes_nothing(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=3000)

    assert not set_mrp(session, batch.id, 3000)


def test_a_later_delivery_gives_an_unpriced_batch_its_mrp(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    first = receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=0)

    again = receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=3100)
    unpriced_again = receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=0)

    assert again.id == first.id == unpriced_again.id and first.mrp_paise == 3100
