"""One patient's page gathers their visits, bills and admissions (synthetic data)."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import NOW, TODAY, make_patient
from vshms.admin.models import Practitioner
from vshms.billing.models import Invoice, InvoiceVoid
from vshms.ipd import admissions as adm
from vshms.ipd import beds
from vshms.ipd.models import BillingMode, DischargeKind
from vshms.opd.models import QueueToken
from vshms.patients import profile
from vshms.patients.models import Patient


def token(session: Session, patient: Patient, day: date, label: str) -> None:
    doctor = Practitioner(full_name="Dr Test Doctor")
    session.add(doctor)
    session.flush()
    session.add(QueueToken(token=label, queue_date=day, patient_id=patient.id,
                           practitioner_id=doctor.id, issued_at=NOW))  # fmt: skip
    session.flush()


def bill(session: Session, patient: Patient, number: str, day: date, paise: int) -> Invoice:
    row = Invoice(number=number, invoice_date=day, created=NOW, patient_id=patient.id,
                  subtotal_paise=paise, net_paise=paise)  # fmt: skip
    session.add(row)
    session.flush()
    return row


def admit(session: Session, patient: Patient, label: str, when: datetime) -> str:
    category = beds.add_category(session, name=f"Cat {label}", icu=False,
                                 rates=beds.Rates(80_000), actor_id="a", now=NOW)  # fmt: skip
    ward = beds.add_ward(session, name=f"Ward {label}", actor_id="a", now=NOW)
    (bed,) = beds.add_beds(session, ward_id=ward.id, first_label=label, count=1, room="",
                           category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
    return adm.admit(session, patient_id=patient.id, bed_id=bed.id, admitted_at=when,
                     billing_mode=BillingMode.RUNNING, entry=adm.Entry("a", NOW, True, "Late"),
                     device_code="1", today=TODAY).id  # fmt: skip


def test_an_unknown_uhid_has_no_profile(session: Session) -> None:
    assert profile.profile(session, "KM1-999999", TODAY) is None


def test_the_profile_lists_visits_and_bills_newest_first(session: Session) -> None:
    patient = make_patient(session, 1)
    other = make_patient(session, 2)
    token(session, patient, date(2026, 11, 2), "A-03")
    token(session, patient, date(2026, 12, 1), "A-07")
    token(session, other, date(2026, 12, 1), "A-08")
    first = bill(session, patient, "R1/26-27/00001", date(2026, 11, 2), 50_000)
    bill(session, patient, "R1/26-27/00009", date(2026, 12, 1), 30_000)
    session.add(InvoiceVoid(invoice_id=first.id, reason="Wrong service", voided_at=NOW))
    session.flush()

    found = profile.profile(session, patient.uhid, TODAY)

    assert found is not None
    assert [v.token for v in found.visits] == ["A-07", "A-03"]
    assert found.visits[0].doctor == "Dr Test Doctor"
    assert [(b.number, b.cancelled) for b in found.bills] == [
        ("R1/26-27/00009", False), ("R1/26-27/00001", True)]  # fmt: skip
    assert found.age == "40 Y"


def test_admissions_show_discharge_and_leave_out_cancelled_ones(session: Session) -> None:
    patient = make_patient(session, 1)
    earlier = admit(session, patient, "G-01", datetime(2026, 11, 1, 4, 0, tzinfo=UTC))
    out = datetime(2026, 11, 3, 6, 0, tzinfo=UTC)
    adm.discharge(session, admission_id=earlier, discharged_at=out, kind=DischargeKind.NORMAL,
                  entry=adm.Entry("a", NOW, True, "Late"))  # fmt: skip
    mistaken = admit(session, patient, "G-02", datetime(2026, 12, 2, 4, 0, tzinfo=UTC))
    adm.cancel_admission(session, admission_id=mistaken, reason="Wrong patient",
                         entry=adm.Entry("a", NOW))  # fmt: skip
    now_in = admit(session, patient, "G-03", datetime(2026, 12, 3, 4, 0, tzinfo=UTC))

    found = profile.profile(session, patient.uhid, TODAY)

    assert found is not None
    assert [s.id for s in found.stays] == [now_in, earlier]
    assert found.stays[0].discharged_at is None
    assert found.stays[1].discharged_at == out


@pytest.mark.parametrize(("number", "shown"), [
    ("12-3456-7890-1234", "••••••••••1234"), ("1234", "1234"), ("98 7654", "••7654")])  # fmt: skip
def test_id_numbers_are_masked_but_the_last_four(number: str, shown: str) -> None:
    assert profile.masked(number) == shown


def test_the_abha_number_is_masked_on_the_profile(session: Session) -> None:
    patient = make_patient(session, 1)
    patient.abha = "12-3456-7890-1234"
    session.flush()

    found = profile.profile(session, patient.uhid, TODAY)

    assert found is not None and found.abha == "••••••••••1234"
