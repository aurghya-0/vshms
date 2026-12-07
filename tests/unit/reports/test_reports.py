"""The Phase 1 reports (vshms.reports.services). Synthetic data only."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tests.unit.billing.test_closing import (
    DAY,
    ROOM_GST,
    at,
    bill,
    deposit,
    entry,
    services_rate,
)
from tests.unit.ipd.conftest import make_patient
from tests.unit.ipd.conftest import ward_beds as ward_beds  # a fixture
from tests.unit.tariff.conftest import card as card  # a fixture
from tests.unit.tariff.test_bills import make as make_stay_bill
from tests.unit.tariff.test_bills import request as stay_request
from vshms.admin.models import Practitioner
from vshms.billing import closing, services
from vshms.billing.services import BillRequest
from vshms.db import make_session_factory, this_device
from vshms.ipd import admissions as adm
from vshms.ipd import charges
from vshms.ipd.models import Admission, Bed, BillingMode, ChargeKind, DischargeKind
from vshms.opd import services as opd
from vshms.patients.models import Patient
from vshms.reports import services as reports
from vshms.tariff import card as tariff

NEXT = DAY + timedelta(days=1)


@pytest.fixture
def patient(session: Session) -> Patient:
    services_rate(session)
    return make_patient(session, 1)


def doctor(session: Session, name: str) -> Practitioner:
    found = Practitioner(full_name=name)
    session.add(found)
    session.flush()
    return found


def opd_bill(session: Session, patient: Patient, when: datetime, doctor_name: str = "",
             received: int | None = None):  # type: ignore[no-untyped-def]  # fmt: skip
    request = BillRequest(patient_id=patient.id, items=[("consult", 1)], discount_paise=0,
                          mode="Cash", received_paise=received,
                          doctor_name=doctor_name)  # fmt: skip
    return services.create_invoice(session, request, device_code="1", now=when.astimezone(UTC),
                                   today=when.date())  # fmt: skip


def admit(session: Session, bed: Bed, when: datetime, number: int = 2,
          doctor_id: str | None = None) -> Admission:  # fmt: skip
    patient = make_patient(session, number)
    return adm.admit(session, patient_id=patient.id, bed_id=bed.id, admitted_at=when,
                     billing_mode=BillingMode.AT_DISCHARGE, entry=entry(when), device_code="1",
                     today=when.date(), doctor_id=doctor_id)  # fmt: skip


def cancel(session: Session, invoice_id: str, when: datetime) -> None:
    services.void_invoice(session, invoice_id, reason="Wrong patient", actor_id="c",
                          now=when.astimezone(UTC))  # fmt: skip


# ---- ranges ---------------------------------------------------------------------------------


def test_a_range_backwards_or_over_a_year_is_refused(session: Session) -> None:
    with pytest.raises(reports.ReportError, match="comes after"):
        reports.census(session, NEXT, DAY)
    with pytest.raises(reports.ReportError, match="a year"):
        reports.census(session, DAY, DAY + timedelta(days=400))


# ---- closings -------------------------------------------------------------------------------


def test_the_manager_sees_every_computers_closing_and_whether_cash_was_counted(
    session: Session, engine: Engine, patient: Patient
) -> None:
    bill(session, patient, at(9))
    closing.close_automatically(session, now=at(22, 1).astimezone(UTC))
    session.commit()
    with make_session_factory(engine, device_id="2")() as other:
        bill(other, other.get(Patient, patient.id), at(10), "UPI")  # type: ignore[arg-type]
        closing.close_day(other, day=DAY, cash_counted_paise=0, reason="", actor_id="cashier",
                          now=at(21).astimezone(UTC), today=DAY)  # fmt: skip
        other.commit()

    rows = reports.closings(session, DAY, DAY)

    assert [(r.computer, r.total_paise, r.automatic, r.counted_paise) for r in rows] == [
        (this_device(session), 50_000, True, None), ("2", 50_000, False, 0),
    ]  # fmt: skip


# ---- collections ----------------------------------------------------------------------------


def test_collections_are_by_hospital_day_computer_and_source(
    session: Session,
    patient: Patient,
    ward_beds: list[Bed],
    card: tariff.Card,
) -> None:
    opd_bill(session, patient, at(9))
    late = opd_bill(session, patient, at(22, 30))  # after 10 pm: the next day's
    stay = admit(session, ward_beds[0], at(8))
    deposit(session, stay, 2000, at(11), "UPI")
    make_stay_bill(session, stay_request(session, card))  # a tariff-card bill, paid in cash
    cancel(session, late.id, at(23))

    rows = reports.collections(session, DAY - timedelta(days=10), NEXT)

    by_key = {(r.day, r.source): (r.cash_paise, r.upi_paise, r.entries) for r in rows}
    assert by_key[(DAY, "OPD bills")] == (50_000, 0, 1)
    assert by_key[(NEXT, "OPD bills")] == (0, 0, 2)  # taken and given back the same night
    assert by_key[(DAY, "IPD deposits and refunds")] == (0, 200_000, 1)
    assert any(r.source == "IPD bills" and r.cash_paise > 0 for r in rows)


def test_collections_add_up_to_what_each_computer_took(
    session: Session, engine: Engine, patient: Patient
) -> None:
    """Invariant: a day's collections equal the sum of every computer's takings that day."""
    bill(session, patient, at(9))
    bill(session, patient, at(12), "Card")
    session.commit()
    with make_session_factory(engine, device_id="2")() as other:
        bill(other, other.get(Patient, patient.id), at(10), "UPI")  # type: ignore[arg-type]
        other.commit()

    rows = reports.collections(session, DAY, DAY)

    devices = (this_device(session), "2")
    taken = sum(closing.takings(session, device_id=d, day=DAY).net for d in devices)
    assert sum(r.total_paise for r in rows) == taken == 150_000
    assert {r.computer for r in rows} == set(devices)


# ---- census ---------------------------------------------------------------------------------


def test_the_census_counts_visits_first_visits_admissions_discharges_and_beds(
    session: Session, patient: Patient, ward_beds: list[Bed]
) -> None:
    dr = doctor(session, "Dr Test One")
    second = make_patient(session, 3)
    earlier = DAY - timedelta(days=5)
    opd.issue_token(session, patient_id=patient.id, doctor=dr, now=at(9, 0, earlier),
                    today=earlier)  # fmt: skip
    opd.issue_token(session, patient_id=patient.id, doctor=dr, now=at(9), today=DAY)
    opd.issue_token(session, patient_id=second.id, doctor=dr, now=at(9, 5), today=DAY)
    staying = admit(session, ward_beds[0], at(8))
    going = admit(session, ward_beds[1], at(7, 0, DAY - timedelta(days=2)), number=4)
    adm.discharge(session, admission_id=going.id, discharged_at=at(15),
                  kind=DischargeKind.NORMAL, entry=entry(at(15)))  # fmt: skip

    [row] = reports.census(session, DAY, DAY)

    assert (row.opd_visits, row.new_patients) == (2, 1)  # the second patient's first visit
    assert (row.admissions, row.discharges, row.in_hospital) == (1, 1, 1)
    assert staying.id  # still in at midnight


def test_a_stay_billed_from_the_tariff_card_counts_in_the_census(
    session: Session,
    card: tariff.Card,
) -> None:
    services_rate(session)
    make_stay_bill(session, stay_request(session, card))  # 01-12-2026 to 04-12-2026

    rows = reports.census(session, date(2026, 12, 1), date(2026, 12, 4))

    assert [(r.admissions, r.discharges, r.in_hospital) for r in rows] == [
        (1, 0, 1), (0, 0, 1), (0, 0, 1), (0, 1, 0),
    ]  # fmt: skip


# ---- doctor-wise revenue --------------------------------------------------------------------


def test_revenue_is_by_doctor_and_leaves_out_cancelled_bills(
    session: Session, patient: Patient, ward_beds: list[Bed]
) -> None:
    dr = doctor(session, "Dr Test One")
    opd_bill(session, patient, at(9), "Dr Test One")
    opd_bill(session, patient, at(10), "Dr Test One")
    gone = opd_bill(session, patient, at(11), "Dr Test One")
    cancel(session, gone.id, at(12))
    opd_bill(session, patient, at(12))
    stay = admit(session, ward_beds[0], at(8), doctor_id=dr.id)
    charges.add_charge(session, admission_id=stay.id, kind=ChargeKind.OTHER,
                       description="Dressing", qty=1, rate_paise=30_000, charge_date=DAY,
                       entry=entry(at(13)))  # fmt: skip

    rows = reports.doctor_revenue(session, DAY, DAY)

    first, last = rows
    assert (first.doctor, first.opd_bills, first.opd_paise, first.ipd_charges_paise) == (
        "Dr Test One", 2, 100_000, 30_000,
    )  # fmt: skip
    assert (last.doctor, last.opd_bills) == (reports.NO_DOCTOR, 1)


# ---- dues -----------------------------------------------------------------------------------


def test_dues_list_part_paid_bills_and_stays_owing_more_than_their_deposits(
    session: Session, patient: Patient, ward_beds: list[Bed]
) -> None:
    opd_bill(session, patient, at(9), received=20_000)  # ₹300 still owed
    opd_bill(session, patient, at(10))  # paid in full
    stay = admit(session, ward_beds[0], at(8, 0, DAY - timedelta(days=2)))
    deposit(session, stay, 500, at(9))

    rows = reports.dues(session, now=at(18).astimezone(UTC), room_gst=ROOM_GST)

    assert [(r.kind, r.owed_paise > 0) for r in rows] == [("IPD stay", True), ("OPD bill", True)]
    bill_row = next(r for r in rows if r.kind == "OPD bill")
    assert (bill_row.billed_paise, bill_row.paid_paise, bill_row.owed_paise) == (
        50_000, 20_000, 30_000,
    )  # fmt: skip
    assert next(r for r in rows if r.kind == "IPD stay").in_hospital
