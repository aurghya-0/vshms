"""Register and find patients (task B6). Takes a ``Session``; never touches a request."""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.patients.models import CATEGORIES, SEXES, Patient

UNITS = {"Y": "Y", "M": "mo", "D": "d"}


class PatientError(Exception):
    """A patient could not be registered; the message says why."""


@dataclass(frozen=True)
class NewPatient:
    name: str
    sex: str
    mobile: str  # ten digits
    category: str = "General"
    dob: date | None = None
    age_value: int | None = None
    age_unit: str = "Y"
    alt_mobile: str = ""
    guardian_relation: str = ""
    guardian_name: str = ""
    address: str = ""
    pin: str = ""
    district: str = ""
    state: str = ""
    abha: str = ""


def uhid_prefix(site_code: str, device_code: str) -> str:
    return f"{site_code}{device_code}".upper()


def next_uhid(session: Session, site_code: str, device_code: str) -> str:
    """``<site><device>-<sequence>``. The sequence is this device's own count, so two devices
    never need to talk to each other to avoid a clash."""
    prefix = uhid_prefix(site_code, device_code)
    start = len(prefix) + 2  # 1-based position after "PREFIX-"
    last = session.scalar(
        select(func.max(func.substr(Patient.uhid, start))).where(Patient.uhid.like(f"{prefix}-%"))
    )
    return f"{prefix}-{int(last or 0) + 1:06d}"


def digits(value: str) -> str:
    return "".join(c for c in value if c.isdigit())


def register(
    session: Session,
    data: NewPatient,
    *,
    site_code: str,
    device_code: str,
    now: datetime,
    today: date,
    actor_id: str = "",
    consented: bool = True,
    old_number: str = "",
) -> Patient:
    """Add a patient. Does not commit. A patient imported from a list (vshms.patients.importer)
    comes with ``consented=False`` and the hospital's old number."""
    if data.sex not in SEXES:
        raise PatientError("Choose the sex.")
    if data.category not in CATEGORIES:
        raise PatientError("Choose a category.")
    if len(data.mobile) != 10 or not data.mobile.isdigit():
        raise PatientError("Enter a 10-digit mobile number.")
    if data.dob is None and data.age_value is None:
        raise PatientError("Give a date of birth or an age.")
    patient = Patient(
        uhid=next_uhid(session, site_code, device_code),
        name=" ".join(data.name.split()),
        sex=data.sex,
        dob=data.dob,
        age_value=None if data.dob else data.age_value,
        age_unit=data.age_unit,
        age_recorded_on=None if data.dob else today,
        mobile=data.mobile,
        alt_mobile=data.alt_mobile,
        guardian_relation=data.guardian_relation,
        guardian_name=data.guardian_name,
        address=data.address,
        pin=data.pin,
        district=data.district,
        state=data.state,
        category=data.category,
        abha=data.abha,
        old_number=old_number,
        registered_on=today,
        consent_at=now if consented else None,
    )
    session.add(patient)
    session.flush()
    audit.record(
        session, action="patient.registered", now=now, actor_id=actor_id,
        entity_type="patient", entity_id=patient.id,
    )  # fmt: skip
    return patient


def record_consent(session: Session, patient: Patient, *, actor_id: str, now: datetime) -> None:
    """The patient agreed to the consent notice: for an imported patient, at a later visit."""
    patient.consent_at = now
    session.flush()
    audit.record(session, action="patient.consent_recorded", now=now, actor_id=actor_id,
                 entity_type="patient", entity_id=patient.id)  # fmt: skip


PRINT_LANGUAGES = ("hi", "bn", "mr")  # besides English, which always prints (vshms.i18n)


def set_language(
    session: Session, patient: Patient, language: str, *, actor_id: str, now: datetime
) -> None:
    """The language the patient's prescription instructions print in besides English; empty
    for English only (owner's decision, 05-12-2026: chosen per patient)."""
    if language not in ("", *PRINT_LANGUAGES):
        raise ValueError("Choose Hindi, Bengali, Marathi or English only")
    if patient.language == language:
        return
    patient.language = language
    session.flush()
    audit.record(session, action="patient.language_changed", now=now, actor_id=actor_id,
                 entity_type="patient", entity_id=patient.id,
                 detail={"language": language})  # fmt: skip


def age_label(patient: Patient, today: date) -> str:
    """The age as the desk shows it: from the date of birth, or from the typed age carried
    forward from the day it was recorded (a patient recorded as 58 Y is 59 Y a year later)."""
    if patient.dob is not None:
        years = (
            today.year
            - patient.dob.year
            - ((today.month, today.day) < (patient.dob.month, patient.dob.day))
        )
        if years >= 1:
            return f"{years} Y"
        months = (today.year - patient.dob.year) * 12 + today.month - patient.dob.month
        months -= 1 if today.day < patient.dob.day else 0
        if months >= 1:
            return f"{months} mo"
        return f"{max(0, (today - patient.dob).days)} d"
    if patient.age_value is None:
        return ""
    value, unit = patient.age_value, patient.age_unit
    if patient.age_recorded_on is not None and unit == "Y":
        value += max(0, (today - patient.age_recorded_on).days) // 365
    return f"{value} {UNITS.get(unit, unit)}"


def get_by_uhid(session: Session, uhid: str) -> Patient | None:
    return session.scalars(
        select(Patient).where(Patient.uhid == uhid, Patient.deleted.is_(False))
    ).first()


def search(session: Session, query: str, limit: int = 12) -> list[Patient]:
    """Match a UHID, any part of a name, or 3 or more digits of a mobile number."""
    needle = query.strip().lower()
    if not needle:
        return []
    like = f"%{needle}%"
    conditions = [func.lower(Patient.name).like(like), func.lower(Patient.uhid).like(like),
                  func.lower(Patient.old_number) == needle]  # fmt: skip
    number = digits(needle)
    if len(number) >= 3:
        conditions.append(Patient.mobile.like(f"%{number}%"))
    return list(
        session.scalars(
            select(Patient)
            .where(Patient.deleted.is_(False), or_(*conditions))
            .order_by(Patient.registered_on.desc(), Patient.name)
            .limit(limit)
        )
    )


def same_mobile(session: Session, mobile: str, exclude_uhid: str = "") -> list[Patient]:
    number = digits(mobile)
    if len(number) < 10:
        return []
    return list(
        session.scalars(
            select(Patient).where(
                Patient.mobile == number, Patient.uhid != exclude_uhid, Patient.deleted.is_(False)
            )
        )
    )
