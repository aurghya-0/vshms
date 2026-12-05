"""The drug chart: dose times, transcribing, stopping, when doses fall due, charting doses and
the MAR for a chart day. Synthetic data."""

import itertools
from datetime import date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.nursing.conftest import NOW, at, entry
from vshms.core.audit import AuditEvent
from vshms.ipd import admissions as adm
from vshms.ipd.models import Admission
from vshms.nursing import drugs
from vshms.nursing.drugs import Frequency, Outcome, State
from vshms.nursing.models import DoseRecord, DrugOrder
from vshms.nursing.vitals import VitalsError

DAY = date(2026, 12, 4)
TIMES = {
    Frequency.OD: [8 * 60], Frequency.BD: [8 * 60, 20 * 60],
    Frequency.TDS: [8 * 60, 14 * 60, 20 * 60], Frequency.QID: [6 * 60, 12 * 60, 18 * 60, 0],
    Frequency.HS: [22 * 60],
}  # fmt: skip


@pytest.fixture
def times_set(session: Session) -> None:
    drugs.set_dose_times(session, times=TIMES, window_min=60, actor_id="admin", now=NOW)


def order(
    session: Session, admission: Admission, frequency: Frequency = Frequency.BD, *,
    start: datetime | None = None, end: datetime | None = None, every: int | None = None,
) -> DrugOrder:  # fmt: skip
    return drugs.transcribe(
        session, admission_id=admission.id, drug="Paracetamol 500 mg tablet", dose="1 tablet",
        route="oral", frequency=frequency, every_hours=every, start_at=start or at(8, day=3),
        end_at=end, prescriber="Dr Test", instructions="", entry=entry(),
    )  # fmt: skip


def found(session: Session, admission: Admission, now: datetime = NOW) -> drugs.OrderDay:
    (day,) = drugs.mar(session, admission.id, day=DAY, start_hour=8, now=now)
    return day


# ---- dose times ----------------------------------------------------------------------------------


def test_the_drug_chart_waits_for_the_hospital_dose_times(
    session: Session, admission: Admission
) -> None:
    assert not drugs.ready(session)

    with pytest.raises(VitalsError, match="dose times"):
        order(session, admission)


def test_dose_times_are_saved_sorted_with_the_window(session: Session, times_set: None) -> None:
    saved = drugs.dose_times(session)

    assert drugs.ready(session)
    assert saved[Frequency.QID] == (0, 360, 720, 1080)
    assert drugs.window(session) == 60


@pytest.mark.parametrize(
    ("change", "window"),
    [({Frequency.BD: [480]}, 60), ({Frequency.TDS: [480, 480, 1200]}, 60),
     ({Frequency.OD: [1440]}, 60), ({}, 2)],
)  # fmt: skip
def test_wrong_dose_times_are_refused(
    session: Session, change: dict[Frequency, list[int]], window: int
) -> None:
    with pytest.raises(VitalsError):
        drugs.set_dose_times(session, times={**TIMES, **change}, window_min=window,
                             actor_id="admin", now=NOW)  # fmt: skip


# ---- transcribing --------------------------------------------------------------------------------


def test_an_order_keeps_the_dose_times_it_was_written_with(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)

    drugs.set_dose_times(session, times={**TIMES, Frequency.BD: [540, 1260]}, window_min=60,
                         actor_id="admin", now=NOW)  # fmt: skip

    assert row.times == "480,1200"
    assert [s.due for s in found(session, admission).slots] == [adm.utc(at(8)), adm.utc(at(20))]
    event = session.scalars(
        select(AuditEvent).where(AuditEvent.action == "nursing.drug.transcribed")
    ).one()
    assert event.entity_id == admission.id


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [("drug", " ", "drug"), ("dose", "", "dose"), ("prescriber", "", "doctor"),
     ("route", "mouth", "route"), ("frequency", "Q2", "how often")],
)  # fmt: skip
def test_an_order_needs_drug_dose_doctor_route_and_frequency(
    session: Session, admission: Admission, times_set: None, field: str, value: str,
    message: str,
) -> None:  # fmt: skip
    values = {"drug": "Ceftriaxone 1 g injection", "dose": "1 g", "route": "iv",
              "frequency": "BD", "prescriber": "Dr Test"}  # fmt: skip

    with pytest.raises(VitalsError, match=message):
        drugs.transcribe(session, admission_id=admission.id, **{**values, field: value},
                         every_hours=None, start_at=at(9), end_at=None, instructions="",
                         entry=entry())  # fmt: skip


def test_start_and_end_must_fit_the_stay(
    session: Session, admission: Admission, times_set: None
) -> None:
    with pytest.raises(VitalsError, match="before the admission"):
        order(session, admission, start=at(7, day=3))
    with pytest.raises(VitalsError, match="week ahead"):
        order(session, admission, start=NOW + timedelta(days=8))
    with pytest.raises(VitalsError, match="after the start"):
        order(session, admission, start=at(9), end=at(9))
    with pytest.raises(VitalsError, match="hours"):
        order(session, admission, Frequency.EVERY, every=None)


# ---- when doses fall due -------------------------------------------------------------------------


def test_doses_fall_due_at_the_times_in_the_chart_day(
    session: Session, admission: Admission, times_set: None
) -> None:
    order(session, admission, Frequency.QID)

    slots = found(session, admission).slots

    # The chart day runs 08:00 on the 4th to 08:00 on the 5th: midnight and 06:00 are the 5th's.
    assert [s.due for s in slots] == [adm.utc(at(h, day=d)) for h, d in
                                      ((12, 4), (18, 4), (0, 5), (6, 5))]  # fmt: skip


def test_every_n_hours_counts_from_the_start(
    session: Session, admission: Admission, times_set: None
) -> None:
    order(session, admission, Frequency.EVERY, every=8, start=at(10, day=3))

    slots = found(session, admission).slots

    assert [s.due for s in slots] == [adm.utc(at(h, day=d)) for h, d in
                                      ((10, 4), (18, 4), (2, 5))]  # fmt: skip


def test_stat_is_one_dose_and_sos_has_none_scheduled(
    session: Session, admission: Admission, times_set: None
) -> None:
    order(session, admission, Frequency.STAT, start=at(9))
    order(session, admission, Frequency.SOS, start=at(9))

    stat, sos = drugs.mar(session, admission.id, day=DAY, start_hour=8, now=NOW)

    assert [s.due for s in stat.slots] == [adm.utc(at(9))]
    assert sos.slots == []


def test_a_planned_end_and_a_stop_end_the_doses(
    session: Session, admission: Admission, times_set: None
) -> None:
    ending = order(session, admission, Frequency.TDS, end=at(15))
    stopped = order(session, admission, Frequency.TDS)

    drugs.stop(session, order_id=stopped.id, reason="Dr Test: rash", entry=entry(at(13)))

    first, second = drugs.mar(session, admission.id, day=DAY, start_hour=8, now=NOW)
    assert [s.due for s in first.slots] == [adm.utc(at(8)), adm.utc(at(14))]
    assert [s.due for s in second.slots] == [adm.utc(at(8))]
    assert first.order.row.id == ending.id


def test_a_dose_shows_due_then_overdue_after_the_window(
    session: Session, admission: Admission, times_set: None
) -> None:
    order(session, admission, Frequency.TDS)

    states = [s.state for s in found(session, admission, now=at(14, minute=30)).slots]
    later = [s.state for s in found(session, admission, now=at(15, minute=1)).slots]

    assert states == [State.OVERDUE, State.DUE, State.LATER]
    assert later == [State.OVERDUE, State.OVERDUE, State.LATER]


@given(every=st.integers(1, 72), start_hour=st.integers(0, 23))
def test_every_n_hours_doses_are_n_hours_apart_inside_the_day(every: int, start_hour: int) -> None:
    """Invariant: every scheduled dose falls inside the chart day and the order, and consecutive
    doses are exactly N hours apart."""
    row = DrugOrder(frequency=Frequency.EVERY.value, every_hours=every, times="",
                    start_at=at(start_hour, day=1), end_at=None)  # fmt: skip
    starts, ends = at(8), at(8, day=5)

    doses = drugs.scheduled(drugs.Order(row, None, None), starts, ends)

    assert all(adm.utc(starts) <= d < adm.utc(ends) for d in doses)
    assert all(b - a == timedelta(hours=every) for a, b in itertools.pairwise(doses))


# ---- charting doses ------------------------------------------------------------------------------


def test_a_dose_is_charted_once_and_shows_on_the_mar(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)

    drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(8, minute=10), reason="",
                     due_at=at(8), entry=entry())  # fmt: skip

    slot = found(session, admission).slots[0]
    assert slot.state is None and slot.charted is not None
    assert slot.charted.row.outcome == Outcome.GIVEN
    with pytest.raises(VitalsError, match="already charted"):
        drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(9), reason="",
                         due_at=at(8), entry=entry())  # fmt: skip


def test_a_dose_not_given_needs_a_reason(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)

    with pytest.raises(VitalsError, match="why"):
        drugs.chart_dose(session, order_id=row.id, outcome="held", at=at(8), reason=" ",
                         due_at=at(8), entry=entry())  # fmt: skip
    drugs.chart_dose(session, order_id=row.id, outcome="missed", at=at(10), reason="Patient in OT",
                     due_at=at(8), entry=entry())  # fmt: skip

    assert found(session, admission).slots[0].charted is not None


def test_a_dose_must_be_one_the_order_has(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)

    with pytest.raises(VitalsError, match="falls due"):
        drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(9), reason="",
                         due_at=at(9), entry=entry())  # fmt: skip
    with pytest.raises(VitalsError, match="which dose"):
        drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(9), reason="",
                         entry=entry())  # fmt: skip


def test_sos_doses_are_charted_when_given(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission, Frequency.SOS, start=at(9))

    drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(11), reason="",
                     entry=entry())  # fmt: skip

    assert [adm.utc(c.row.at) for c in found(session, admission).other] == [adm.utc(at(11))]
    with pytest.raises(VitalsError, match="not running"):
        drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(8, minute=30),
                         reason="", entry=entry())  # fmt: skip


def test_a_dose_cannot_be_charted_in_the_future(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)

    with pytest.raises(VitalsError, match="future"):
        drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(20), reason="",
                         due_at=at(20), entry=entry())  # fmt: skip


def test_striking_a_dose_leaves_it_on_record_and_the_dose_due_again(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)
    dose = drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(8), reason="",
                            due_at=at(8), entry=entry())  # fmt: skip

    drugs.strike_dose(session, dose_id=dose.id, reason="Charted on the wrong patient",
                      entry=entry())  # fmt: skip

    assert session.get(DoseRecord, dose.id) is not None
    assert found(session, admission).slots[0].state == State.OVERDUE
    assert [c.row.id for c in drugs.struck_doses(session, admission.id)] == [dose.id]


def test_a_struck_order_has_no_doses_and_cannot_be_charted(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)

    drugs.strike_order(session, order_id=row.id, reason="Transcribed twice", entry=entry())

    assert found(session, admission).slots == []
    with pytest.raises(VitalsError, match="struck out"):
        drugs.chart_dose(session, order_id=row.id, outcome="given", at=at(8), reason="",
                         due_at=at(8), entry=entry())  # fmt: skip


def test_an_order_is_stopped_once_with_a_reason(
    session: Session, admission: Admission, times_set: None
) -> None:
    row = order(session, admission)

    with pytest.raises(VitalsError, match="why"):
        drugs.stop(session, order_id=row.id, reason="", entry=entry())
    drugs.stop(session, order_id=row.id, reason="Course complete", entry=entry())

    with pytest.raises(VitalsError, match="already stopped"):
        drugs.stop(session, order_id=row.id, reason="Again", entry=entry())
