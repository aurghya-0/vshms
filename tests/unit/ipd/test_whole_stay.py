"""A whole stay entered after the patient has gone (part 6d). Synthetic data only."""

from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.core.audit import AuditEvent
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import charges
from vshms.ipd.models import Bed, BillingMode, DischargeKind

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=INDIA)
OUT = datetime(2026, 12, 4, 11, 0, tzinfo=INDIA)  # the usual discharge time in these tests


def at(day: int, hour: int) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=INDIA)


def entry(*, late: bool = True, reason: str = "From the ward register") -> adm.Entry:
    return adm.Entry("manager-1", NOW, may_enter_late=late, late_reason=reason)


def enter(session: Session, patient_id: str, moves: list[adm.Move], *, out: datetime = OUT,
          **kwargs: object) -> adm.AdmissionState:  # fmt: skip
    kwargs.setdefault("entry", entry())
    admission = adm.enter_stay(session, patient_id=patient_id, moves=moves, discharged_at=out,
                               kind=DischargeKind.NORMAL, device_code="1", today=TODAY,
                               **kwargs)  # type: ignore[arg-type]  # fmt: skip
    return adm.get(session, admission.id)


def test_a_stay_with_a_move_is_entered_in_one_go(session: Session, ward_beds: list[Bed]) -> None:
    patient = make_patient(session, 1)

    moves = [adm.Move(ward_beds[0].id, at(1, 9)), adm.Move(ward_beds[1].id, at(2, 18))]

    stay = enter(session, patient.id, moves)

    assert [(s.bed_id, s.start, s.end) for s in stay.stays] == [
        (ward_beds[0].id, adm.utc(at(1, 9)), adm.utc(at(2, 18))),
        (ward_beds[1].id, adm.utc(at(2, 18)), adm.utc(at(4, 11))),
    ]
    assert stay.discharge is not None and stay.current_bed_id is None
    assert stay.admission.billing_mode == BillingMode.AT_DISCHARGE
    assert stay.admission.late_reason == "From the ward register"
    assert len(charges.expected_days(session, stay.admission.id, as_of=NOW)) == 3  # 1, 2, 3 Dec
    actions = session.scalars(
        select(AuditEvent.action).where(AuditEvent.entity_id == stay.admission.id)
    ).all()
    assert sorted(actions) == ["ipd.admitted", "ipd.discharged", "ipd.transferred"]


def test_a_bed_taken_by_someone_after_the_stay_is_no_obstacle(
    session: Session, ward_beds: list[Bed]
) -> None:
    now_in_bed = make_patient(session, 2)
    adm.admit(session, patient_id=now_in_bed.id, bed_id=ward_beds[0].id,
              admitted_at=at(4, 12), billing_mode=BillingMode.RUNNING, entry=entry(),
              device_code="1", today=TODAY)  # fmt: skip

    stay = enter(session, make_patient(session, 1).id, [adm.Move(ward_beds[0].id, at(2, 9))])

    assert stay.stays[0].end == adm.utc(at(4, 11))


@pytest.mark.parametrize(
    ("other_in", "other_out"),
    [(at(3, 9), None), (at(1, 9), at(2, 12)), (at(3, 9), at(3, 20))],
)
def test_a_bed_someone_else_held_during_the_stay_is_refused(
    session: Session, ward_beds: list[Bed], other_in: datetime, other_out: datetime | None
) -> None:
    other = adm.admit(session, patient_id=make_patient(session, 2).id, bed_id=ward_beds[0].id,
                      admitted_at=other_in, billing_mode=BillingMode.RUNNING, entry=entry(),
                      device_code="1", today=TODAY)  # fmt: skip
    if other_out:
        adm.discharge(session, admission_id=other.id, discharged_at=other_out,
                      kind=DischargeKind.NORMAL, entry=entry())  # fmt: skip

    with pytest.raises(adm.AdmissionError, match="was taken at that time"):
        enter(session, make_patient(session, 1).id, [adm.Move(ward_beds[0].id, at(2, 9))])


def test_the_patient_cannot_be_in_two_stays_at_once(session: Session, ward_beds: list[Bed]) -> None:
    patient = make_patient(session, 1)
    enter(session, patient.id, [adm.Move(ward_beds[0].id, at(1, 9))], out=at(2, 10))

    with pytest.raises(adm.AdmissionError, match="was in hospital at that time"):
        enter(session, patient.id, [adm.Move(ward_beds[1].id, at(2, 9))])
    later = enter(session, patient.id, [adm.Move(ward_beds[1].id, at(3, 9))])  # readmitted

    assert later.discharge is not None


@pytest.mark.parametrize(
    ("moves", "out", "message"),
    [
        ([], at(4, 11), "Choose the bed"),
        ([(0, at(2, 9)), (1, at(1, 9))], at(4, 11), "after the one before"),
        ([(0, at(2, 9))], at(2, 9), "after the one before"),
        ([(0, at(2, 9)), (0, at(3, 9))], at(4, 11), "already in bed G-01"),
        ([(0, at(2, 9))], at(5, 11), "cannot be in the future"),
    ],
)
def test_impossible_stays_are_refused(
    session: Session, ward_beds: list[Bed], moves: list[tuple[int, datetime]], out: datetime,
    message: str,
) -> None:  # fmt: skip
    patient = make_patient(session, 1)

    with pytest.raises(adm.AdmissionError, match=message):
        enter(session, patient.id, [adm.Move(ward_beds[i].id, t) for i, t in moves], out=out)


def test_late_entry_needs_the_permission_and_a_reason(
    session: Session, ward_beds: list[Bed]
) -> None:
    patient = make_patient(session, 1)
    moves = [adm.Move(ward_beds[0].id, at(2, 9))]

    with pytest.raises(adm.AdmissionError, match="Only someone allowed"):
        enter(session, patient.id, moves, entry=entry(late=False))
    with pytest.raises(adm.AdmissionError, match="Say why the admission"):
        enter(session, patient.id, moves, entry=entry(reason=" "))


def test_unknown_patient_doctor_or_kind_is_refused(session: Session, ward_beds: list[Bed]) -> None:
    patient = make_patient(session, 1)
    moves = [adm.Move(ward_beds[0].id, at(2, 9))]

    with pytest.raises(adm.AdmissionError, match="No such patient"):
        enter(session, "nobody", moves)
    with pytest.raises(adm.AdmissionError, match="No such doctor"):
        enter(session, patient.id, moves, doctor_id="nobody")
    with pytest.raises(adm.AdmissionError, match="No such bed"):
        enter(session, patient.id, [adm.Move("nowhere", at(2, 9))])
    with pytest.raises(adm.AdmissionError, match="Choose how the patient left"):
        adm.enter_stay(session, patient_id=patient.id, moves=moves, discharged_at=at(4, 11),
                       kind="flew", entry=entry(), device_code="1", today=TODAY)  # type: ignore[arg-type]  # fmt: skip
