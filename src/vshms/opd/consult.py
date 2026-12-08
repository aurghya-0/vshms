"""The OPD consultation (docs/OPD.md): triage vitals, signing a consultation with its
prescription, changing it after signing (a new version), and what the doctor's screen needs.

Everything here is a clinical record and append-only. Services take a ``Session``, flush and
audit, and never commit.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.billing.models import Invoice, InvoiceVoid
from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.opd.models import Consult, QueueToken, RxLine, Status, Triage
from vshms.patients.models import Patient
from vshms.prescriptions import shorthand

# What can be measured at all; outside this is a typing mistake. The same limits as IPD vitals
# (vshms.nursing.vitals.PLAUSIBLE) for what both record. Not clinical alert thresholds.
PLAUSIBLE: dict[str, tuple[int, int]] = {
    "systolic": (40, 300),
    "diastolic": (20, 200),
    "pulse": (10, 300),
    "temp_c10": (250, 450),
    "spo2": (20, 100),
    "weight_g": (300, 300_000),
    "height_mm": (300, 2_500),
}
NAMES = {
    "systolic": "systolic pressure", "diastolic": "diastolic pressure", "pulse": "pulse",
    "temp_c10": "temperature", "spo2": "SpO2", "weight_g": "weight", "height_mm": "height",
}  # fmt: skip
MAX_LINES = 30
MAX_TEXT = 4_000


class ConsultError(Exception):
    """The consultation or triage was refused; the message says why in plain words."""


# ---- triage -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class TriageReading:
    systolic: int | None = None
    diastolic: int | None = None
    pulse: int | None = None
    temp_c10: int | None = None
    spo2: int | None = None
    weight_g: int | None = None
    height_mm: int | None = None


def bmi(weight_g: int | None, height_mm: int | None) -> Decimal | None:
    """Body-mass index to one decimal place, when both are known."""
    if not weight_g or not height_mm:
        return None
    metres = Decimal(height_mm) / 1000
    return (Decimal(weight_g) / 1000 / (metres * metres)).quantize(Decimal("0.1"))


def _check_triage(reading: TriageReading) -> None:
    values = {k: getattr(reading, k) for k in PLAUSIBLE}
    if all(v is None for v in values.values()):
        raise ConsultError("Enter at least one reading")
    for key, value in values.items():
        low, high = PLAUSIBLE[key]
        if value is not None and not low <= value <= high:
            raise ConsultError(f"Check the {NAMES[key]}: it is outside what can be measured")
    if (reading.systolic is None) != (reading.diastolic is None):
        raise ConsultError("Enter both blood pressure numbers, or neither")
    if reading.systolic is not None and reading.diastolic is not None \
            and reading.diastolic >= reading.systolic:  # fmt: skip
        raise ConsultError("The diastolic pressure must be lower than the systolic")


def record_triage(
    session: Session, *, token_id: str, reading: TriageReading, actor_id: str, now: datetime,
) -> Triage:  # fmt: skip
    """Record vitals for a patient in today's queue. A second set replaces the first on screen
    (the first stays in the history)."""
    token = session.get(QueueToken, token_id)
    if token is None:
        raise ConsultError("This token is not in the queue")
    _check_triage(reading)
    earlier = latest_triage(session, token_id)
    row = Triage(token_id=token.id, patient_id=token.patient_id, taken_at=now,
                 replaces_id=earlier.id if earlier else None, entered_by_id=actor_id,
                 **{k: getattr(reading, k) for k in PLAUSIBLE})  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="opd.triage.recorded", now=now, actor_id=actor_id,
                 entity_type="patient", entity_id=token.patient_id,
                 detail={"triage": row.id, "token": token.id})  # fmt: skip
    return row


def latest_triage(session: Session, token_id: str) -> Triage | None:
    return session.scalars(
        select(Triage).where(Triage.token_id == token_id)
        .order_by(Triage.taken_at.desc(), Triage.created_at.desc())
    ).first()  # fmt: skip


# ---- signing a consultation -------------------------------------------------------------------


@dataclass(frozen=True)
class LineInput:
    generic: str
    dose: str  # the shorthand as typed
    brand: str = ""
    item_id: str | None = None
    strength: str = ""
    form: str = ""
    route: str = ""
    quantity: int | None = None  # empty: worked out from the dose when it can be
    instructions: str = ""


@dataclass(frozen=True)
class ConsultInput:
    complaints: str = ""
    findings: str = ""
    diagnosis: str = ""
    advice: str = ""
    follow_up_on: date | None = None
    lines: list[LineInput] = field(default_factory=list)


@dataclass(frozen=True)
class Signed:
    consult: Consult
    lines: list[RxLine]


def _text(value: str, what: str) -> str:
    clean = value.strip()
    if len(clean) > MAX_TEXT:
        raise ConsultError(f"The {what} is too long: keep it under {MAX_TEXT} letters")
    return clean


def _line(position: int, given: LineInput) -> RxLine:
    generic = " ".join(given.generic.split())
    if not generic:
        raise ConsultError(f"Medicine {position}: write the generic name")
    if len(generic) > 200 or len(given.brand.strip()) > 120:
        raise ConsultError(f"Medicine {position}: the name is too long")
    try:
        dose = shorthand.parse(given.dose)
    except shorthand.ShorthandError as error:
        raise ConsultError(f"Medicine {position} ({generic}): {error}") from error
    quantity = given.quantity if given.quantity is not None else dose.quantity
    if quantity is not None and not 0 < quantity <= 10_000:
        raise ConsultError(f"Medicine {position} ({generic}): check the quantity")
    return RxLine(
        position=position, generic=generic, brand=given.brand.strip(), item_id=given.item_id,
        strength=given.strength.strip()[:40], form=given.form.strip()[:30],
        route=given.route.strip()[:16], dose=dose.typed[:60],
        slots="-".join(str(s) for s in dose.slots), frequency=(dose.frequency or ""),
        duration=dose.duration, duration_unit=dose.unit.value, food=dose.food.value,
        quantity=quantity, instructions=_text(given.instructions, "instructions"),
    )  # fmt: skip


def _doctor(session: Session, practitioner_id: str) -> Practitioner:
    doctor = session.get(Practitioner, practitioner_id)
    if doctor is None or doctor.deleted or not doctor.active:
        raise ConsultError("Choose the doctor this consultation is for")
    return doctor


def sign(
    session: Session, *, token_id: str, practitioner_id: str, given: ConsultInput,
    actor_id: str, now: datetime,
) -> Signed:  # fmt: skip
    """Sign the first version of today's consultation for a token and send the patient on to
    billing. ``actor_id`` typed it: the doctor, or an assistant for them."""
    token = session.get(QueueToken, token_id)
    if token is None:
        raise ConsultError("This token is not in the queue")
    if current_for_token(session, token_id) is not None:
        raise ConsultError("This visit already has a signed consultation: change it instead")
    doctor = _doctor(session, practitioner_id)
    signed = _write(session, patient_id=token.patient_id, token_id=token.id, doctor=doctor,
                    given=given, version=1, supersedes=None, reason="", actor_id=actor_id,
                    now=now)  # fmt: skip
    if token.status in (Status.WAITING.value, Status.WITH_DOCTOR.value):
        # The queue moves on: to billing, or straight to done when the visit was paid for
        # before the doctor saw the patient (many OPDs take the fee first).
        token.status = Status.DONE.value if _billed(session, token.id) else Status.TO_BILLING.value
    return signed


def _billed(session: Session, token_id: str) -> bool:
    """A bill not cancelled was saved for this token."""
    voided = exists().where(InvoiceVoid.invoice_id == Invoice.id)
    return (
        session.scalar(select(Invoice.id).where(Invoice.token_id == token_id, ~voided)) is not None
    )


def amend(
    session: Session, *, consult_id: str, given: ConsultInput, reason: str, actor_id: str,
    now: datetime,
) -> Signed:  # fmt: skip
    """A change after signing: a new version that replaces ``consult_id``, which stays as it was.
    Only the newest version can be changed, and the reason is required."""
    earlier = session.get(Consult, consult_id)
    if earlier is None:
        raise ConsultError("No such consultation")
    if newer_version(session, consult_id) is not None:
        raise ConsultError("A newer version exists: change that one")
    why = " ".join(reason.split())
    if not why:
        raise ConsultError("Say why the consultation is being changed")
    doctor = _doctor(session, earlier.practitioner_id)
    return _write(session, patient_id=earlier.patient_id, token_id=earlier.token_id,
                  doctor=doctor, given=given, version=earlier.version + 1, supersedes=earlier,
                  reason=_text(why, "reason"), actor_id=actor_id, now=now)  # fmt: skip


def _write(
    session: Session, *, patient_id: str, token_id: str | None, doctor: Practitioner,
    given: ConsultInput, version: int, supersedes: Consult | None, reason: str, actor_id: str,
    now: datetime,
) -> Signed:  # fmt: skip
    if len(given.lines) > MAX_LINES:
        raise ConsultError(f"Keep the prescription to {MAX_LINES} medicines")
    lines = [_line(n, line) for n, line in enumerate(given.lines, start=1)]
    texts = {"complaints": given.complaints, "findings": given.findings,
             "diagnosis": given.diagnosis, "advice": given.advice}  # fmt: skip
    clean = {k: _text(v, k) for k, v in texts.items()}
    if not any(clean.values()) and not lines:
        raise ConsultError("Write something: complaints, diagnosis, advice or a medicine")
    if given.follow_up_on is not None and given.follow_up_on <= now.astimezone(INDIA).date():
        raise ConsultError("The follow-up date must be after today")
    consult = Consult(
        patient_id=patient_id, token_id=token_id, practitioner_id=doctor.id, version=version,
        supersedes_id=supersedes.id if supersedes else None, change_reason=reason,
        follow_up_on=given.follow_up_on, signed_at=now, entered_by_id=actor_id, **clean,
    )  # fmt: skip
    session.add(consult)
    session.flush()
    for line in lines:
        line.consult_id = consult.id
        session.add(line)
    session.flush()
    action = "opd.consult.signed" if supersedes is None else "opd.consult.amended"
    audit.record(session, action=action, now=now, actor_id=actor_id, entity_type="patient",
                 entity_id=patient_id,
                 detail={"consult": consult.id, "version": version, "doctor": doctor.id,
                         "medicines": len(lines)})  # fmt: skip
    return Signed(consult, lines)


# ---- reading ----------------------------------------------------------------------------------


def newer_version(session: Session, consult_id: str) -> Consult | None:
    return session.scalars(select(Consult).where(Consult.supersedes_id == consult_id)).first()


def _newest(session: Session, consult: Consult) -> Consult:
    seen = {consult.id}
    while (newer := newer_version(session, consult.id)) is not None and newer.id not in seen:
        seen.add(newer.id)
        consult = newer
    return consult


def current_for_token(session: Session, token_id: str) -> Consult | None:
    """The newest version of the consultation for a queue token, if signed."""
    first = session.scalars(
        select(Consult).where(Consult.token_id == token_id, Consult.version == 1)
        .order_by(Consult.signed_at)
    ).first()  # fmt: skip
    return _newest(session, first) if first is not None else None


def lines_of(session: Session, consult_id: str) -> list[RxLine]:
    return list(session.scalars(
        select(RxLine).where(RxLine.consult_id == consult_id).order_by(RxLine.position)
    ))  # fmt: skip


def history(session: Session, patient_id: str, limit: int = 20) -> list[Consult]:
    """The patient's consultations, newest first, each in its newest version."""
    firsts = session.scalars(
        select(Consult).where(Consult.patient_id == patient_id, Consult.version == 1)
        .order_by(Consult.signed_at.desc()).limit(limit)
    ).all()  # fmt: skip
    return [_newest(session, c) for c in firsts]


def last_prescription(session: Session, patient_id: str) -> list[RxLine]:
    """The medicines of the patient's most recent consultation that had any, to repeat."""
    for consult in history(session, patient_id):
        lines = lines_of(session, consult.id)
        if lines:
            return lines
    return []


def favourite_diagnoses(session: Session, practitioner_id: str, limit: int = 8) -> list[str]:
    """The doctor's most frequent diagnoses, as typed, most used first."""
    rows = session.execute(
        select(Consult.diagnosis, func.count().label("n"))
        .where(Consult.practitioner_id == practitioner_id, Consult.diagnosis != "")
        .group_by(Consult.diagnosis).order_by(func.count().desc(), Consult.diagnosis)
        .limit(limit)
    ).all()  # fmt: skip
    return [str(diagnosis) for diagnosis, _ in rows]


# ---- allergies --------------------------------------------------------------------------------

_SPLIT = re.compile(r"[,;/\n]|\band\b", re.IGNORECASE)
_NONE = {"nil", "none", "no", "nkda", "nka", "not known", "no known allergies", "-"}


def allergy_terms(allergy: str) -> list[str]:
    """The separate allergies written on the patient's record ("penicillin, sulfa")."""
    terms = [" ".join(part.split()).lower() for part in _SPLIT.split(allergy)]
    return [t for t in terms if len(t) >= 3 and t not in _NONE]


def allergy_warnings(session: Session, patient_id: str, lines: list[LineInput]) -> list[str]:
    """Medicines whose name matches an allergy on the patient's record, as "Amoxicillin
    (penicillin)". A warning for the doctor, never a block. Matching is on the words as written
    and cannot know drug classes: it supports the doctor's check, it does not replace it."""
    patient = session.get(Patient, patient_id)
    terms = allergy_terms(patient.allergy) if patient is not None else []
    found = []
    for line in lines:
        names = f"{line.generic} {line.brand}".lower()
        hits = [t for t in terms if t in names]
        if hits:
            found.append(f"{line.generic} ({', '.join(hits)})")
    return found


# ---- instructions in words ----------------------------------------------------------------------


def dose_of(line: RxLine) -> shorthand.Dose:
    """The dose as stored on a prescription line (the parsed parts, not the typed text, so an
    old prescription prints the same even if the shorthand rules change)."""
    slots = tuple(Fraction(part) for part in line.slots.split("-")) if line.slots else ()
    return shorthand.Dose(
        typed=line.dose, slots=slots,
        frequency=shorthand.Frequency(line.frequency) if line.frequency else None,
        duration=line.duration, unit=shorthand.Unit(line.duration_unit or "d"),
        food=shorthand.Food(line.food),
    )  # fmt: skip


def instructions(line: RxLine, translate: Callable[[str], str]) -> list[str]:
    """How to take one medicine, as short pieces in the language ``translate`` gives."""
    return shorthand.words(dose_of(line), translate)
