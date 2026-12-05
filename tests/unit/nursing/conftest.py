"""Shared nursing test data: one admitted patient (synthetic)."""

from datetime import datetime

import pytest
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import beds
from vshms.ipd.models import Admission, BillingMode

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=INDIA)


def entry(now: datetime = NOW) -> adm.Entry:
    return adm.Entry("nurse-1", now)


def at(hour: int, day: int = 4, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=INDIA)


@pytest.fixture
def admission(session: Session) -> Admission:
    """Admitted at 08:00 on 3 December, still in bed."""
    category = beds.add_category(session, name="General", icu=False, rates=beds.Rates(80_000),
                                 actor_id="a", now=NOW)  # fmt: skip
    ward = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
    (bed,) = beds.add_beds(session, ward_id=ward.id, first_label="G-01", count=1, room="",
                           category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
    return adm.admit(session, patient_id=make_patient(session, 1).id, bed_id=bed.id,
                     admitted_at=at(8, day=3), billing_mode=BillingMode.RUNNING,
                     entry=adm.Entry("a", NOW, True, "Register"), device_code="1",
                     today=TODAY)  # fmt: skip
