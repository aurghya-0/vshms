"""The OPD consultation services (vshms.opd.consult, docs/OPD.md). Synthetic data only."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError
from vshms.db import Base
from vshms.opd import consult, demo_seed, services
from vshms.opd.consult import ConsultError, ConsultInput, LineInput, TriageReading
from vshms.opd.models import Consult, QueueToken, RxLine, Status, Triage
from vshms.patients.models import Patient

NOW = datetime(2026, 12, 3, 6, 12, tzinfo=UTC)
TODAY = date(2026, 12, 3)
ASSISTANT = "assistant-user-id"


@pytest.fixture
def seeded(session: Session) -> Session:
    Base.metadata.create_all(session.get_bind())
    demo_seed.seed(session, NOW, "KM", "1")
    session.commit()
    return session


def rao(session: Session) -> Practitioner:
    return session.scalars(select(Practitioner).where(Practitioner.full_name == "Dr. A. Rao")).one()


def patient(session: Session, uhid: str = "KM1-000812") -> Patient:
    return session.scalars(select(Patient).where(Patient.uhid == uhid)).one()


@pytest.fixture
def token(seeded: Session) -> QueueToken:
    issued = services.issue_token(seeded, patient_id=patient(seeded).id, doctor=rao(seeded),
                                  now=NOW, today=TODAY)  # fmt: skip
    seeded.commit()
    return issued


PARACETAMOL = LineInput(
    generic="Paracetamol", strength="500 mg", form="tablet", dose="1-0-1 x5d AF"
)


def sign(session: Session, token: QueueToken, **given: object) -> consult.Signed:
    values: dict[str, object] = {"diagnosis": "Test viral fever", "lines": [PARACETAMOL]}
    values.update(given)
    return consult.sign(session, token_id=token.id, practitioner_id=rao(session).id,
                        given=ConsultInput(**values), actor_id=ASSISTANT, now=NOW)  # type: ignore[arg-type]  # fmt: skip


# ---- triage -------------------------------------------------------------------------------------


def test_triage_vitals_are_recorded_with_bmi_and_audited(
    seeded: Session, token: QueueToken
) -> None:
    reading = TriageReading(systolic=124, diastolic=82, pulse=78, temp_c10=372, spo2=98,
                            weight_g=62_500, height_mm=1_650)  # fmt: skip

    row = consult.record_triage(seeded, token_id=token.id, reading=reading, actor_id="", now=NOW)

    assert (row.patient_id, row.systolic, row.weight_g) == (token.patient_id, 124, 62_500)
    assert consult.bmi(row.weight_g, row.height_mm) == Decimal("23.0")
    last = seeded.scalars(select(audit.AuditEvent.action).order_by(audit.AuditEvent.seq.desc()))
    assert last.first() == "opd.triage.recorded"


def test_a_corrected_triage_replaces_the_first_on_screen_and_keeps_it(
    seeded: Session, token: QueueToken
) -> None:
    first = consult.record_triage(seeded, token_id=token.id, reading=TriageReading(pulse=180),
                                  actor_id="", now=NOW)  # fmt: skip

    second = consult.record_triage(seeded, token_id=token.id, reading=TriageReading(pulse=80),
                                   actor_id="", now=NOW + timedelta(minutes=1))  # fmt: skip

    assert second.replaces_id == first.id
    assert consult.latest_triage(seeded, token.id) is second
    assert seeded.get(Triage, first.id).pulse == 180  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("reading", "words"),
    [(TriageReading(), "at least one"), (TriageReading(pulse=400), "pulse"),
     (TriageReading(systolic=120), "both blood pressure"),
     (TriageReading(systolic=80, diastolic=90), "diastolic pressure must be lower"),
     (TriageReading(weight_g=100), "weight"), (TriageReading(spo2=101), "SpO2")],
)  # fmt: skip
def test_impossible_triage_values_are_refused(
    seeded: Session, token: QueueToken, reading: TriageReading, words: str
) -> None:
    with pytest.raises(ConsultError, match=words):
        consult.record_triage(seeded, token_id=token.id, reading=reading, actor_id="", now=NOW)


def test_bmi_needs_both_weight_and_height() -> None:
    assert consult.bmi(60_000, None) is None and consult.bmi(None, 1_600) is None


# ---- signing ------------------------------------------------------------------------------------


def test_signing_keeps_doctor_and_typist_reads_the_dose_and_moves_the_patient_to_billing(
    seeded: Session, token: QueueToken
) -> None:
    signed = sign(seeded, token, follow_up_on=TODAY + timedelta(days=7))

    assert signed.consult.practitioner_id == rao(seeded).id
    assert signed.consult.entered_by_id == ASSISTANT and signed.consult.version == 1
    line = signed.lines[0]
    assert (line.generic, line.slots, line.duration, line.food, line.quantity) == (
        "Paracetamol",
        "1-0-1",
        5,
        "AF",
        10,
    )
    assert token.status == Status.TO_BILLING.value
    event = seeded.scalars(select(audit.AuditEvent).order_by(audit.AuditEvent.seq.desc())).first()
    assert event is not None and event.action == "opd.consult.signed"
    assert "Paracetamol" not in event.detail and "fever" not in event.detail  # ids only


def test_a_quantity_the_doctor_gives_wins_and_sos_has_none_by_itself(
    seeded: Session, token: QueueToken
) -> None:
    lines = [LineInput(generic="Test drug A", dose="BD x5d", quantity=12),
             LineInput(generic="Test drug B", dose="SOS")]  # fmt: skip

    signed = sign(seeded, token, lines=lines)

    assert [line.quantity for line in signed.lines] == [12, None]


@pytest.mark.parametrize(
    ("given", "words"),
    [({"lines": [LineInput(generic="", dose="OD")]}, "generic name"),
     ({"lines": [LineInput(generic="Test drug", dose="1-0-1 daily")]}, "Test drug.*DAILY"),
     ({"lines": [LineInput(generic="Test drug", dose="OD", quantity=0)]}, "quantity"),
     ({"diagnosis": "", "lines": []}, "Write something"),
     ({"follow_up_on": TODAY}, "after today"),
     ({"lines": [PARACETAMOL] * 31}, "30 medicines"),
     ({"advice": "x" * 4001}, "too long")],
)  # fmt: skip
def test_a_consultation_that_cannot_be_read_is_refused(
    seeded: Session, token: QueueToken, given: dict[str, object], words: str
) -> None:
    with pytest.raises(ConsultError, match=words):
        sign(seeded, token, **given)

    assert seeded.scalars(select(Consult)).all() == []


def test_a_visit_is_signed_once_then_changed_by_a_new_version(
    seeded: Session, token: QueueToken
) -> None:
    first = sign(seeded, token)

    with pytest.raises(ConsultError, match="change it instead"):
        sign(seeded, token)
    second = consult.amend(seeded, consult_id=first.consult.id, reason="Test dose corrected",
                           given=ConsultInput(diagnosis="Test viral fever", lines=[
                               LineInput(generic="Paracetamol", dose="1-1-1 x3d AF")]),
                           actor_id="doctor-user", now=NOW + timedelta(minutes=5))  # fmt: skip

    assert (second.consult.version, second.consult.supersedes_id) == (2, first.consult.id)
    assert second.consult.change_reason == "Test dose corrected"
    assert consult.current_for_token(seeded, token.id) is second.consult
    assert [ln.slots for ln in consult.lines_of(seeded, first.consult.id)] == ["1-0-1"]
    assert [ln.slots for ln in consult.lines_of(seeded, second.consult.id)] == ["1-1-1"]


def test_only_the_newest_version_can_be_changed_and_a_reason_is_needed(
    seeded: Session, token: QueueToken
) -> None:
    first = sign(seeded, token)
    given = ConsultInput(diagnosis="Test")

    with pytest.raises(ConsultError, match="Say why"):
        consult.amend(seeded, consult_id=first.consult.id, given=given, reason=" ",
                      actor_id="", now=NOW)  # fmt: skip
    consult.amend(seeded, consult_id=first.consult.id, given=given, reason="Test", actor_id="",
                  now=NOW)  # fmt: skip
    with pytest.raises(ConsultError, match="newer version"):
        consult.amend(seeded, consult_id=first.consult.id, given=given, reason="Test",
                      actor_id="", now=NOW)  # fmt: skip


def test_signed_records_cannot_be_edited_in_place(seeded: Session, token: QueueToken) -> None:
    signed = sign(seeded, token)
    seeded.commit()

    signed.consult.diagnosis = "Test changed"
    with pytest.raises(AppendOnlyError):
        seeded.flush()
    seeded.rollback()
    signed.lines[0].dose = "OD"
    with pytest.raises(AppendOnlyError):
        seeded.flush()


def test_an_inactive_doctor_cannot_be_chosen(seeded: Session, token: QueueToken) -> None:
    rao(seeded).active = False

    with pytest.raises(ConsultError, match="Choose the doctor"):
        sign(seeded, token)


# ---- what the doctor's screen needs -------------------------------------------------------------


def test_repeat_last_prescription_and_history_show_newest_versions(
    seeded: Session, token: QueueToken
) -> None:
    first = sign(seeded, token)
    consult.amend(seeded, consult_id=first.consult.id, reason="Test",
                  given=ConsultInput(lines=[LineInput(generic="Cetirizine", dose="0-0-1 x5d")]),
                  actor_id="", now=NOW)  # fmt: skip

    lines = consult.last_prescription(seeded, token.patient_id)
    shown = consult.history(seeded, token.patient_id)

    assert [ln.generic for ln in lines] == ["Cetirizine"]
    assert [c.version for c in shown] == [2]


def test_favourite_diagnoses_are_the_doctors_most_used(seeded: Session) -> None:
    doctor = rao(seeded)
    uhids = ["KM1-000812", "KM1-000813", "KM1-002140", "KM1-000390"]  # none in today's queue
    for uhid, diagnosis in zip(uhids, ["Test fever", "Test cough", "Test fever", ""], strict=True):
        tok = services.issue_token(seeded, patient_id=patient(seeded, uhid).id, doctor=doctor,
                                   now=NOW, today=TODAY)  # fmt: skip
        consult.sign(seeded, token_id=tok.id, practitioner_id=doctor.id, actor_id="", now=NOW,
                     given=ConsultInput(diagnosis=diagnosis, lines=[PARACETAMOL]))  # fmt: skip

    assert consult.favourite_diagnoses(seeded, doctor.id) == ["Test fever", "Test cough"]


@pytest.mark.parametrize(
    ("allergy", "terms"),
    [("Penicillin, Sulfa", ["penicillin", "sulfa"]), ("NKDA", []), ("nil", []),
     ("aspirin and ibuprofen; dust", ["aspirin", "ibuprofen", "dust"]), ("", [])],
)  # fmt: skip
def test_allergy_terms_are_read_from_the_record(allergy: str, terms: list[str]) -> None:
    assert consult.allergy_terms(allergy) == terms


def test_a_medicine_matching_a_recorded_allergy_is_named_as_a_warning(
    seeded: Session, token: QueueToken
) -> None:
    patient(seeded).allergy = "Amoxicillin; dust"
    lines = [LineInput(generic="Amoxicillin", dose="TDS x5d"), PARACETAMOL]

    warnings = consult.allergy_warnings(seeded, token.patient_id, lines)

    assert warnings == ["Amoxicillin (amoxicillin)"]
    assert sign(seeded, token, lines=lines).consult is not None  # a warning, never a block


def test_rx_lines_belong_to_one_version(seeded: Session, token: QueueToken) -> None:
    sign(seeded, token)

    assert len(seeded.scalars(select(RxLine)).all()) == 1


def test_a_stored_line_reads_back_into_the_same_words(seeded: Session, token: QueueToken) -> None:
    lines = [LineInput(generic="Test drug A", dose="½-0-½ x2w BF"),
             LineInput(generic="Test drug B", dose="SOS"), PARACETAMOL]  # fmt: skip
    signed = sign(seeded, token, lines=lines)
    seeded.commit()
    seeded.expire_all()

    stored = consult.lines_of(seeded, signed.consult.id)

    assert [consult.instructions(line, str) for line in stored] == [
        ["morning ½", "night ½", "for 2 weeks", "before food"],
        ["only when needed"],
        ["morning 1", "night 1", "for 5 days", "after food"],
    ]
