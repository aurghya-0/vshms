"""Synthetic OPD data for trying the screens: ``uv run python -m vshms.opd.demo_seed``.

Three doctors, a short tariff, eleven patients (some sharing a mobile number, as families do) and
a few people in today's queue. Everything is invented; the rates are illustrative, not a tariff.
Does nothing if doctors already exist. Run ``uv run alembic upgrade head`` first.
"""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Department, Practitioner
from vshms.billing.models import ServiceRate
from vshms.config import get_settings
from vshms.core.clock import INDIA
from vshms.db import make_engine, make_session_factory
from vshms.opd.models import QueueToken, Status
from vshms.patients.models import Patient

SERVICES: tuple[tuple[str, str, str, int], ...] = (
    ("consult", "OPD consultation", "Consultation", 500_00),
    ("followup", "Follow-up consultation", "Consultation", 250_00),
    ("cbc", "Complete blood count (CBC)", "Laboratory", 300_00),
    ("crp", "C-reactive protein (CRP)", "Laboratory", 450_00),
    ("rbs", "Random blood sugar", "Laboratory", 80_00),
    ("urine", "Urine routine", "Laboratory", 120_00),
    ("ecg", "ECG", "Cardiology", 250_00),
    ("xray", "X-ray chest PA", "Radiology", 400_00),
    ("dressing", "Dressing, small", "Procedures", 150_00),
    ("injection", "Injection charge", "Procedures", 50_00),
    ("nebulise", "Nebulisation", "Procedures", 150_00),
)

# (name, department, token letter, in today?, note)
DOCTORS: tuple[tuple[str, str, str, bool, str], ...] = (
    ("Dr. A. Rao", "Medicine", "A", True, ""),
    ("Dr. S. Khan", "Paediatrics", "B", True, ""),
    ("Dr. P. Bose", "Surgery", "C", False, "From 5 pm"),
)

# (uhid number, name, age, unit, sex, mobile, relation, guardian, days since last visit, allergy)
PATIENTS: tuple[tuple[int, str, int, str, str, str, str, str, int, str], ...] = (
    (812, "Anil Das", 52, "Y", "M", "9800012345", "S/o", "Late B. Das", 40, ""),
    (813, "Rina Das", 47, "Y", "F", "9800012345", "W/o", "Anil Das", 40, ""),
    (2140, "Tuhin Das", 9, "Y", "M", "9800012345", "S/o", "Anil Das", 12, ""),
    (3876, "Meera Ghosh", 34, "Y", "F", "9800020418", "W/o", "Rahul Ghosh", 1, "Penicillin"),
    (2871, "Rafiq Ali", 61, "Y", "M", "9800031877", "S/o", "Late S. Ali", 1, ""),
    (4102, "Bikash Roy", 28, "Y", "M", "9800045091", "S/o", "Sujit Roy", 1, ""),
    (1987, "Sunita Paul", 45, "Y", "F", "9800052230", "W/o", "Amal Paul", 9, ""),
    (4390, "Baby of Lata Sen", 3, "M", "F", "9800060731", "D/o", "Lata Sen", 1, ""),
    (4391, "Joy Saha", 22, "Y", "M", "9800071245", "S/o", "Biplab Saha", 20, ""),
    (390, "Sujit Mondal", 61, "Y", "M", "9800083319", "S/o", "Late K. Mondal", 300, ""),
    (391, "Kalyani Mondal", 57, "Y", "F", "9800083319", "W/o", "Sujit Mondal", 300, ""),
)

# (token, uhid number, doctor letter, status, minutes ago)
QUEUE: tuple[tuple[str, int, str, Status, int], ...] = (
    ("A-07", 3876, "A", Status.WITH_DOCTOR, 34),
    ("A-08", 2871, "A", Status.WAITING, 12),
    ("B-03", 1987, "B", Status.WAITING, 5),
    ("A-06", 4102, "A", Status.TO_BILLING, 48),
    ("B-02", 4390, "B", Status.DONE, 70),
)


def seed(session: Session, now: datetime, site_code: str = "KM", device_code: str = "1") -> bool:
    """Create the demo OPD data. Returns False (and writes nothing) if doctors already exist."""
    if session.scalar(select(Practitioner.id).limit(1)) is not None:
        return False
    today: date = now.astimezone(INDIA).date()
    departments: dict[str, Department] = {}
    for name, department, letter, active, note in DOCTORS:
        departments.setdefault(department, Department(code=department[:3].upper(), name=department))
        session.add(departments[department])
        session.flush()
        session.add(
            Practitioner(
                full_name=name, department_id=departments[department].id, token_prefix=letter,
                active=active, queue_note=note,
            )
        )  # fmt: skip
    for code, name, department, rate in SERVICES:
        session.add(ServiceRate(code=code, name=name, department=department, rate_paise=rate))
    session.flush()
    prefix = f"{site_code}{device_code}".upper()
    by_number: dict[int, Patient] = {}
    for number, name, age, unit, sex, mobile, relation, guardian, ago, allergy in PATIENTS:
        patient = Patient(
            uhid=f"{prefix}-{number:06d}", name=name, sex=sex, age_value=age, age_unit=unit,
            age_recorded_on=today, mobile=mobile, guardian_relation=relation,
            guardian_name=guardian, allergy=allergy, registered_on=today - timedelta(days=ago),
            consent_at=(now - timedelta(days=ago)).astimezone(UTC),  # registered at the desk
        )  # fmt: skip
        session.add(patient)
        by_number[number] = patient
    session.flush()
    doctors = {p.token_prefix: p for p in session.scalars(select(Practitioner))}
    for token, number, letter, status, minutes in QUEUE:
        session.add(
            QueueToken(
                token=token, queue_date=today, patient_id=by_number[number].id,
                practitioner_id=doctors[letter].id, status=status.value,
                issued_at=(now - timedelta(minutes=minutes)).astimezone(UTC),
            )
        )  # fmt: skip
    session.flush()
    return True


def main() -> None:  # pragma: no cover - a convenience script
    settings = get_settings()
    engine = make_engine(settings)
    with make_session_factory(
        engine, site_id=settings.site_code, device_id=settings.device_code
    )() as session:
        created = seed(session, datetime.now(UTC), settings.site_code, settings.device_code)
        session.commit()
    print("Demo OPD data created." if created else "Doctors already exist: nothing changed.")


if __name__ == "__main__":  # pragma: no cover
    main()
