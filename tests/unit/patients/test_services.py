from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.patients import services
from vshms.patients.models import Patient
from vshms.patients.services import NewPatient, PatientError

NOW = datetime(2026, 12, 3, 6, 12, tzinfo=UTC)
TODAY = date(2026, 12, 3)


def reg(session: Session, data: NewPatient, device: str = "1") -> Patient:
    return services.register(
        session, data, site_code="KM", device_code=device, now=NOW, today=TODAY
    )


def person(**kw: object) -> NewPatient:
    base: dict[str, object] = {
        "name": "  Test   Person ",
        "sex": "F",
        "mobile": "9800000001",
        "age_value": 30,
    }
    base.update(kw)
    return NewPatient(**base)  # type: ignore[arg-type]


def test_a_registered_patient_gets_a_uhid_made_of_site_device_and_sequence(
    session: Session,
) -> None:
    first = reg(session, person())
    second = reg(session, person(mobile="9800000002"))

    assert (first.uhid, second.uhid) == ("KM1-000001", "KM1-000002")
    assert first.name == "Test Person"


def test_two_devices_number_independently_without_clashing(session: Session) -> None:
    a = reg(session, person(), device="1")
    b = reg(session, person(), device="2")

    assert (a.uhid, b.uhid) == ("KM1-000001", "KM2-000001")


def test_registration_is_audited_without_personal_details(session: Session) -> None:
    patient = reg(session, person())

    event = session.scalars(select(audit.AuditEvent)).one()
    assert event.action == "patient.registered" and event.entity_id == patient.id
    assert "Test" not in event.detail and "9800" not in event.detail


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"sex": "X"}, "sex"),
        ({"category": "VIP"}, "category"),
        ({"mobile": "123"}, "10-digit"),
        ({"age_value": None}, "date of birth or an age"),
    ],
)
def test_bad_registrations_are_refused(
    session: Session, change: dict[str, object], message: str
) -> None:
    with pytest.raises(PatientError, match=message):
        reg(session, person(**change))

    assert session.scalars(select(Patient)).first() is None


def test_an_approximate_age_grows_with_time(session: Session) -> None:
    patient = reg(session, person(age_value=58))

    assert services.age_label(patient, TODAY) == "58 Y"
    assert services.age_label(patient, date(2028, 12, 4)) == "60 Y"


def test_age_from_a_date_of_birth_in_years_months_and_days(session: Session) -> None:
    adult = reg(session, person(age_value=None, dob=date(1992, 12, 4)))
    baby = reg(session, person(age_value=None, dob=date(2026, 8, 20)))
    newborn = reg(session, person(age_value=None, dob=date(2026, 11, 30)))

    assert services.age_label(adult, TODAY) == "33 Y"  # birthday is tomorrow
    assert services.age_label(baby, TODAY) == "3 mo"
    assert services.age_label(newborn, TODAY) == "3 d"


def test_an_age_in_months_stays_in_months(session: Session) -> None:
    patient = reg(session, person(age_value=3, age_unit="M"))

    assert services.age_label(patient, TODAY) == "3 mo"


def test_a_mobile_shared_by_a_family_finds_all_of_them(session: Session) -> None:
    reg(session, person(name="A One"))
    reg(session, person(name="B Two"))
    reg(session, person(name="C Three", mobile="9800000009"))

    found = services.same_mobile(session, "98000 00001")

    assert sorted(p.name for p in found) == ["A One", "B Two"]
    assert services.same_mobile(session, "98000") == []


def test_search_finds_regional_language_names(session: Session) -> None:
    reg(session, person(name="মীরা ঘোষ"))
    reg(session, person(name="मीरा घोष", mobile="9800000003"))

    assert [p.name for p in services.search(session, "মীরা")] == ["মীরা ঘোষ"]
    assert [p.name for p in services.search(session, "घोष")] == ["मीरा घोष"]
