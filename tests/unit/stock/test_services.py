from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, TODAY, USER, make_item, receive
from vshms.stock import queries, services
from vshms.stock.models import (
    DrugSchedule,
    Grn,
    MovementKind,
    StockMovement,
    Store,
    StoreKind,
    Supplier,
)
from vshms.stock.services import GrnLineInput, InsufficientStock, StockError


def _draw(session: Session, store: Store, item_id: str, qty: int, today: date = TODAY):  # type: ignore[no-untyped-def]
    return services.issue_to_department(
        session, store_id=store.id, item_id=item_id, quantity=qty, department="Ward 2",
        actor_id=USER, today=today, now=NOW,
    )  # fmt: skip


# ---- masters


def test_item_needs_code_name_and_sensible_numbers(session: Session) -> None:
    with pytest.raises(StockError):
        services.create_item(session, code=" ", name="x", store_kind=StoreKind.HOSPITAL)
    with pytest.raises(StockError, match="Pack size"):
        services.create_item(
            session, code="A", name="x", store_kind=StoreKind.HOSPITAL, pack_size=0
        )
    with pytest.raises(StockError, match="GST rate"):
        services.create_item(
            session, code="A", name="x", store_kind=StoreKind.HOSPITAL, gst_rate_bp=10_001
        )


def test_scheduled_drug_cannot_be_a_general_store_item(session: Session) -> None:
    with pytest.raises(StockError, match="pharmacy"):
        services.create_item(
            session, code="M1", name="Morphine", store_kind=StoreKind.HOSPITAL,
            schedule=DrugSchedule.NDPS,
        )  # fmt: skip


def test_a_pharmacy_medicine_needs_its_generic_composition(session: Session) -> None:
    with pytest.raises(StockError, match="generic composition"):
        services.create_item(
            session, code="CROC", name="Crocin 500", store_kind=StoreKind.PHARMACY,
            generic_name="   ",
        )  # fmt: skip


def test_a_general_store_item_needs_no_composition(session: Session) -> None:
    item = services.create_item(session, code="GLOVE", name="Gloves", store_kind=StoreKind.HOSPITAL)

    assert item.generic_name == "" and item.catalogue_code == ""


def test_a_medicine_keeps_its_brand_name_composition_and_catalogue_entry(
    session: Session,
) -> None:
    item = services.create_item(
        session, code="crocin", name=" Crocin 500 ", store_kind=StoreKind.PHARMACY,
        generic_name=" Paracetamol Tablets IP 500 mg ", catalogue_code=" PMBJP:1 ",
    )  # fmt: skip

    assert (item.code, item.name) == ("CROCIN", "Crocin 500")
    assert item.generic_name == "Paracetamol Tablets IP 500 mg"
    assert item.catalogue_code == "PMBJP:1"


def test_store_and_supplier_need_a_name(session: Session) -> None:
    with pytest.raises(StockError):
        services.create_store(session, code="", name="x", kind=StoreKind.HOSPITAL)
    with pytest.raises(StockError):
        services.create_supplier(session, name=" ")


# ---- receiving goods


def test_receiving_goods_creates_grn_batch_and_receipt_movement(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)

    batch = receive(session, pharmacy, supplier, item, quantity=100, free=10)

    grn = session.scalars(select(Grn)).one()
    movement = session.scalars(select(StockMovement)).one()
    assert grn.number == "G1/26-27/00001"
    assert movement.kind == MovementKind.RECEIPT
    assert movement.quantity == 110  # paid plus free units
    assert movement.reference == grn.id
    assert queries.on_hand(session, pharmacy.id, item.id) == 110
    assert batch.batch_no == "B1"


def test_grn_numbers_count_up_and_restart_each_financial_year(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    numbers = []
    for today in (date(2027, 3, 30), date(2027, 3, 31), date(2027, 4, 1), date(2027, 4, 2)):
        receive(
            session, pharmacy, supplier, item, quantity=1, batch_no=f"B{today:%m%d}",
            expiry=date(2029, 1, 1), today=today,
        )  # fmt: skip
        numbers.append(session.scalars(select(Grn).order_by(Grn.created_at.desc())).first())
    assert [g.number for g in numbers if g] == [  # type: ignore[union-attr]
        "G1/26-27/00001", "G1/26-27/00002", "G1/27-28/00001", "G1/27-28/00002",
    ]  # fmt: skip


def test_grn_numbers_of_two_devices_never_clash(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    from vshms.stock.numbers import grn_number

    assert grn_number(session, "1", TODAY) == "G1/26-27/00001"
    assert grn_number(session, "K2", TODAY) == "GK2/26-27/00001"


def test_grn_number_is_at_most_16_characters(session: Session) -> None:
    from vshms.stock.numbers import grn_number

    with pytest.raises(ValueError, match="longer than 16"):
        grn_number(session, "LONGDEVICE", TODAY)
    with pytest.raises(ValueError, match="letters and digits"):
        grn_number(session, "A/1", TODAY)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"quantity": 0}, "positive"),
        ({"quantity": 5, "free": -1}, "positive"),
        ({"quantity": 5, "batch_no": " "}, "batch number"),
        ({"quantity": 5, "expiry": date(2026, 12, 3)}, "expired"),
        ({"quantity": 5, "mrp_paise": -1}, "negative"),
    ],
)
def test_a_bad_grn_line_is_refused(
    session: Session,
    pharmacy: Store,
    supplier: Supplier,
    kwargs: dict,
    message: str,  # type: ignore[type-arg]
) -> None:
    item = make_item(session)
    line = {"quantity": 5, "batch_no": "B1", "expiry": date(2027, 1, 1), "mrp_paise": 100}
    line.update(kwargs)

    with pytest.raises(StockError, match=message):
        services.receive_goods(
            session, store_id=pharmacy.id, supplier_id=supplier.id, supplier_invoice_no="I1",
            supplier_invoice_date=TODAY,
            lines=[
                GrnLineInput(
                    item.id, line["batch_no"], line["expiry"], line["quantity"],
                    line["mrp_paise"], 50, free_quantity=line.get("free", 0),
                )
            ],
            device_code="1", actor_id=USER, today=TODAY, now=NOW,
        )  # fmt: skip


def test_a_grn_needs_lines_supplier_invoice_and_a_known_supplier(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    good = [GrnLineInput(item.id, "B1", date(2027, 1, 1), 5, 100, 50)]
    common = {"store_id": pharmacy.id, "device_code": "1", "actor_id": USER, "today": TODAY,
              "now": NOW, "supplier_invoice_date": TODAY}  # fmt: skip

    with pytest.raises(StockError, match="at least one line"):
        services.receive_goods(
            session,
            supplier_id=supplier.id,
            supplier_invoice_no="I1",
            lines=[],
            **common,  # type: ignore[arg-type]
        )
    with pytest.raises(StockError, match="invoice number"):
        services.receive_goods(
            session,
            supplier_id=supplier.id,
            supplier_invoice_no=" ",
            lines=good,
            **common,  # type: ignore[arg-type]
        )
    with pytest.raises(StockError, match="Unknown supplier"):
        services.receive_goods(
            session,
            supplier_id="nope",
            supplier_invoice_no="I1",
            lines=good,
            **common,  # type: ignore[arg-type]
        )
    future = {**common, "supplier_invoice_date": TODAY + timedelta(days=1)}
    with pytest.raises(StockError, match="future"):
        services.receive_goods(
            session,
            supplier_id=supplier.id,
            supplier_invoice_no="I1",
            lines=good,
            **future,  # type: ignore[arg-type]
        )


def test_a_medicine_cannot_be_received_into_a_general_store(
    session: Session, hospital_store: Store, supplier: Supplier
) -> None:
    item = make_item(session, kind=StoreKind.PHARMACY)

    with pytest.raises(StockError, match="not stocked"):
        receive(session, hospital_store, supplier, item, quantity=5)


def test_a_repeat_batch_must_agree_on_expiry_and_mrp_and_adds_to_the_same_batch(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    first = receive(session, pharmacy, supplier, item, quantity=10)

    again = receive(session, pharmacy, supplier, item, quantity=5)
    assert again.id == first.id
    assert queries.on_hand(session, pharmacy.id, item.id) == 15
    with pytest.raises(StockError, match="different expiry"):
        receive(session, pharmacy, supplier, item, quantity=5, expiry=date(2028, 1, 1))
    with pytest.raises(StockError, match="different MRP"):
        receive(session, pharmacy, supplier, item, quantity=5, mrp_paise=9999)


# ---- FEFO and drawing stock


def test_fefo_takes_the_earliest_expiry_first_across_batches(
    session: Session, hospital_store: Store, supplier: Supplier
) -> None:
    item = make_item(session, "GLOVE", kind=StoreKind.HOSPITAL)
    receive(session, hospital_store, supplier, item, quantity=10, batch_no="LATE",
            expiry=date(2028, 6, 30))  # fmt: skip
    receive(session, hospital_store, supplier, item, quantity=10, batch_no="SOON",
            expiry=date(2027, 1, 31))  # fmt: skip

    allocations = _draw(session, hospital_store, item.id, 15)

    assert [(a.batch_no, a.quantity) for a in allocations] == [("SOON", 10), ("LATE", 5)]
    assert queries.on_hand(session, hospital_store.id, item.id) == 5


def test_an_expired_batch_is_never_picked_even_if_it_is_earliest(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=10, batch_no="OLD",
            expiry=date(2026, 12, 5), today=TODAY)  # fmt: skip
    receive(session, pharmacy, supplier, item, quantity=10, batch_no="NEW",
            expiry=date(2028, 1, 1))  # fmt: skip
    after_expiry = date(2026, 12, 6)

    allocations = _draw(session, pharmacy, item.id, 4, today=after_expiry)

    assert [a.batch_no for a in allocations] == ["NEW"]
    with pytest.raises(InsufficientStock):
        _draw(session, pharmacy, item.id, 7, today=after_expiry)  # only 6 usable remain


def test_a_batch_is_usable_on_its_expiry_date_but_not_the_day_after(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=10, expiry=date(2026, 12, 5))

    assert [a.quantity for a in _draw(session, pharmacy, item.id, 1, today=date(2026, 12, 5))] == [
        1
    ]
    with pytest.raises(InsufficientStock):
        _draw(session, pharmacy, item.id, 1, today=date(2026, 12, 6))


def test_asking_for_more_than_is_in_stock_changes_nothing(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=3)

    with pytest.raises(InsufficientStock, match="Only 3"):
        _draw(session, pharmacy, item.id, 4)

    assert queries.on_hand(session, pharmacy.id, item.id) == 3
    assert session.scalars(select(StockMovement)).all().__len__() == 1


def test_drawing_needs_a_positive_quantity_a_known_item_and_a_drawing_kind(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=3)
    common = {"store_id": pharmacy.id, "actor_id": USER, "today": TODAY, "now": NOW}

    with pytest.raises(StockError, match="positive"):
        services.draw_fefo(session, item_id=item.id, quantity=0, kind=MovementKind.SALE, **common)
    with pytest.raises(StockError, match="FEFO"):
        services.draw_fefo(
            session, item_id=item.id, quantity=1, kind=MovementKind.RECEIPT, **common
        )
    with pytest.raises(StockError, match="Unknown or inactive item"):
        services.draw_fefo(session, item_id="x", quantity=1, kind=MovementKind.SALE, **common)


def test_issue_to_department_needs_a_department(
    session: Session, hospital_store: Store, supplier: Supplier
) -> None:
    item = make_item(session, "GLOVE", kind=StoreKind.HOSPITAL)
    receive(session, hospital_store, supplier, item, quantity=10)

    with pytest.raises(StockError, match="department"):
        services.issue_to_department(
            session, store_id=hospital_store.id, item_id=item.id, quantity=1, department=" ",
            actor_id=USER, today=TODAY, now=NOW,
        )  # fmt: skip
    _draw(session, hospital_store, item.id, 2)
    movement = session.scalars(
        select(StockMovement).where(StockMovement.kind == MovementKind.ISSUE)
    ).one()
    assert (movement.quantity, movement.reference) == (-2, "Ward 2")


def test_return_to_supplier_needs_a_reason_and_a_supplier(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=10)
    args = {"store_id": pharmacy.id, "item_id": item.id, "quantity": 4, "actor_id": USER,
            "today": TODAY, "now": NOW}  # fmt: skip

    with pytest.raises(StockError, match="reason"):
        services.return_to_supplier(session, supplier_id=supplier.id, reason=" ", **args)
    with pytest.raises(StockError, match="Unknown supplier"):
        services.return_to_supplier(session, supplier_id="x", reason="damaged", **args)
    services.return_to_supplier(session, supplier_id=supplier.id, reason="damaged", **args)
    assert queries.on_hand(session, pharmacy.id, item.id) == 6


# ---- other movements


def test_stocktake_records_only_the_difference_and_needs_a_reason(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=50)
    args = {"store_id": pharmacy.id, "batch_id": batch.id, "actor_id": USER, "now": NOW}

    assert services.adjust_to_count(session, counted=50, reason="monthly count", **args) is None
    movement = services.adjust_to_count(session, counted=47, reason="monthly count", **args)

    assert movement is not None
    assert (movement.kind, movement.quantity) == (MovementKind.ADJUSTMENT, -3)
    assert queries.on_hand(session, pharmacy.id, item.id) == 47
    with pytest.raises(StockError, match="reason"):
        services.adjust_to_count(session, counted=40, reason="", **args)
    with pytest.raises(StockError, match="negative"):
        services.adjust_to_count(session, counted=-1, reason="x", **args)


def test_write_off_removes_stock_but_never_below_zero(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=10)
    args = {"store_id": pharmacy.id, "batch_id": batch.id, "actor_id": USER, "now": NOW}

    services.write_off(session, quantity=4, reason="broken in transit", **args)

    assert queries.on_hand(session, pharmacy.id, item.id) == 6
    with pytest.raises(InsufficientStock):
        services.write_off(session, quantity=7, reason="expired", **args)
    with pytest.raises(StockError, match="reason"):
        services.write_off(session, quantity=1, reason=" ", **args)
    with pytest.raises(StockError, match="positive"):
        services.write_off(session, quantity=0, reason="x", **args)


def test_return_from_ward_adds_stock_back_with_a_reason(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=10)

    services.return_from_ward(
        session, store_id=pharmacy.id, batch_id=batch.id, quantity=2, reason="unused",
        actor_id=USER, now=NOW,
    )  # fmt: skip

    assert queries.on_hand(session, pharmacy.id, item.id) == 12
    with pytest.raises(StockError, match="reason"):
        services.return_from_ward(
            session, store_id=pharmacy.id, batch_id=batch.id, quantity=2, reason="",
            actor_id=USER, now=NOW,
        )  # fmt: skip
    with pytest.raises(StockError, match="positive"):
        services.return_from_ward(
            session, store_id=pharmacy.id, batch_id=batch.id, quantity=0, reason="x",
            actor_id=USER, now=NOW,
        )  # fmt: skip


def test_transfer_moves_stock_between_stores_as_a_linked_pair(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    other = services.create_store(
        session, code="PH2", name="Ward pharmacy", kind=StoreKind.PHARMACY
    )
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=20)

    out, into = services.transfer(
        session, from_store_id=pharmacy.id, to_store_id=other.id, batch_id=batch.id, quantity=8,
        actor_id=USER, now=NOW,
    )  # fmt: skip

    assert (out.quantity, into.quantity) == (-8, 8)
    assert out.reference == into.reference
    assert queries.on_hand(session, pharmacy.id, item.id) == 12
    assert queries.on_hand(session, other.id, item.id) == 8
    with pytest.raises(StockError, match="different stores"):
        services.transfer(
            session, from_store_id=other.id, to_store_id=other.id, batch_id=batch.id, quantity=1,
            actor_id=USER, now=NOW,
        )  # fmt: skip
    with pytest.raises(InsufficientStock):
        services.transfer(
            session, from_store_id=other.id, to_store_id=pharmacy.id, batch_id=batch.id,
            quantity=9, actor_id=USER, now=NOW,
        )  # fmt: skip
    with pytest.raises(StockError, match="positive"):
        services.transfer(
            session, from_store_id=other.id, to_store_id=pharmacy.id, batch_id=batch.id,
            quantity=0, actor_id=USER, now=NOW,
        )  # fmt: skip


def test_a_transfer_cannot_put_medicines_into_a_general_store(
    session: Session, pharmacy: Store, hospital_store: Store, supplier: Supplier
) -> None:
    batch = receive(session, pharmacy, supplier, make_item(session), quantity=5)

    with pytest.raises(StockError, match="not stocked"):
        services.transfer(
            session, from_store_id=pharmacy.id, to_store_id=hospital_store.id, batch_id=batch.id,
            quantity=1, actor_id=USER, now=NOW,
        )  # fmt: skip


# ---- voiding (append-only corrections)


def test_voiding_adds_a_reversing_row_and_leaves_the_original_unchanged(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=10)
    batch_id = batch.id
    wrong = services.write_off(
        session, store_id=pharmacy.id, batch_id=batch_id, quantity=3, reason="typo",
        actor_id=USER, now=NOW,
    )  # fmt: skip
    original = (wrong.id, wrong.kind, wrong.quantity, wrong.reason)

    void = services.void_movement(
        session, movement_id=wrong.id, reason="entered by mistake", actor_id=USER, now=NOW
    )

    session.refresh(wrong)
    assert (wrong.id, wrong.kind, wrong.quantity, wrong.reason) == original
    assert (void.kind, void.quantity, void.amends_id) == (MovementKind.VOID, 3, wrong.id)
    assert queries.on_hand(session, pharmacy.id, item.id) == 10


def test_a_movement_can_be_voided_once_and_a_void_cannot_be_voided(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=10)
    wrong = services.write_off(
        session, store_id=pharmacy.id, batch_id=batch.id, quantity=3, reason="typo",
        actor_id=USER, now=NOW,
    )  # fmt: skip
    void = services.void_movement(
        session, movement_id=wrong.id, reason="oops", actor_id=USER, now=NOW
    )

    with pytest.raises(StockError, match="already been voided"):
        services.void_movement(
            session, movement_id=wrong.id, reason="again", actor_id=USER, now=NOW
        )
    with pytest.raises(StockError, match="cannot itself be voided"):
        services.void_movement(session, movement_id=void.id, reason="again", actor_id=USER, now=NOW)
    with pytest.raises(StockError, match="reason"):
        services.void_movement(session, movement_id=wrong.id, reason=" ", actor_id=USER, now=NOW)
    with pytest.raises(StockError, match="Unknown movement"):
        services.void_movement(session, movement_id="x", reason="r", actor_id=USER, now=NOW)


def test_voiding_a_receipt_that_has_been_sold_is_refused(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=10)
    receipt = session.scalars(select(StockMovement)).one()
    _draw(session, pharmacy, item.id, 4)

    with pytest.raises(InsufficientStock):
        services.void_movement(
            session, movement_id=receipt.id, reason="wrong GRN", actor_id=USER, now=NOW
        )


def test_zero_quantity_and_unknown_batch_are_refused(session: Session, pharmacy: Store) -> None:
    with pytest.raises(StockError, match="zero"):
        services.record_movement(
            session, store_id=pharmacy.id, batch_id="x", kind=MovementKind.ADJUSTMENT, quantity=0,
            actor_id=USER, now=NOW,
        )  # fmt: skip
    with pytest.raises(StockError, match="Unknown batch"):
        services.record_movement(
            session, store_id=pharmacy.id, batch_id="x", kind=MovementKind.ADJUSTMENT, quantity=1,
            actor_id=USER, now=NOW,
        )  # fmt: skip


def test_an_unknown_store_is_refused(session: Session, pharmacy: Store, supplier: Supplier) -> None:
    batch = receive(session, pharmacy, supplier, make_item(session), quantity=5)

    with pytest.raises(StockError, match="Unknown or inactive store"):
        services.write_off(
            session, store_id="x", batch_id=batch.id, quantity=1, reason="r", actor_id=USER,
            now=datetime(2026, 12, 4, tzinfo=UTC),
        )  # fmt: skip
