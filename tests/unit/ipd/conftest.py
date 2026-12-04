"""Small factories for IPD tests: a ward with beds, and patients (synthetic data only)."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy.orm import Session

from vshms.ipd import beds
from vshms.ipd.models import Bed
from vshms.patients.models import Patient

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
TODAY = date(2026, 12, 4)


def make_patient(session: Session, number: int) -> Patient:
    patient = Patient(
        uhid=f"KM1-{number:06d}", name=f"Test Patient {number}", sex="F", mobile="9800000000",
        age_value=40, age_recorded_on=TODAY, registered_on=TODAY,
    )  # fmt: skip
    session.add(patient)
    session.flush()
    return patient


@pytest.fixture
def ward_beds(session: Session) -> list[Bed]:
    category = beds.add_category(session, name="General", icu=False, rates=beds.Rates(80000),
                                 actor_id="a", now=NOW)  # fmt: skip
    ward = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
    return beds.add_beds(session, ward_id=ward.id, first_label="G-01", count=3, room="",
                         category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
