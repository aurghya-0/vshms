from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, TODAY, USER, make_item, receive
from vshms.core.append_only import AppendOnlyError
from vshms.pharmacy import services as ph
from vshms.pharmacy.models import RegisterEntry
from vshms.pharmacy.services import DispenseRequest, PatientRef, Prescriber
from vshms.stock import queries
from vshms.stock.models import DrugSchedule, Item, MovementKind, StockMovement, Store, Supplier
from vshms.stock.services import InsufficientStock, StockError

PATIENT = PatientRef("pt-1", "Test Patient", "1 Test Road, Testpur")
DOCTOR = Prescriber("Dr Test Doctor", "WBMC/00000")
RX = {"patient": PATIENT, "prescriber": DOCTOR, "prescription_ref": "RX-1"}


def _sell(session: Session, store: Store, *requests: DispenseRequest, **kwargs):  # type: ignore[no-untyped-def]
    kwargs.setdefault("may_dispense_scheduled", True)  # a pharmacist, unless a test says not
    return ph.dispense(
        session, store_id=store.id, requests=list(requests), pharmacist_id=USER, today=TODAY,
        now=NOW, **kwargs,
    )  # fmt: skip


def _scheduled(session: Session, store: Store, supplier: Supplier, schedule: DrugSchedule) -> Item:
    item = make_item(session, f"DRUG-{schedule}", schedule=schedule)
    receive(session, store, supplier, item, quantity=100)
    return item


# ---- over the counter


def test_sale_prices_each_batch_at_its_own_mrp_pro_rata_and_uses_fefo(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, pack_size=10)
    receive(session, pharmacy, supplier, item, quantity=5, batch_no="SOON", mrp_paise=3000,
            expiry=date(2027, 1, 31))  # fmt: skip
    receive(session, pharmacy, supplier, item, quantity=50, batch_no="LATE", mrp_paise=3500,
            expiry=date(2028, 1, 31))  # fmt: skip

    sale = _sell(session, pharmacy, DispenseRequest(item.id, 8))

    assert [(line.batch_no, line.quantity, line.amount_paise) for line in sale.lines] == [
        ("SOON", 5, 1500),  # 5 of a 10-strip at 30.00
        ("LATE", 3, 1050),  # 3 of a 10-strip at 35.00
    ]
    assert sale.total_paise == 2550
    assert all(line.gst_rate_bp == 1200 for line in sale.lines)
    assert queries.on_hand(session, pharmacy.id, item.id) == 47


def test_sale_writes_one_sale_movement_per_batch_tied_to_the_dispense(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=20)

    sale = _sell(session, pharmacy, DispenseRequest(item.id, 4))

    movement = session.scalars(
        select(StockMovement).where(StockMovement.kind == MovementKind.SALE)
    ).one()
    assert (movement.quantity, movement.reference) == (-4, sale.dispense_id)
    assert sale.lines[0].movement_id == movement.id


def test_over_the_counter_sale_needs_no_patient_for_unscheduled_drugs(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=20)

    sale = _sell(session, pharmacy, DispenseRequest(item.id, 1))

    assert len(sale.lines) == 1
    assert session.scalars(select(RegisterEntry)).all() == []


def test_sale_is_refused_when_the_item_has_no_gst_rate_yet(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, gst_rate_bp=None)
    receive(session, pharmacy, supplier, item, quantity=20)

    with pytest.raises(StockError, match="GST rate"):
        _sell(session, pharmacy, DispenseRequest(item.id, 1))

    assert queries.on_hand(session, pharmacy.id, item.id) == 20


def test_zero_percent_gst_is_a_rate_and_is_accepted(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, gst_rate_bp=0)
    receive(session, pharmacy, supplier, item, quantity=20)

    assert _sell(session, pharmacy, DispenseRequest(item.id, 1)).lines[0].gst_rate_bp == 0


def test_bad_requests_are_refused_before_any_stock_moves(
    session: Session, pharmacy: Store, supplier: Supplier, hospital_store: Store
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=20)

    with pytest.raises(StockError, match="Nothing to dispense"):
        _sell(session, pharmacy)
    with pytest.raises(StockError, match="once"):
        _sell(session, pharmacy, DispenseRequest(item.id, 1), DispenseRequest(item.id, 2))
    with pytest.raises(StockError, match="positive"):
        _sell(session, pharmacy, DispenseRequest(item.id, 0))
    with pytest.raises(StockError, match="Unknown or inactive item"):
        _sell(session, pharmacy, DispenseRequest("nope", 1))
    with pytest.raises(StockError, match="pharmacy store"):
        _sell(session, hospital_store, DispenseRequest(item.id, 1))

    assert queries.on_hand(session, pharmacy.id, item.id) == 20


def test_a_failed_second_line_can_be_rolled_back_leaving_the_first_untouched(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    first = make_item(session, "ONE")
    second = make_item(session, "TWO")
    receive(session, pharmacy, supplier, first, quantity=10, batch_no="A")
    receive(session, pharmacy, supplier, second, quantity=1, batch_no="B")
    session.commit()

    with pytest.raises(InsufficientStock):
        _sell(session, pharmacy, DispenseRequest(first.id, 5), DispenseRequest(second.id, 2))
    session.rollback()

    assert queries.on_hand(session, pharmacy.id, first.id) == 10
    assert queries.on_hand(session, pharmacy.id, second.id) == 1


# ---- scheduled drugs


@pytest.mark.parametrize("schedule", [DrugSchedule.H, DrugSchedule.H1, DrugSchedule.X])
def test_scheduled_drug_cannot_be_sold_over_the_counter(
    session: Session, pharmacy: Store, supplier: Supplier, schedule: DrugSchedule
) -> None:
    item = _scheduled(session, pharmacy, supplier, schedule)

    with pytest.raises(StockError, match="needs a named patient"):
        _sell(session, pharmacy, DispenseRequest(item.id, 1))

    assert queries.on_hand(session, pharmacy.id, item.id) == 100


def test_scheduled_drug_needs_prescriber_registration_and_prescription(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = _scheduled(session, pharmacy, supplier, DrugSchedule.H1)
    request = DispenseRequest(item.id, 1)

    with pytest.raises(StockError, match="registration number"):
        _sell(session, pharmacy, request, patient=PATIENT, prescriber=Prescriber("Dr X", " "),
              prescription_ref="RX-1")  # fmt: skip
    with pytest.raises(StockError, match="registration number"):
        _sell(session, pharmacy, request, patient=PATIENT, prescription_ref="RX-1")
    with pytest.raises(StockError, match="needs a prescription"):
        _sell(session, pharmacy, request, patient=PATIENT, prescriber=DOCTOR)
    with pytest.raises(StockError, match="named patient"):
        _sell(session, pharmacy, request, patient=PatientRef("p", " "), prescriber=DOCTOR,
              prescription_ref="RX-1")  # fmt: skip


def test_schedule_h_sale_with_a_prescription_succeeds_without_a_register_line(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = _scheduled(session, pharmacy, supplier, DrugSchedule.H)

    _sell(session, pharmacy, DispenseRequest(item.id, 2), **RX)

    assert session.scalars(select(RegisterEntry)).all() == []


@pytest.mark.parametrize(
    "schedule", [DrugSchedule.H, DrugSchedule.H1, DrugSchedule.X, DrugSchedule.NDPS]
)
def test_only_someone_allowed_scheduled_drugs_may_dispense_them_even_with_a_prescription(
    session: Session, pharmacy: Store, supplier: Supplier, schedule: DrugSchedule
) -> None:
    item = _scheduled(session, pharmacy, supplier, schedule)

    with pytest.raises(StockError, match="a pharmacist must dispense it"):
        _sell(session, pharmacy, DispenseRequest(item.id, 1), may_dispense_scheduled=False,
              second_signer_id="witness", **RX)  # fmt: skip

    assert queries.on_hand(session, pharmacy.id, item.id) == 100
    assert session.scalars(select(RegisterEntry)).all() == []


def test_someone_not_allowed_scheduled_drugs_still_sells_ordinary_medicines(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=10)

    sale = _sell(session, pharmacy, DispenseRequest(item.id, 2), may_dispense_scheduled=False)

    assert sale.lines[0].quantity == 2


@pytest.mark.parametrize("schedule", [DrugSchedule.H1, DrugSchedule.X])
def test_h1_and_x_sales_write_a_register_line_in_the_same_transaction(
    session: Session, pharmacy: Store, supplier: Supplier, schedule: DrugSchedule
) -> None:
    item = _scheduled(session, pharmacy, supplier, schedule)

    sale = _sell(session, pharmacy, DispenseRequest(item.id, 3), **RX)

    entry = session.scalars(select(RegisterEntry)).one()
    assert (entry.schedule, entry.quantity, entry.dispensed_on) == (schedule, 3, TODAY)
    assert (entry.patient_name, entry.prescriber_name, entry.prescriber_reg_no) == (
        "Test Patient", "Dr Test Doctor", "WBMC/00000",
    )  # fmt: skip
    assert (entry.prescription_ref, entry.dispensed_by) == ("RX-1", USER)
    assert entry.movement_id == sale.lines[0].movement_id
    assert entry.batch_id == sale.lines[0].batch_id


def test_a_sale_spanning_two_batches_writes_a_register_line_per_batch(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, "H1DRUG", schedule=DrugSchedule.H1)
    receive(session, pharmacy, supplier, item, quantity=2, batch_no="A", expiry=date(2027, 1, 1))
    receive(session, pharmacy, supplier, item, quantity=9, batch_no="B", expiry=date(2028, 1, 1))

    _sell(session, pharmacy, DispenseRequest(item.id, 5), **RX)

    assert sorted(e.quantity for e in session.scalars(select(RegisterEntry))) == [2, 3]


def test_ndps_needs_a_second_signer_who_is_a_different_person(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = _scheduled(session, pharmacy, supplier, DrugSchedule.NDPS)
    request = DispenseRequest(item.id, 1)

    with pytest.raises(StockError, match="second person"):
        _sell(session, pharmacy, request, **RX)
    with pytest.raises(StockError, match="different person"):
        _sell(session, pharmacy, request, second_signer_id=USER, **RX)
    _sell(session, pharmacy, request, second_signer_id="user-nurse-2", **RX)

    entry = session.scalars(select(RegisterEntry)).one()
    assert (entry.schedule, entry.second_signer) == (DrugSchedule.NDPS, "user-nurse-2")


def test_ndps_rule_holds_when_the_item_is_reloaded_from_the_database(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    """Items read back from the database carry plain-string schedules, as in a real request."""
    item = _scheduled(session, pharmacy, supplier, DrugSchedule.NDPS)
    session.commit()
    session.expire_all()

    with pytest.raises(StockError, match="second person"):
        _sell(session, pharmacy, DispenseRequest(item.id, 1), **RX)


def test_register_lines_are_append_only(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = _scheduled(session, pharmacy, supplier, DrugSchedule.H1)
    _sell(session, pharmacy, DispenseRequest(item.id, 1), **RX)
    session.commit()
    entry = session.scalars(select(RegisterEntry)).one()

    entry.quantity = 50
    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()
    session.delete(session.scalars(select(RegisterEntry)).one())
    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()


def test_register_report_covers_a_date_range_per_schedule(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    h1 = _scheduled(session, pharmacy, supplier, DrugSchedule.H1)
    x = _scheduled(session, pharmacy, supplier, DrugSchedule.X)
    _sell(session, pharmacy, DispenseRequest(h1.id, 1), **RX)
    _sell(session, pharmacy, DispenseRequest(x.id, 1), **RX)

    assert len(ph.register_entries(session, DrugSchedule.H1, start=TODAY, end=TODAY)) == 1
    assert (
        ph.register_entries(
            session, DrugSchedule.H1, start=date(2026, 12, 5), end=date(2026, 12, 9)
        )
        == []
    )
    with pytest.raises(StockError, match="no register"):
        ph.register_entries(session, DrugSchedule.NONE, start=TODAY, end=TODAY)


# ---- returns


def test_a_return_adds_stock_back_and_leaves_the_sale_and_register_untouched(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = _scheduled(session, pharmacy, supplier, DrugSchedule.H1)
    sale = _sell(session, pharmacy, DispenseRequest(item.id, 10), **RX)
    sale_row = session.get(StockMovement, sale.lines[0].movement_id)
    assert sale_row is not None

    back = ph.return_sale(
        session, sale_movement_id=sale_row.id, quantity=4, reason="doctor changed the dose",
        pharmacist_id=USER, today=TODAY, now=NOW,
    )  # fmt: skip

    session.refresh(sale_row)
    assert (back.kind, back.quantity) == (MovementKind.RETURN_IN, 4)
    assert sale_row.quantity == -10
    assert queries.on_hand(session, pharmacy.id, item.id) == 94
    assert session.scalars(select(RegisterEntry)).one().quantity == 10


def test_returns_cannot_exceed_what_the_sale_line_sold_across_several_returns(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=50)
    sale = _sell(session, pharmacy, DispenseRequest(item.id, 10))
    movement_id = sale.lines[0].movement_id
    args = {"sale_movement_id": movement_id, "pharmacist_id": USER, "today": TODAY, "now": NOW,
            "reason": "unused"}  # fmt: skip

    ph.return_sale(session, quantity=6, **args)
    ph.return_sale(session, quantity=4, **args)

    with pytest.raises(StockError, match="more than was sold"):
        ph.return_sale(session, quantity=1, **args)


def test_return_rules_reason_quantity_kind_and_expiry(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receipt = receive(session, pharmacy, supplier, item, quantity=50, expiry=date(2026, 12, 5))
    sale = _sell(session, pharmacy, DispenseRequest(item.id, 10))
    sale_id = sale.lines[0].movement_id
    receipt_movement = session.scalars(
        select(StockMovement).where(StockMovement.kind == MovementKind.RECEIPT)
    ).one()
    args = {"pharmacist_id": USER, "today": TODAY, "now": NOW}

    with pytest.raises(StockError, match="not a pharmacy sale"):
        ph.return_sale(
            session, sale_movement_id=receipt_movement.id, quantity=1, reason="r", **args
        )
    with pytest.raises(StockError, match="not a pharmacy sale"):
        ph.return_sale(session, sale_movement_id="x", quantity=1, reason="r", **args)
    with pytest.raises(StockError, match="positive"):
        ph.return_sale(session, sale_movement_id=sale_id, quantity=0, reason="r", **args)
    with pytest.raises(StockError, match="reason"):
        ph.return_sale(session, sale_movement_id=sale_id, quantity=1, reason=" ", **args)
    with pytest.raises(StockError, match="Expired stock"):
        ph.return_sale(
            session, sale_movement_id=sale_id, quantity=1, reason="r", pharmacist_id=USER,
            today=date(2026, 12, 6), now=NOW,
        )  # fmt: skip
    assert receipt.expiry == date(2026, 12, 5)
