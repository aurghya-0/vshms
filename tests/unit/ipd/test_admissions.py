"""Admit, move, discharge and correct: entered as it happens, or the whole stay entered on the
discharge day (the small-hospital habit). Synthetic data only."""

import json
from datetime import date, datetime, timedelta, timezone
from itertools import pairwise

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import NOW, TODAY, make_patient
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError
from vshms.core.ids import uuid7
from vshms.ipd import admissions as adm
from vshms.ipd import beds
from vshms.ipd.models import Admission, Bed, BillingMode, DischargeKind
from vshms.patients.models import Patient

DESK = adm.Entry(actor_id="nurse-1", now=NOW)
MANAGER = adm.Entry(actor_id="manager-1", now=NOW, may_enter_late=True,
                    late_reason="Entered from the ward register")  # fmt: skip
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def admit(session: Session, patient_no: int, bed: Bed, at: datetime = NOW,
          entry: adm.Entry = DESK, today: date = TODAY) -> Admission:  # fmt: skip
    patient = make_patient(session, patient_no)
    return adm.admit(session, patient_id=patient.id, bed_id=bed.id, admitted_at=at,
                     billing_mode=BillingMode.AT_DISCHARGE, entry=entry, device_code="1",
                     today=today)  # fmt: skip


def actions(session: Session) -> list[str]:
    return [e.action for e in session.scalars(select(audit.AuditEvent))]


# ---- admitting --------------------------------------------------------------------------------


def test_admitting_puts_the_patient_in_the_bed_with_a_device_number(
    session: Session, ward_beds: list[Bed]
) -> None:
    first = admit(session, 1, ward_beds[0])
    second = admit(session, 2, ward_beds[1])

    assert (first.number, second.number) == ("A1/26-27/00001", "A1/26-27/00002")
    assert adm.occupied_beds(session).keys() == {ward_beds[0].id, ward_beds[1].id}
    assert first.late_reason == "" and actions(session)[-1] == "ipd.admitted"


def test_admission_numbers_restart_on_1_april(session: Session, ward_beds: list[Bed]) -> None:
    admit(session, 1, ward_beds[0])

    later = admit(session, 2, ward_beds[1], today=date(2027, 4, 1))

    assert later.number == "A1/27-28/00001"


def test_a_taken_bed_or_an_already_admitted_patient_is_refused(
    session: Session, ward_beds: list[Bed]
) -> None:
    first = admit(session, 1, ward_beds[0])

    with pytest.raises(adm.AdmissionError, match="Bed G-01 is taken"):
        admit(session, 2, ward_beds[0])
    with pytest.raises(adm.AdmissionError, match="already admitted"):
        adm.admit(
            session, patient_id=first.patient_id, bed_id=ward_beds[1].id, admitted_at=NOW,
            billing_mode=BillingMode.RUNNING, entry=DESK, device_code="1", today=TODAY,
        )  # fmt: skip


def test_an_out_of_service_bed_a_missing_patient_or_doctor_is_refused(
    session: Session, ward_beds: list[Bed]
) -> None:
    ward_beds[2].active = False
    patient = make_patient(session, 9)
    common = {"admitted_at": NOW, "billing_mode": BillingMode.RUNNING, "entry": DESK,
              "device_code": "1", "today": TODAY}  # fmt: skip

    with pytest.raises(adm.AdmissionError, match="out of service"):
        admit(session, 1, ward_beds[2])
    with pytest.raises(adm.AdmissionError, match="No such patient"):
        adm.admit(session, patient_id="missing", bed_id=ward_beds[0].id, **common)  # type: ignore[arg-type]
    with pytest.raises(adm.AdmissionError, match="No such doctor"):
        adm.admit(session, patient_id=patient.id, bed_id=ward_beds[0].id, doctor_id="missing",
                  **common)  # type: ignore[arg-type]  # fmt: skip
    with pytest.raises(adm.AdmissionError, match="No such bed"):
        adm.admit(session, patient_id=patient.id, bed_id="missing", **common)  # type: ignore[arg-type]
    with pytest.raises(adm.AdmissionError, match="letters and digits"):
        adm.admit(session, patient_id=patient.id, bed_id=ward_beds[0].id,
                  **{**common, "device_code": "1/"})  # type: ignore[arg-type]  # fmt: skip


# ---- times: future, a little late, late -------------------------------------------------------


def test_a_time_in_the_future_is_refused_but_small_clock_drift_is_allowed(
    session: Session, ward_beds: list[Bed]
) -> None:
    with pytest.raises(adm.AdmissionError, match="cannot be in the future"):
        admit(session, 1, ward_beds[0], at=NOW + 10 * timedelta(minutes=1))

    admission = admit(session, 2, ward_beds[0], at=NOW + timedelta(minutes=1))

    assert admission.late_reason == ""


def test_up_to_half_an_hour_late_counts_as_entered_as_it_happened(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, 1, ward_beds[0], at=NOW - timedelta(minutes=29))

    assert admission.late_reason == ""


def test_entering_a_stay_late_needs_the_permission_and_a_reason(
    session: Session, ward_beds: list[Bed]
) -> None:
    three_days_ago = NOW - 3 * DAY

    with pytest.raises(adm.AdmissionError, match="administrator or manager"):
        admit(session, 1, ward_beds[0], at=three_days_ago)
    with pytest.raises(adm.AdmissionError, match="Say why"):
        admit(session, 2, ward_beds[0], at=three_days_ago,
              entry=adm.Entry("manager-1", NOW, may_enter_late=True, late_reason="  "))  # fmt: skip
    admission = admit(session, 3, ward_beds[0], at=three_days_ago, entry=MANAGER)

    assert admission.late_reason == "Entered from the ward register"
    assert adm.utc(admission.admitted_at) == three_days_ago
    late_events = [e for e in session.scalars(select(audit.AuditEvent))
                   if e.action == "ipd.admitted"]  # fmt: skip
    assert json.loads(late_events[-1].detail)["late"] == 1


def test_the_whole_stay_can_be_entered_on_the_discharge_day(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, 1, ward_beds[0], at=NOW - 3 * DAY, entry=MANAGER)

    adm.transfer(session, admission_id=admission.id, bed_id=ward_beds[1].id,
                 moved_at=NOW - 2 * DAY, entry=MANAGER)  # fmt: skip
    adm.discharge(session, admission_id=admission.id, discharged_at=NOW - HOUR,
                  kind=DischargeKind.NORMAL, entry=MANAGER)  # fmt: skip

    stays = adm.get(session, admission.id).stays
    assert [(s.bed_id, s.start, s.end) for s in stays] == [
        (ward_beds[0].id, NOW - 3 * DAY, NOW - 2 * DAY),
        (ward_beds[1].id, NOW - 2 * DAY, NOW - HOUR),
    ]
    assert adm.occupied_beds(session) == {}


def test_a_late_stay_may_not_overlap_someone_else_in_the_same_bed(
    session: Session, ward_beds: list[Bed]
) -> None:
    earlier = admit(session, 1, ward_beds[0], at=NOW - 4 * DAY, entry=MANAGER)
    adm.discharge(session, admission_id=earlier.id, discharged_at=NOW - 2 * DAY,
                  kind=DischargeKind.NORMAL, entry=MANAGER)  # fmt: skip

    with pytest.raises(adm.AdmissionError, match="taken from that time"):
        admit(session, 2, ward_beds[0], at=NOW - 3 * DAY, entry=MANAGER)
    after = admit(session, 3, ward_beds[0], at=NOW - 2 * DAY, entry=MANAGER)

    assert after.number.endswith("00002")


def test_a_patient_cannot_be_entered_late_into_a_time_they_were_already_in_hospital(
    session: Session, ward_beds: list[Bed]
) -> None:
    first = admit(session, 1, ward_beds[0], at=NOW - 4 * DAY, entry=MANAGER)
    adm.discharge(session, admission_id=first.id, discharged_at=NOW - 2 * DAY,
                  kind=DischargeKind.NORMAL, entry=MANAGER)  # fmt: skip

    with pytest.raises(adm.AdmissionError, match="was in hospital at that time"):
        adm.admit(session, patient_id=first.patient_id, bed_id=ward_beds[1].id,
                  admitted_at=NOW - 3 * DAY, billing_mode=BillingMode.AT_DISCHARGE,
                  entry=MANAGER, device_code="1", today=TODAY)  # fmt: skip
    again = adm.admit(session, patient_id=first.patient_id, bed_id=ward_beds[1].id,
                      admitted_at=NOW, billing_mode=BillingMode.RUNNING, entry=DESK,
                      device_code="1", today=TODAY)  # fmt: skip

    assert again.billing_mode == "running"


# ---- transfers and discharge ------------------------------------------------------------------


def test_a_transfer_frees_the_old_bed(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, 1, ward_beds[0], at=NOW - HOUR, entry=MANAGER)

    adm.transfer(session, admission_id=admission.id, bed_id=ward_beds[1].id, moved_at=NOW,
                 entry=DESK)  # fmt: skip

    assert adm.occupied_beds(session).keys() == {ward_beds[1].id}
    admit(session, 2, ward_beds[0])  # the old bed can be given out again


def test_bad_transfers_are_refused(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, 1, ward_beds[0], at=NOW - HOUR, entry=MANAGER)
    admit(session, 2, ward_beds[2], at=NOW - HOUR, entry=MANAGER)

    with pytest.raises(adm.AdmissionError, match="already in bed G-01"):
        adm.transfer(session, admission_id=admission.id, bed_id=ward_beds[0].id, moved_at=NOW,
                     entry=DESK)  # fmt: skip
    with pytest.raises(adm.AdmissionError, match="later than the patient's last bed move"):
        adm.transfer(session, admission_id=admission.id, bed_id=ward_beds[1].id,
                     moved_at=NOW - 2 * HOUR, entry=MANAGER)  # fmt: skip
    with pytest.raises(adm.AdmissionError, match="Bed G-03 is taken"):
        adm.transfer(session, admission_id=admission.id, bed_id=ward_beds[2].id, moved_at=NOW,
                     entry=DESK)  # fmt: skip
    with pytest.raises(adm.AdmissionError, match="No such admission"):
        adm.transfer(session, admission_id="missing", bed_id=ward_beds[1].id, moved_at=NOW,
                     entry=DESK)  # fmt: skip


def test_discharge_frees_the_bed_and_closes_the_admission(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, 1, ward_beds[0], at=NOW - HOUR, entry=MANAGER)

    adm.discharge(session, admission_id=admission.id, discharged_at=NOW,
                  kind=DischargeKind.LAMA, entry=DESK)  # fmt: skip

    state = adm.get(session, admission.id)
    assert state.discharge is not None and state.discharge.kind == "lama"
    assert state.current_bed_id is None and adm.current(session) == []
    with pytest.raises(adm.AdmissionError, match="has been discharged"):
        adm.transfer(session, admission_id=admission.id, bed_id=ward_beds[1].id, moved_at=NOW,
                     entry=DESK)  # fmt: skip
    with pytest.raises(adm.AdmissionError, match="has been discharged"):
        adm.discharge(session, admission_id=admission.id, discharged_at=NOW,
                      kind=DischargeKind.NORMAL, entry=DESK)  # fmt: skip


def test_a_discharge_must_follow_the_last_move_and_say_how_the_patient_left(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, 1, ward_beds[0])

    with pytest.raises(adm.AdmissionError, match="later than the patient's last bed move"):
        adm.discharge(session, admission_id=admission.id, discharged_at=NOW,
                      kind=DischargeKind.NORMAL, entry=DESK)  # fmt: skip
    with pytest.raises(adm.AdmissionError, match="how the patient left"):
        adm.discharge(session, admission_id=admission.id,
                      discharged_at=NOW + timedelta(minutes=1), kind="vanished",  # type: ignore[arg-type]
                      entry=DESK)  # fmt: skip


# ---- corrections ------------------------------------------------------------------------------


def test_a_mistaken_admission_is_cancelled_with_a_reason_and_frees_the_bed(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, 1, ward_beds[0])

    with pytest.raises(adm.AdmissionError, match="Say why"):
        adm.cancel_admission(session, admission_id=admission.id, reason=" ", entry=MANAGER)
    adm.cancel_admission(session, admission_id=admission.id, reason="Wrong patient",
                         entry=MANAGER)  # fmt: skip

    assert adm.current(session) == []
    assert session.get(Admission, admission.id) is not None  # kept on record
    with pytest.raises(adm.AdmissionError, match="No such admission"):
        adm.get(session, admission.id)
    assert "ipd.admission.voided" in actions(session)


def test_undoing_a_transfer_puts_the_patient_back_if_the_old_bed_is_free(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, 1, ward_beds[0], at=NOW - HOUR, entry=MANAGER)
    with pytest.raises(adm.AdmissionError, match="no transfer to undo"):
        adm.undo_last_transfer(session, admission_id=admission.id, reason="x", entry=DESK)
    adm.transfer(session, admission_id=admission.id, bed_id=ward_beds[1].id, moved_at=NOW,
                 entry=DESK)  # fmt: skip
    other = admit(session, 2, ward_beds[0])

    with pytest.raises(adm.AdmissionError, match="Bed G-01 is taken"):
        adm.undo_last_transfer(session, admission_id=admission.id, reason="Wrong bed",
                               entry=DESK)  # fmt: skip
    adm.cancel_admission(session, admission_id=other.id, reason="Wrong patient", entry=MANAGER)
    adm.undo_last_transfer(session, admission_id=admission.id, reason="Wrong bed", entry=DESK)

    assert adm.get(session, admission.id).current_bed_id == ward_beds[0].id


def test_undoing_a_discharge_reopens_the_admission_unless_the_bed_was_given_out(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, 1, ward_beds[0], at=NOW - HOUR, entry=MANAGER)
    with pytest.raises(adm.AdmissionError, match="has not been discharged"):
        adm.undo_discharge(session, admission_id=admission.id, reason="x", entry=DESK)
    adm.discharge(session, admission_id=admission.id, discharged_at=NOW,
                  kind=DischargeKind.NORMAL, entry=DESK)  # fmt: skip
    newcomer = admit(session, 2, ward_beds[0], at=NOW + timedelta(minutes=1))

    with pytest.raises(adm.AdmissionError, match="Bed G-01 is taken"):
        adm.undo_discharge(session, admission_id=admission.id, reason="Not yet", entry=DESK)
    adm.cancel_admission(session, admission_id=newcomer.id, reason="Wrong bed", entry=MANAGER)
    adm.undo_discharge(session, admission_id=admission.id, reason="Not yet", entry=DESK)

    assert adm.get(session, admission.id).current_bed_id == ward_beds[0].id


def test_admission_rows_cannot_be_edited(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, 1, ward_beds[0])

    admission.billing_mode = BillingMode.RUNNING
    with pytest.raises(AppendOnlyError):
        session.flush()


def test_two_computers_giving_out_the_same_bed_offline_shows_as_a_conflict(
    session: Session, ward_beds: list[Bed]
) -> None:
    first = admit(session, 1, ward_beds[0])
    second = make_patient(session, 2)
    # What a sync would bring in from the other computer: no check could run there.
    session.add(Admission(id="other-device", number="A2/26-27/00001", patient_id=second.id,
                          admitted_at=NOW, billing_mode="running", entered_at=NOW))  # fmt: skip
    session.flush()
    session.add(adm.BedMove(admission_id="other-device", bed_id=ward_beds[0].id, moved_at=NOW,
                            entered_at=NOW))  # fmt: skip
    session.flush()

    conflicts = adm.bed_conflicts(session)

    assert {s.admission.id for s in conflicts[ward_beds[0].id]} == {first.id, "other-device"}


@settings(max_examples=40, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture])  # fmt: skip
@given(st.lists(st.tuples(st.integers(1, 200), st.integers(1, 200) | st.none()),
                min_size=1, max_size=8))  # fmt: skip
def test_a_bed_never_holds_two_patients_however_stays_are_entered(
    session: Session, ward_beds: list[Bed], attempts: list[tuple[int, int | None]]
) -> None:
    """Invariant: whatever stays are entered late, in any order, the live stays in one bed never
    overlap in time (an open stay overlaps everything after its start)."""
    # Hypothesis reuses the session across examples, so each example gets its own bed.
    ward = beds.add_ward(session, name=f"Ward {uuid7()}"[:60], actor_id="a", now=NOW)
    (bed,) = beds.add_beds(session, ward_id=ward.id, first_label="1", count=1, room="",
                           category_id=ward_beds[0].category_id, actor_id="a", now=NOW)  # fmt: skip
    for start_hours_ago, length in attempts:
        start = NOW - timedelta(hours=start_hours_ago)
        patients = session.scalar(select(func.count()).select_from(Patient)) or 0
        try:
            row = admit(session, patients + 1, bed, at=start, entry=MANAGER)
        except adm.AdmissionError:
            continue
        if length is not None and start + timedelta(hours=length) <= NOW:
            adm.discharge(session, admission_id=row.id,
                          discharged_at=start + timedelta(hours=length),
                          kind=DischargeKind.NORMAL, entry=MANAGER)  # fmt: skip

    stays = sorted(
        (s for state in adm._live(session) for s in state.stays if s.bed_id == bed.id),
        key=lambda s: s.start,
    )
    for before, after in pairwise(stays):
        assert before.end is not None and before.end <= after.start


def test_an_indian_time_is_stored_as_the_same_moment(
    session: Session, ward_beds: list[Bed]
) -> None:
    """SQLite drops the time zone without converting, so times are stored in UTC."""
    india = timezone(timedelta(hours=5, minutes=30))
    nine_pm = datetime(2026, 12, 4, 15, 0, tzinfo=india)  # 09:30 UTC, half an hour before NOW
    admission = admit(session, 1, ward_beds[0], at=nine_pm)
    session.commit()
    session.expire_all()

    stored = session.get(Admission, admission.id)

    assert stored is not None and adm.utc(stored.admitted_at) == nine_pm
    assert adm.get(session, admission.id).stays[0].start == nine_pm
