"""Medicines issued from the pharmacy against an admission, and returned. Synthetic data only."""

from datetime import date, datetime

import pytest
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from tests.unit.stock.factories import make_item, receive
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import bills, charges, medicines
from vshms.ipd.charges import RoomGst
from vshms.ipd.models import Admission, Bed, BillingMode, BillKind, DischargeKind
from vshms.pharmacy.services import DispenseRequest, Prescriber
from vshms.stock import queries
from vshms.stock.models import DrugSchedule, Item, Store, Supplier

NOW = datetime(2026, 12, 10, 11, 0, tzinfo=INDIA)
DAY = date(2026, 12, 9)


def entry() -> adm.Entry:
    return adm.Entry("nurse-1", NOW, may_enter_late=True, late_reason="From the ward sheet")


@pytest.fixture
def admission(session: Session, ward_beds: list[Bed]) -> Admission:
    patient = make_patient(session, 1)
    return adm.admit(session, patient_id=patient.id, bed_id=ward_beds[0].id,
                     admitted_at=datetime(2026, 12, 8, 10, 0, tzinfo=INDIA),
                     billing_mode=BillingMode.AT_DISCHARGE, entry=entry(), device_code="1",
                     today=TODAY)  # fmt: skip


@pytest.fixture
def paracetamol(session: Session, pharmacy: Store, supplier: Supplier) -> Item:
    item = make_item(session)  # a strip of 10 at MRP 30.00: 3.00 a tablet
    receive(session, pharmacy, supplier, item, quantity=100, batch_no="P1")
    return item


def issue(session: Session, admission: Admission, store: Store, item: Item, qty: int,
          **kwargs: object) -> list[charges.IpdCharge]:  # fmt: skip
    kwargs.setdefault("may_dispense_scheduled", False)  # a nurse
    return medicines.issue(session, admission_id=admission.id, store_id=store.id,
                           requests=[DispenseRequest(item.id, qty)], charge_date=DAY,
                           entry=entry(), today=TODAY, **kwargs)  # type: ignore[arg-type]  # fmt: skip


def test_issued_medicines_leave_stock_and_appear_on_the_account(
    session: Session, admission: Admission, pharmacy: Store, paracetamol: Item
) -> None:
    (line,) = issue(session, admission, pharmacy, paracetamol, 10)

    assert (line.kind, line.qty, line.rate_paise, line.amount_paise) == ("medicine", 10, 300, 3000)
    assert line.description == "Item PARA500 (batch P1)"
    assert line.charge_date == DAY
    assert queries.on_hand(session, pharmacy.id, paracetamol.id) == 90
    assert charges.total_paise(session, admission.id) == 3000


def test_a_medicine_without_an_mrp_is_not_charged_to_an_inpatient(
    session: Session, admission: Admission, pharmacy: Store, supplier: Supplier
) -> None:
    """The bill never carries a hidden 0 medicine line (owner's decision, 06-12-2026)."""
    item = make_item(session, "NOPRICE")
    receive(session, pharmacy, supplier, item, quantity=100, batch_no="N1", mrp_paise=0)

    with pytest.raises(medicines.MedicineError, match="set the MRP for batch N1 first"):
        issue(session, admission, pharmacy, item, 10)

    assert queries.on_hand(session, pharmacy.id, item.id) == 100
    assert charges.total_paise(session, admission.id) == 0


def test_scheduled_drugs_still_need_a_pharmacist_and_a_prescription(
    session: Session, admission: Admission, pharmacy: Store, supplier: Supplier
) -> None:
    drug = make_item(session, "ALPRAZ", schedule=DrugSchedule.H1)
    receive(session, pharmacy, supplier, drug, quantity=20)

    with pytest.raises(medicines.MedicineError, match="a pharmacist must dispense it"):
        issue(session, admission, pharmacy, drug, 2)
    (line,) = issue(session, admission, pharmacy, drug, 2, may_dispense_scheduled=True,
                    prescriber=Prescriber("Dr Test", "WBMC/00000"),
                    prescription_ref="IPD chart 1")  # fmt: skip

    assert line.amount_paise == 600


def test_medicines_are_dated_within_the_stay(
    session: Session, admission: Admission, pharmacy: Store, paracetamol: Item
) -> None:
    with pytest.raises(medicines.MedicineError, match="during the stay"):
        medicines.issue(session, admission_id=admission.id, store_id=pharmacy.id,
                        requests=[DispenseRequest(paracetamol.id, 1)],
                        charge_date=date(2026, 12, 7), entry=entry(), today=TODAY,
                        may_dispense_scheduled=False)  # fmt: skip


def test_unused_medicines_go_back_on_the_shelf_with_a_credit(
    session: Session, admission: Admission, pharmacy: Store, paracetamol: Item
) -> None:
    (line,) = issue(session, admission, pharmacy, paracetamol, 10)

    first = medicines.give_back(session, charge_id=line.id, quantity=3, reason="Not needed",
                                entry=entry(), today=TODAY)  # fmt: skip
    last = medicines.give_back(session, charge_id=line.id, quantity=7, reason="Discharged",
                               entry=entry(), today=TODAY)  # fmt: skip

    assert (first.qty, first.amount_paise, last.amount_paise) == (-3, -900, -2100)
    assert charges.total_paise(session, admission.id) == 0
    assert queries.on_hand(session, pharmacy.id, paracetamol.id) == 100
    with pytest.raises(medicines.MedicineError, match="more than was sold"):
        medicines.give_back(session, charge_id=line.id, quantity=1, reason="Again",
                            entry=entry(), today=TODAY)  # fmt: skip


def test_the_last_return_credits_exactly_what_is_left(
    session: Session, admission: Admission, pharmacy: Store, supplier: Supplier
) -> None:
    syrup = make_item(session, "SYRUP", pack_size=3)
    receive(session, pharmacy, supplier, syrup, quantity=9, mrp_paise=1000)  # 3.33... a unit
    (line,) = issue(session, admission, pharmacy, syrup, 3)

    for _ in range(3):
        medicines.give_back(session, charge_id=line.id, quantity=1, reason="Unused",
                            entry=entry(), today=TODAY)  # fmt: skip

    assert charges.total_paise(session, admission.id) == 0


def test_a_medicine_line_is_never_reversed_by_hand(
    session: Session, admission: Admission, pharmacy: Store, paracetamol: Item
) -> None:
    (line,) = issue(session, admission, pharmacy, paracetamol, 2)

    with pytest.raises(charges.ChargeError, match="pharmacy return"):
        charges.reverse_charge(session, charge_id=line.id, reason="Wrong", entry=entry())
    with pytest.raises(medicines.MedicineError, match="not a medicine"):
        medicines.give_back(session, charge_id="missing", quantity=1, reason="x", entry=entry(),
                            today=TODAY)  # fmt: skip


def test_no_medicines_after_the_final_bill(
    session: Session, admission: Admission, pharmacy: Store, paracetamol: Item
) -> None:
    (line,) = issue(session, admission, pharmacy, paracetamol, 2)
    adm.discharge(session, admission_id=admission.id, discharged_at=NOW,
                  kind=DischargeKind.NORMAL, entry=entry())  # fmt: skip
    final = bills.make_bill(session, admission_id=admission.id, kind=BillKind.FINAL,
                            entry=entry(), device_code="1", today=TODAY,
                            room_gst=RoomGst(500_000, 500))  # fmt: skip

    assert any(ln.kind == "medicine" for ln in bills.bill_lines(session, final.id))
    with pytest.raises(medicines.MedicineError, match="final bill"):
        issue(session, admission, pharmacy, paracetamol, 1)
    with pytest.raises(medicines.MedicineError, match="final bill"):
        medicines.give_back(session, charge_id=line.id, quantity=1, reason="x", entry=entry(),
                            today=TODAY)  # fmt: skip
