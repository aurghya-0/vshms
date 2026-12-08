"""The pharmacy daily report, sales by medicine and the Schedule H1, X and NDPS registers (owner's
decisions, 08-12-2026): calendar days in Indian time, counter money apart from medicines charged
to inpatients, voided sales left out. Synthetic data only."""

import json
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import make_patient
from tests.unit.ipd.conftest import ward_beds as ward_beds  # a fixture
from tests.unit.stock.factories import USER, make_item, receive
from vshms.core.accounts import User
from vshms.core.audit import AuditEvent
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import medicines
from vshms.ipd.models import Bed, BillingMode
from vshms.pharmacy import services as ph
from vshms.pharmacy.services import DispenseRequest, PatientRef, Prescriber
from vshms.reports import pharmacy as report
from vshms.stock import services as stock
from vshms.stock.models import DrugSchedule, Item, Store, Supplier

DAY1, DAY2 = date(2026, 12, 8), date(2026, 12, 9)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    """A time in India, given in UTC as the app's clock gives it."""
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=INDIA).astimezone(UTC)


def local_day(when: datetime) -> date:
    return when.astimezone(INDIA).date()


@pytest.fixture
def para(session: Session, pharmacy: Store, supplier: Supplier) -> Item:
    item = make_item(session)  # a strip of 10 at MRP 30.00: 3.00 a tablet
    receive(session, pharmacy, supplier, item, quantity=200, batch_no="P1", today=date(2026, 12, 1))
    return item


def sell(
    session: Session, store: Store, item: Item, qty: int, when: datetime, **kw: object
) -> ph.Dispense:
    return ph.dispense(session, store_id=store.id, requests=[DispenseRequest(item.id, qty)],
                       pharmacist_id=USER, today=local_day(when), now=when,
                       may_dispense_scheduled=True, **kw)  # type: ignore[arg-type]  # fmt: skip


def give_back(session: Session, sale: ph.Dispense, qty: int, when: datetime) -> None:
    ph.return_sale(session, sale_movement_id=sale.lines[0].movement_id, quantity=qty,
                   reason="Not needed", pharmacist_id=USER, today=local_day(when),
                   now=when)  # fmt: skip


def test_counter_sales_and_returns_are_counted_by_calendar_day(
    session: Session, pharmacy: Store, para: Item
) -> None:
    first = sell(session, pharmacy, para, 10, at(DAY1, 9))  # 30.00
    sell(session, pharmacy, para, 5, at(DAY1, 23, 30))  # 15.00, late evening: still day 1
    give_back(session, first, 4, at(DAY2, 10))  # 12.00 back on day 2

    rows = report.days(session, DAY1, DAY2)

    assert [(r.day, r.sales, r.sold_paise, r.returned_paise, r.net_paise) for r in rows] == [
        (DAY1, 2, 4500, 0, 4500), (DAY2, 0, 0, 1200, -1200)]  # fmt: skip


def test_medicines_charged_to_an_inpatient_are_kept_apart_from_counter_money(
    session: Session, pharmacy: Store, para: Item, ward_beds: list[Bed]
) -> None:
    patient = make_patient(session, 1)
    entry = adm.Entry("nurse-1", at(DAY1, 11), may_enter_late=True, late_reason="Ward sheet")
    stay = adm.admit(session, patient_id=patient.id, bed_id=ward_beds[0].id,
                     admitted_at=at(DAY1, 8), billing_mode=BillingMode.AT_DISCHARGE, entry=entry,
                     device_code="1", today=DAY1)  # fmt: skip
    sell(session, pharmacy, para, 10, at(DAY1, 9))
    medicines.issue(session, admission_id=stay.id, store_id=pharmacy.id,
                    requests=[DispenseRequest(para.id, 20)], charge_date=DAY1, entry=entry,
                    today=DAY1, may_dispense_scheduled=False)  # fmt: skip

    (row,) = report.days(session, DAY1, DAY1)

    assert (row.sales, row.net_paise, row.inpatient_paise) == (1, 3000, 6000)


def test_a_voided_sale_is_left_out_and_an_unpriced_line_is_counted(
    session: Session, pharmacy: Store, supplier: Supplier, para: Item
) -> None:
    loose = make_item(session, "LOOSE")
    receive(session, pharmacy, supplier, loose, quantity=50, mrp_paise=0, today=date(2026, 12, 1))
    wrong = sell(session, pharmacy, para, 10, at(DAY1, 9))
    stock.void_movement(session, movement_id=wrong.lines[0].movement_id, reason="Typed twice",
                        actor_id=USER, now=at(DAY1, 9, 5))  # fmt: skip
    sell(session, pharmacy, loose, 3, at(DAY1, 10))

    (row,) = report.days(session, DAY1, DAY1)

    assert (row.sales, row.sold_paise, row.unpriced_lines) == (1, 0, 1)


def test_every_day_of_the_range_has_a_row(session: Session) -> None:
    rows = report.days(session, DAY1, date(2026, 12, 11))

    assert [r.day for r in rows] == [DAY1, DAY2, date(2026, 12, 10), date(2026, 12, 11)]
    assert all(r.sales == 0 and r.net_paise == 0 for r in rows)


def test_sales_by_medicine_add_counter_and_inpatients_and_take_off_returns(
    session: Session, pharmacy: Store, supplier: Supplier, para: Item
) -> None:
    cough = make_item(session, "COUGH", pack_size=1)
    receive(session, pharmacy, supplier, cough, quantity=10, mrp_paise=9000,
            today=date(2026, 12, 1))  # fmt: skip
    sale = sell(session, pharmacy, para, 10, at(DAY1, 9))
    sell(session, pharmacy, para, 20, at(DAY2, 9))
    give_back(session, sale, 2, at(DAY2, 10))
    sell(session, pharmacy, cough, 1, at(DAY2, 11))

    rows = report.medicines(session, DAY1, DAY2)

    assert [(r.medicine, r.sold, r.returned, r.net_units, r.net_paise) for r in rows] == [
        ("Item COUGH", 1, 0, 1, 9000), ("Item PARA500", 30, 2, 28, 8400)]  # fmt: skip


def test_the_h1_register_lists_who_got_what_on_whose_prescription(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    drug = make_item(session, "CEFIX", schedule=DrugSchedule.H1)
    receive(session, pharmacy, supplier, drug, quantity=30, batch_no="C7", today=date(2026, 12, 1))
    sell(session, pharmacy, drug, 6, at(DAY1, 12),
         patient=PatientRef("p-1", "Test Patient Roy", "12 Sample Road"),
         prescriber=Prescriber("Dr Test Sen", "WBMC-0000"), prescription_ref="Rx 41")  # fmt: skip

    (row,) = report.register(
        session, DrugSchedule.H1, DAY1, DAY2, actor_id="manager-1", now=at(DAY2, 18)
    )

    assert (row.day, row.patient, row.address, row.prescriber, row.prescriber_reg_no) == (
        DAY1,
        "Test Patient Roy",
        "12 Sample Road",
        "Dr Test Sen",
        "WBMC-0000",
    )
    assert (row.prescription_ref, row.medicine, row.batch_no, row.quantity) == (
        "Rx 41",
        "Item CEFIX",
        "C7",
        6,
    )


def test_every_read_of_the_h1_register_is_audited(session: Session) -> None:
    """The register holds patients' names and addresses, so each look at it is recorded."""
    report.register(session, DrugSchedule.H1, DAY1, DAY2, actor_id="manager-1", now=at(DAY2, 18))

    event = session.scalars(select(AuditEvent)).one()

    assert (event.action, event.actor_id) == ("pharmacy.register_read", "manager-1")
    detail = json.loads(event.detail)
    assert (detail["schedule"], detail["first"], detail["last"]) == (
        "H1",
        "2026-12-08",
        "2026-12-09",
    )


def scheduled_sales(session: Session, pharmacy: Store, supplier: Supplier) -> None:
    """One H1, one Schedule X and one narcotic sale on DAY1, the narcotic countersigned."""
    for code, schedule in (("CEFIX", DrugSchedule.H1), ("ALPRAX", DrugSchedule.X),
                           ("MORPH", DrugSchedule.NDPS)):  # fmt: skip
        drug = make_item(session, code, schedule=schedule)
        receive(session, pharmacy, supplier, drug, quantity=30, batch_no=f"B-{code}",
                today=date(2026, 12, 1))  # fmt: skip
        sell(session, pharmacy, drug, 2, at(DAY1, 12),
             patient=PatientRef("p-1", "Test Patient Roy", "12 Sample Road"),
             prescriber=Prescriber("Dr Test Sen", "WBMC-0000"), prescription_ref=f"Rx {code}",
             second_signer_id="u-second" if schedule == DrugSchedule.NDPS else "")  # fmt: skip


@pytest.mark.parametrize(
    ("schedule", "medicine"),
    [(DrugSchedule.H1, "Item CEFIX"), (DrugSchedule.X, "Item ALPRAX"),
     (DrugSchedule.NDPS, "Item MORPH")],
)  # fmt: skip
def test_each_register_lists_only_its_own_schedule(
    session: Session, pharmacy: Store, supplier: Supplier, schedule: DrugSchedule, medicine: str
) -> None:
    scheduled_sales(session, pharmacy, supplier)

    rows = report.register(session, schedule, DAY1, DAY2, actor_id="m-1", now=at(DAY2, 18))

    assert [(r.medicine, r.quantity, r.patient) for r in rows] == [
        (medicine, 2, "Test Patient Roy")]  # fmt: skip


def test_the_narcotics_register_shows_who_countersigned(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    session.add(User(id="u-second", username="second", full_name="Test Pharmacist Two"))
    scheduled_sales(session, pharmacy, supplier)

    (row,) = report.register(session, DrugSchedule.NDPS, DAY1, DAY2, actor_id="m-1",
                             now=at(DAY2, 18))  # fmt: skip

    assert row.countersigned_by == "Test Pharmacist Two"


@pytest.mark.parametrize("schedule", [DrugSchedule.X, DrugSchedule.NDPS])
def test_every_read_of_the_x_and_narcotics_registers_is_audited(
    session: Session, schedule: DrugSchedule
) -> None:
    report.register(session, schedule, DAY1, DAY2, actor_id="m-1", now=at(DAY2, 18))

    event = session.scalars(select(AuditEvent)).one()

    assert (event.action, json.loads(event.detail)["schedule"]) == (
        "pharmacy.register_read", str(schedule))  # fmt: skip


@pytest.mark.parametrize("schedule", [DrugSchedule.NONE, DrugSchedule.H])
def test_there_is_no_register_for_other_schedules(session: Session, schedule: DrugSchedule) -> None:
    with pytest.raises(ValueError, match="register"):
        report.register(session, schedule, DAY1, DAY2, actor_id="m-1", now=at(DAY2, 18))


def test_a_second_signer_typed_at_the_counter_shows_as_typed(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    """The counter takes the second person's name as typed, not a user picked from a list."""
    drug = make_item(session, "MORPH", schedule=DrugSchedule.NDPS)
    receive(session, pharmacy, supplier, drug, quantity=30, today=date(2026, 12, 1))
    sell(session, pharmacy, drug, 2, at(DAY1, 12),
         patient=PatientRef("p-1", "Test Patient Roy", "12 Sample Road"),
         prescriber=Prescriber("Dr Test Sen", "WBMC-0000"), prescription_ref="Rx 9",
         second_signer_id="Sister Test Bose")  # fmt: skip

    (row,) = report.register(session, DrugSchedule.NDPS, DAY1, DAY2, actor_id="m-1",
                             now=at(DAY2, 18))  # fmt: skip

    assert row.countersigned_by == "Sister Test Bose"
