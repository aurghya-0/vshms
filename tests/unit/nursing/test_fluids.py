"""Intake and output: entries, striking out, chart days and the balance. Synthetic data."""

from datetime import date, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.nursing.conftest import NOW, at, entry
from vshms.core.audit import AuditEvent
from vshms.core.clock import INDIA
from vshms.ipd.models import Admission
from vshms.nursing import fluids
from vshms.nursing.fluids import Kind
from vshms.nursing.models import FluidEntry, NursingPolicy
from vshms.nursing.vitals import VitalsError

DAY = date(2026, 12, 4)


def add(session: Session, admission: Admission, kind: Kind, ml: int | None,
        when: datetime) -> FluidEntry:  # fmt: skip
    return fluids.record(session, admission_id=admission.id, kind=kind, volume_ml=ml, at=when,
                         note="", entry=entry())  # fmt: skip


def test_the_balance_totals_a_chart_day(session: Session, admission: Admission) -> None:
    add(session, admission, Kind.IV, 500, at(9))
    add(session, admission, Kind.ORAL, 200, at(12))
    add(session, admission, Kind.URINE, 450, at(14))
    add(session, admission, Kind.STOOL, None, at(14, minute=30))

    day = fluids.balance(session, admission.id, DAY, 8)

    assert (day.intake_ml, day.output_ml, day.net_ml) == (700, 450, 250)
    assert day.by_kind == {Kind.IV: 500, Kind.ORAL: 200, Kind.URINE: 450}
    assert day.unmeasured == {Kind.STOOL: 1}
    assert [e.intake for e in day.entries] == [True, True, False, False]


def test_the_night_belongs_to_the_day_it_started(session: Session, admission: Admission) -> None:
    add(session, admission, Kind.URINE, 300, at(7, day=4))  # before 8 AM: still 3 December
    add(session, admission, Kind.URINE, 200, at(8, day=4))

    before = fluids.balance(session, admission.id, date(2026, 12, 3), 8)
    after = fluids.balance(session, admission.id, DAY, 8)

    assert (before.output_ml, after.output_ml) == (300, 200)
    assert after.starts == at(8) and after.ends == at(8, day=5)


def test_a_struck_entry_leaves_the_totals_but_stays_listed(
    session: Session, admission: Admission
) -> None:
    row = add(session, admission, Kind.IV, 1000, at(10))

    fluids.strike(session, fluid_id=row.id, reason="Wrong patient", entry=entry())

    day = fluids.balance(session, admission.id, DAY, 8)
    assert day.intake_ml == 0 and day.entries[0].struck is not None
    assert session.get(FluidEntry, row.id).volume_ml == 1000  # the original is unchanged
    with pytest.raises(VitalsError, match="No such entry"):
        fluids.strike(session, fluid_id=row.id, reason="again", entry=entry())


def test_striking_out_needs_a_reason(session: Session, admission: Admission) -> None:
    row = add(session, admission, Kind.IV, 1000, at(10))

    with pytest.raises(VitalsError, match="why"):
        fluids.strike(session, fluid_id=row.id, reason="  ", entry=entry())


@pytest.mark.parametrize(
    ("kind", "ml", "message"),
    [
        (Kind.URINE, None, "amount in ml"),
        (Kind.IV, 0, "1 to 5000"),
        (Kind.ORAL, 9000, "1 to 5000"),
    ],
)
def test_amounts_are_checked(
    session: Session, admission: Admission, kind: Kind, ml: int | None, message: str
) -> None:
    with pytest.raises(VitalsError, match=message):
        add(session, admission, kind, ml, at(10))


@pytest.mark.parametrize(
    ("when", "message"),
    [(at(7, day=3), "before the admission"), (at(18), "in the future")],
)
def test_times_must_fall_in_the_stay(
    session: Session, admission: Admission, when: datetime, message: str
) -> None:
    with pytest.raises(VitalsError, match=message):
        add(session, admission, Kind.ORAL, 100, when)


def test_entries_are_audited_and_notes_tidied(session: Session, admission: Admission) -> None:
    row = fluids.record(session, admission_id=admission.id, kind=Kind.IV, volume_ml=500,
                        at=at(10), note="  NS   500 ml ", entry=entry())  # fmt: skip

    assert row.note == "NS 500 ml"
    actions = session.scalars(select(AuditEvent.action)).all()
    assert "nursing.fluid.charted" in actions


def test_the_chart_day_start_is_a_setting(session: Session) -> None:
    assert fluids.day_start(session) == 8

    fluids.change_day_start(session, hour=6, actor_id="a", now=NOW)

    assert fluids.day_start(session) == 6
    assert session.scalars(select(NursingPolicy)).one().temp_unit == "F"
    with pytest.raises(VitalsError):
        fluids.change_day_start(session, hour=24, actor_id="a", now=NOW)


@given(st.datetimes(min_value=datetime(2026, 1, 1), max_value=datetime(2027, 12, 31)),
       st.integers(0, 23))  # fmt: skip
def test_every_moment_lies_inside_its_chart_day(moment: datetime, start: int) -> None:
    """Invariant: the chart day a moment belongs to starts at or before it and ends after it."""
    local = moment.replace(tzinfo=INDIA)

    starts, ends = fluids.day_bounds(fluids.chart_day(local, start), start)

    assert starts <= local < ends
