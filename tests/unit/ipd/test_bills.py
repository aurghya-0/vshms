"""Interim and final bills, GST on room rent, and daily posting for running bills.
Synthetic data only; amounts in paise."""

import json
from datetime import date, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import beds, bills, charges, deposits
from vshms.ipd.charges import RoomGst
from vshms.ipd.models import Admission, Bed, BillingMode, BillKind, ChargeKind, DischargeKind

NOW = datetime(2026, 12, 10, 11, 0, tzinfo=INDIA)
ROOM_GST = RoomGst(threshold_paise=500_000, rate_bp=500)


def entry(now: datetime = NOW) -> adm.Entry:
    return adm.Entry("billing-1", now, may_enter_late=True, late_reason="From the ward register")


def at(day: int, hour: int) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=INDIA)


def admit(session: Session, bed: Bed, when: datetime, number: int = 1,
          mode: BillingMode = BillingMode.AT_DISCHARGE) -> Admission:  # fmt: skip
    patient = make_patient(session, number)
    return adm.admit(session, patient_id=patient.id, bed_id=bed.id, admitted_at=when,
                     billing_mode=mode, entry=entry(), device_code="1", today=TODAY)  # fmt: skip


def discharge(session: Session, admission: Admission, when: datetime) -> None:
    adm.discharge(session, admission_id=admission.id, discharged_at=when,
                  kind=DischargeKind.NORMAL, entry=entry())  # fmt: skip


def bill(session: Session, admission: Admission, kind: BillKind = BillKind.FINAL,
         today: date = TODAY) -> bills.IpdBill:  # fmt: skip
    return bills.make_bill(session, admission_id=admission.id, kind=kind, entry=entry(),
                           device_code="1", today=today, room_gst=ROOM_GST)  # fmt: skip


def bed_in(session: Session, name: str, rate: int, *, icu: bool = False) -> Bed:
    category = beds.add_category(session, name=name, icu=icu, rates=beds.Rates(rate),
                                 actor_id="a", now=NOW)  # fmt: skip
    ward = beds.add_ward(session, name=f"{name} ward", actor_id="a", now=NOW)
    (bed,) = beds.add_beds(session, ward_id=ward.id, first_label=f"{name[:3]}-1", count=1,
                           room="", category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
    return bed


def pay(session: Session, admission: Admission, rupees: int) -> None:
    deposits.take_deposit(session, admission_id=admission.id, amount_paise=rupees * 100,
                          mode="Cash", entry=entry(), device_code="1", today=TODAY)  # fmt: skip


# ---- GST on room rent -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rate", "icu", "taxed"),
    [
        (500_000, False, False),  # exactly ₹5,000: not more than the threshold
        (500_001, False, True),
        (800_000, False, True),
        (800_000, True, False),  # ICU rooms are not taxed
    ],
)
def test_room_rent_is_taxed_only_above_the_threshold_and_never_in_the_icu(
    session: Session, rate: int, icu: bool, taxed: bool
) -> None:
    category = beds.add_category(session, name="Room", icu=icu, rates=beds.Rates(rate),
                                 actor_id="a", now=NOW)  # fmt: skip

    rate_bp = charges.gst_rate_bp("bed", category, rate, ROOM_GST)

    assert rate_bp == (500 if taxed else 0)


def test_only_the_bed_line_is_taxed(session: Session) -> None:
    category = beds.add_category(session, name="Deluxe", icu=False,
                                 rates=beds.Rates(800_000, 200_000, 100_000), actor_id="a",
                                 now=NOW)  # fmt: skip

    assert charges.gst_rate_bp("nursing", category, 200_000, ROOM_GST) == 0
    assert charges.gst_rate_bp("service", None, 900_000, ROOM_GST) == 0


@pytest.mark.parametrize(("amount", "gst"), [(800_000, 40_000), (500_010, 25_001),
                                             (500_009, 25_000), (-800_000, -40_000)])  # fmt: skip
def test_gst_is_rounded_half_up_to_the_paisa(amount: int, gst: int) -> None:
    assert charges.gst_on(amount, 500) == gst


# ---- the final bill ---------------------------------------------------------------------------


def test_a_bill_at_discharge_posts_the_stay_and_copies_the_account(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(7, 21))
    pay(session, admission, 1000)
    charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                       description="Dressing set", qty=2, rate_paise=25_000,
                       charge_date=date(2026, 12, 8), entry=entry())  # fmt: skip
    discharge(session, admission, at(10, 10))

    final = bill(session, admission)

    assert final.number == "B1/26-27/00001"
    assert (final.charges_paise, final.gst_paise, final.total_paise) == (290_000, 0, 290_000)
    assert (final.paid_paise, final.balance_paise) == (100_000, 190_000)
    lines = bills.bill_lines(session, final.id)
    assert [(ln.charge_date.day, ln.kind, ln.amount_paise) for ln in lines] == [
        (7, "bed", 80_000), (8, "bed", 80_000), (8, "other", 50_000), (9, "bed", 80_000),
    ]  # fmt: skip
    (event,) = [e for e in session.scalars(select(audit.AuditEvent))
                if e.action == "ipd.bill.final"]  # fmt: skip
    assert json.loads(event.detail)["total_paise"] == 290_000


def test_a_private_room_above_the_threshold_carries_gst(session: Session) -> None:
    deluxe = bed_in(session, "Deluxe", 600_000)
    admission = admit(session, deluxe, at(8, 10))
    discharge(session, admission, at(10, 9))  # 8 and 9 December

    final = bill(session, admission)

    assert (final.charges_paise, final.gst_paise, final.total_paise) == (
        1_200_000, 60_000, 1_260_000,
    )  # fmt: skip
    assert {ln.gst_rate_bp for ln in bills.bill_lines(session, final.id)} == {500}


def test_the_deposit_balance_counts_room_gst_so_it_is_never_over_refunded(
    session: Session,
) -> None:
    deluxe = bed_in(session, "Deluxe", 600_000)
    admission = admit(session, deluxe, at(10, 9))
    pay(session, admission, 6300)

    account = deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST)

    assert account.gst_paise == 30_000
    assert account.balance_paise == 0


def test_the_final_bill_needs_a_discharge(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))

    with pytest.raises(bills.BillError, match="Enter the discharge"):
        bill(session, admission)


def test_a_stay_with_a_final_bill_is_locked_until_the_bill_is_cancelled(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    discharge(session, admission, at(10, 9))
    final = bill(session, admission)

    with pytest.raises(bills.BillError, match="already has a final bill"):
        bill(session, admission)
    with pytest.raises(charges.ChargeError, match="cancel the bill first"):
        charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                           description="Late item", qty=1, rate_paise=100,
                           charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip
    with pytest.raises(adm.AdmissionError, match="cancel the bill first"):
        adm.undo_discharge(session, admission_id=admission.id, reason="Still here", entry=entry())
    with pytest.raises(adm.AdmissionError, match="cancel the bill first"):
        adm.cancel_admission(session, admission_id=admission.id, reason="Wrong", entry=entry())

    bills.cancel_bill(session, bill_id=final.id, reason="Missed the oxygen", entry=entry())
    charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                       description="Oxygen", qty=1, rate_paise=30_000,
                       charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip
    again = bill(session, admission)

    assert again.number == "B1/26-27/00002"
    assert again.total_paise == final.total_paise + 30_000
    assert [(b.number, voided) for b, voided in bills.bills(session, admission.id)] == [
        ("B1/26-27/00001", True), ("B1/26-27/00002", False),
    ]  # fmt: skip


def test_a_bill_is_cancelled_only_once_and_with_a_reason(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    discharge(session, admission, at(10, 9))
    final = bill(session, admission)

    with pytest.raises(bills.BillError, match="Say why"):
        bills.cancel_bill(session, bill_id=final.id, reason=" ", entry=entry())
    bills.cancel_bill(session, bill_id=final.id, reason="Wrong", entry=entry())
    with pytest.raises(bills.BillError, match="already cancelled"):
        bills.cancel_bill(session, bill_id=final.id, reason="Wrong", entry=entry())
    with pytest.raises(bills.BillError, match="No such bill"):
        bills.cancel_bill(session, bill_id="missing", reason="Wrong", entry=entry())


def test_a_bill_cannot_be_edited(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    discharge(session, admission, at(10, 9))
    final = bill(session, admission)

    final.total_paise = 1
    with pytest.raises(AppendOnlyError):
        session.flush()


def test_the_refund_after_the_final_bill_settles_the_account(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    pay(session, admission, 5000)
    discharge(session, admission, at(10, 9))
    final = bill(session, admission)

    deposits.refund(session, admission_id=admission.id, amount_paise=-final.balance_paise,
                    mode="Cash", reason="Excess deposit", entry=entry(), device_code="1",
                    today=TODAY, room_gst=ROOM_GST)  # fmt: skip

    assert final.balance_paise == -340_000
    account = deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST)
    assert account.balance_paise == 0


# ---- interim bills ----------------------------------------------------------------------------


def test_interim_bills_have_their_own_series_and_show_the_account_so_far(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10), mode=BillingMode.RUNNING)
    pay(session, admission, 2000)

    first = bill(session, admission, BillKind.INTERIM)
    second = bill(session, admission, BillKind.INTERIM)

    assert (first.number, second.number) == ("S1/26-27/00001", "S1/26-27/00002")
    assert (first.total_paise, first.balance_paise) == (240_000, 40_000)


def test_no_interim_bill_after_discharge_or_for_a_cancelled_admission(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    discharge(session, admission, at(10, 9))

    with pytest.raises(bills.BillError, match="make the final bill"):
        bill(session, admission, BillKind.INTERIM)
    with pytest.raises(bills.BillError, match="No such admission"):
        bills.make_bill(session, admission_id="missing", kind=BillKind.FINAL, entry=entry(),
                        device_code="1", today=TODAY, room_gst=ROOM_GST)  # fmt: skip


def test_the_bill_series_restarts_in_april(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(8, 10), mode=BillingMode.RUNNING)
    bill(session, admission, BillKind.INTERIM)

    april = bill(session, admission, BillKind.INTERIM, today=date(2027, 4, 1))

    assert april.number == "S1/27-28/00001"


# ---- daily posting for running bills ----------------------------------------------------------


def test_daily_posting_covers_running_bills_only_and_is_safe_to_repeat(
    session: Session, ward_beds: list[Bed]
) -> None:
    running = admit(session, ward_beds[0], at(9, 10), number=1, mode=BillingMode.RUNNING)
    at_discharge = admit(session, ward_beds[1], at(9, 10), number=2)

    first = bills.post_running_bills(session, entry=entry())
    again = bills.post_running_bills(session, entry=entry())

    assert (first, again) == (2, 0)  # 9 and 10 December for the running bill
    assert len(charges.lines(session, running.id)) == 2
    assert charges.lines(session, at_discharge.id) == []


def test_lines_for_the_same_item_and_rate_are_grouped() -> None:
    """Grouping keeps every rupee: the groups add up to the lines."""
    from vshms.ipd.models import IpdBillLine

    def line(day: int, kind: str, text: str, rate: int, gst_bp: int = 0) -> IpdBillLine:
        return IpdBillLine(charge_date=date(2026, 12, day), kind=kind, description=text, qty=1,
                           rate_paise=rate, amount_paise=rate, gst_rate_bp=gst_bp,
                           gst_paise=rate * gst_bp // 10_000)  # fmt: skip

    lines = [line(1, "visit", "Doctor's visit", 80_000), line(1, "bed", "Bed: General", 200_000),
             line(2, "bed", "Bed: General", 200_000), line(2, "service", "Syringe pump", 70_000),
             line(3, "bed", "Bed: Private", 350_000, 500), line(3, "bed", "Bed: General", 200_000),
             line(2, "nursing", "Nursing", 30_000)]  # fmt: skip

    groups = bills.grouped(lines)

    assert [(g.description, g.qty) for g in groups] == [
        ("Bed: General", 3), ("Bed: Private", 1), ("Nursing", 1), ("Doctor's visit", 1),
        ("Syringe pump", 1)]  # fmt: skip
    assert (groups[0].first, groups[0].last) == (date(2026, 12, 1), date(2026, 12, 3))
    assert sum(g.amount_paise for g in groups) == sum(x.amount_paise for x in lines)
    assert sum(g.gst_paise for g in groups) == sum(x.gst_paise for x in lines)
