"""Charting vitals, striking them out, the SpO2 scale and the temperature unit. Synthetic data."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import beds
from vshms.ipd.models import Admission, BillingMode, DischargeKind
from vshms.nursing import vitals
from vshms.nursing.models import VitalSigns
from vshms.nursing.news2 import Consciousness, Risk
from vshms.nursing.vitals import Reading

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=INDIA)
FULL = Reading(temp_c10=370, pulse=72, resp_rate=16, systolic=120, diastolic=80, spo2=97,
               on_oxygen=False, consciousness=Consciousness.ALERT, pain=2,
               sugar_mgdl=110)  # fmt: skip


def entry(now: datetime = NOW) -> adm.Entry:
    return adm.Entry("nurse-1", now)


def at(hour: int, day: int = 4) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=INDIA)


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


def chart(session: Session, admission: Admission, reading: Reading, when: datetime) -> VitalSigns:
    return vitals.record(session, admission_id=admission.id, reading=reading, taken_at=when,
                         entry=entry())  # fmt: skip


def test_a_full_set_is_charted_and_scored(session: Session, admission: Admission) -> None:
    row = chart(session, admission, FULL, at(14))

    (charted,) = vitals.chart(session, admission.id)

    assert charted.row is row and charted.struck is None
    assert (charted.score.total, charted.score.risk, charted.scale) == (0, Risk.LOW, 1)
    assert (row.diastolic, row.pain, row.sugar_mgdl, row.consciousness) == (80, 2, 110, "alert")


def test_a_partial_set_is_kept_without_a_total(session: Session, admission: Admission) -> None:
    chart(session, admission, Reading(sugar_mgdl=240), at(14))

    (charted,) = vitals.chart(session, admission.id)

    assert charted.score.total is None and charted.row.pulse is None


@pytest.mark.parametrize(
    ("reading", "message"),
    [
        (Reading(), "at least one reading"),
        (Reading(pulse=720), "Check the pulse"),
        (Reading(temp_c10=990), "Check the temperature"),
        (Reading(spo2=101), "Check the SpO2"),
        (Reading(pain=11), "Check the pain score"),
        (Reading(systolic=80, diastolic=120), "diastolic pressure must be lower"),
        (Reading(systolic=120), "both blood pressure numbers"),
    ],
)
def test_impossible_readings_are_refused(
    session: Session, admission: Admission, reading: Reading, message: str
) -> None:
    with pytest.raises(vitals.VitalsError, match=message):
        chart(session, admission, reading, at(14))


@pytest.mark.parametrize(
    ("when", "message"),
    [(at(16), "in the future"), (at(7, day=3), "before the admission")],
)
def test_the_time_must_be_during_the_stay(
    session: Session, admission: Admission, when: datetime, message: str
) -> None:
    with pytest.raises(vitals.VitalsError, match=message):
        chart(session, admission, FULL, when)


def test_not_after_the_discharge(session: Session, admission: Admission) -> None:
    adm.discharge(session, admission_id=admission.id, discharged_at=at(12),
                  kind=DischargeKind.NORMAL, entry=adm.Entry("a", NOW, True, "Late"))  # fmt: skip

    with pytest.raises(vitals.VitalsError, match="after the discharge"):
        chart(session, admission, FULL, at(13))
    assert chart(session, admission, FULL, at(11)).taken_at is not None  # charted afterwards


def test_an_unknown_admission_is_refused(session: Session, admission: Admission) -> None:
    with pytest.raises(vitals.VitalsError, match="No such admission"):
        vitals.record(session, admission_id="x", reading=FULL, taken_at=at(14), entry=entry())


def test_striking_out_keeps_the_original(session: Session, admission: Admission) -> None:
    row = chart(session, admission, FULL, at(14))

    with pytest.raises(vitals.VitalsError, match="Say why"):
        vitals.strike(session, vitals_id=row.id, reason=" ", entry=entry())
    vitals.strike(session, vitals_id=row.id, reason="Wrong patient", entry=entry())

    (charted,) = vitals.chart(session, admission.id)
    assert charted.struck is not None and charted.struck.reason == "Wrong patient"
    assert session.scalars(select(VitalSigns)).all() == [row]
    with pytest.raises(vitals.VitalsError, match="No such set"):
        vitals.strike(session, vitals_id=row.id, reason="again", entry=entry())


def test_scale_2_applies_from_when_it_was_chosen(session: Session, admission: Admission) -> None:
    low = Reading(**{**FULL.__dict__, "spo2": 89})
    chart(session, admission, low, at(10))
    vitals.choose_scale(session, admission_id=admission.id, scale=2,
                        reason="Dr Test: COPD, target 88-92%", entry=entry(at(12)))  # fmt: skip
    chart(session, admission, low, at(13))

    before, after = vitals.chart(session, admission.id)

    assert (before.scale, before.score.parts["spo2"]) == (1, 3)
    assert (after.scale, after.score.parts["spo2"]) == (2, 0)


@pytest.mark.parametrize(
    ("scale", "reason", "message"),
    [(1, "x", "already on SpO2 scale 1"), (3, "x", "1 or 2"), (2, " ", "whose decision")],
)
def test_scale_choices_are_checked(
    session: Session, admission: Admission, scale: int, reason: str, message: str
) -> None:
    with pytest.raises(vitals.VitalsError, match=message):
        vitals.choose_scale(session, admission_id=admission.id, scale=scale, reason=reason,
                            entry=entry())  # fmt: skip


def test_the_temperature_unit_is_a_setting(session: Session) -> None:
    assert vitals.temp_unit(session) == "F"

    vitals.change_temp_unit(session, unit="C", actor_id="admin", now=NOW)

    assert vitals.temp_unit(session) == "C"
    with pytest.raises(vitals.VitalsError, match="°C or °F"):
        vitals.change_temp_unit(session, unit="K", actor_id="admin", now=NOW)


@pytest.mark.parametrize(
    ("typed", "unit", "c10"),
    [("98.6", "F", 370), ("100.4", "F", 380), ("37.0", "C", 370), ("101", "F", 383)],
)
def test_temperatures_are_stored_in_tenths_of_a_degree(typed: str, unit: str, c10: int) -> None:
    assert vitals.to_c10(Decimal(typed), unit) == c10


@given(st.integers(250, 450), st.sampled_from(["C", "F"]))
def test_a_stored_temperature_survives_display_and_re_entry(c10: int, unit: str) -> None:
    """Invariant: showing a stored temperature in either unit and typing it back gives the same
    stored value."""
    assert vitals.to_c10(vitals.from_c10(c10, unit), unit) == c10


def test_scale_choices_ignore_later_ones(session: Session, admission: Admission) -> None:
    vitals.choose_scale(session, admission_id=admission.id, scale=2, reason="Dr Test",
                        entry=entry(at(12)))  # fmt: skip

    choices = vitals.scale_choices(session, admission.id)

    assert vitals.scale_at(choices, at(11)) == 1
    assert vitals.scale_at(choices, at(12) + timedelta(minutes=1)) == 2
