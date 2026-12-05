"""Shifts, nursing notes, SBAR handovers and the ward sheet. Synthetic data."""

from datetime import date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.nursing.conftest import NOW, at, entry
from vshms.core.clock import INDIA
from vshms.ipd.models import Admission, Bed, BedMove
from vshms.nursing import fluids, handover, vitals
from vshms.nursing.fluids import Kind
from vshms.nursing.models import Handover, NursingNote, NursingShift
from vshms.nursing.news2 import Consciousness
from vshms.nursing.vitals import Reading, VitalsError

DAY = date(2026, 12, 4)
SBAR = {"situation": "Day 2 after appendicectomy", "background": "No allergies",
        "assessment": "Afebrile, pain 3/10", "recommendation": "Encourage walking"}  # fmt: skip


def three_shifts(session: Session) -> list[NursingShift]:
    for name, start, end in (("Morning", 8, 14), ("Evening", 14, 20), ("Night", 20, 8)):
        handover.add_shift(session, name=name, start=start * 60, end=end * 60, actor_id="a",
                           now=NOW)  # fmt: skip
    return handover.shifts(session)


def test_shifts_are_listed_by_start_time(session: Session) -> None:
    handover.add_shift(session, name="Night", start=20 * 60, end=8 * 60, actor_id="a", now=NOW)
    handover.add_shift(session, name="Day", start=8 * 60, end=20 * 60, actor_id="a", now=NOW)

    assert [s.name for s in handover.shifts(session)] == ["Day", "Night"]


@pytest.mark.parametrize(
    ("name", "start", "end", "message"),
    [
        ("Late", 13 * 60, 15 * 60, "overlaps the Morning"),
        ("Early", 6 * 60, 7 * 60, "overlaps the Night"),
        ("morning", 1, 2, "already a shift called Morning"),
        ("  ", 1, 2, "name"),
        ("Odd", 60, 60, "different time"),
        ("Odd", -1, 60, "start and end"),
    ],
)
def test_shifts_may_not_overlap_or_repeat(
    session: Session, name: str, start: int, end: int, message: str
) -> None:
    three_shifts(session)

    with pytest.raises(VitalsError, match=message):
        handover.add_shift(session, name=name, start=start, end=end, actor_id="a", now=NOW)


def test_changing_and_removing_a_shift(session: Session) -> None:
    morning, evening, _ = three_shifts(session)

    handover.change_shift(session, shift_id=morning.id, name="Morning", start=9 * 60,
                          end=14 * 60, actor_id="a", now=NOW)  # fmt: skip
    handover.remove_shift(session, shift_id=evening.id, actor_id="a", now=NOW)

    assert [(s.name, s.start_minute) for s in handover.shifts(session)] == [
        ("Morning", 540), ("Night", 1200)
    ]  # fmt: skip
    assert session.get(NursingShift, evening.id).deleted  # tombstoned, not removed
    with pytest.raises(VitalsError, match="No such shift"):
        handover.remove_shift(session, shift_id=evening.id, actor_id="a", now=NOW)


def test_the_night_shift_started_the_day_before(session: Session) -> None:
    shifts = three_shifts(session)

    found = [handover.shift_at(shifts, at(h)) for h in (9, 14, 23, 3)]

    assert [(s.name, d.day) for s, d in found] == [("Morning", 4), ("Evening", 4), ("Night", 4),
                                                    ("Night", 3)]  # fmt: skip


def test_a_gap_between_shifts_has_no_shift(session: Session) -> None:
    handover.add_shift(session, name="Day", start=9 * 60, end=17 * 60, actor_id="a", now=NOW)

    assert handover.shift_at(handover.shifts(session), at(18)) is None


def test_the_shift_before_the_first_is_last_nights(session: Session) -> None:
    morning, evening, night = three_shifts(session)
    shifts = [morning, evening, night]

    assert handover.previous_shift(shifts, evening, DAY) == (morning, DAY)
    assert handover.previous_shift(shifts, morning, DAY) == (night, DAY - timedelta(days=1))


@given(st.lists(st.tuples(st.integers(0, 1439), st.integers(1, 720)), min_size=1, max_size=5),
       st.integers(0, 1439))  # fmt: skip
def test_a_moment_belongs_to_the_shift_that_covers_it(
    specs: list[tuple[int, int]], minute: int
) -> None:
    """Invariant: when shift_at finds a shift, the moment lies between the shift's start on the
    day returned and its end; when it finds none, no shift covers that minute."""
    shifts: list[NursingShift] = []
    for i, (start, length) in enumerate(specs):
        shift = NursingShift(name=f"S{i}", start_minute=start, end_minute=(start + length) % 1440)
        if not any(handover._minutes(shift) & handover._minutes(s) for s in shifts):
            shifts.append(shift)  # shifts never overlap, as the settings enforce
    moment = datetime(2026, 12, 4, tzinfo=INDIA) + timedelta(minutes=minute)

    found = handover.shift_at(shifts, moment)

    if found is None:
        assert all(minute not in handover._minutes(s) for s in shifts)
    else:
        shift, day = found
        starts = datetime.combine(day, datetime.min.time(), INDIA) + timedelta(
            minutes=shift.start_minute
        )
        length = (shift.end_minute - shift.start_minute) % 1440
        assert starts <= moment < starts + timedelta(minutes=length)


def test_notes_are_listed_newest_first_and_struck_with_a_reason(
    session: Session, admission: Admission
) -> None:
    first = handover.write_note(session, admission_id=admission.id, text="Slept well",
                                noted_at=at(6), entry=entry())  # fmt: skip
    handover.write_note(session, admission_id=admission.id, text="Took breakfast",
                        noted_at=at(9), entry=entry())  # fmt: skip

    handover.strike_note(session, note_id=first.id, reason="Wrong patient", entry=entry())

    listed = handover.notes(session, admission.id)
    assert [(w.row.text, w.struck is not None) for w in listed] == [
        ("Took breakfast", False), ("Slept well", True)
    ]  # fmt: skip
    assert session.get(NursingNote, first.id).text == "Slept well"  # unchanged
    with pytest.raises(VitalsError, match="No such note"):
        handover.strike_note(session, note_id=first.id, reason="x", entry=entry())


@pytest.mark.parametrize(
    ("text", "when", "message"),
    [("", at(9), "Write the note"), ("x", at(7, day=3), "before the admission"),
     ("x", at(18), "in the future")],
)  # fmt: skip
def test_notes_are_checked(
    session: Session, admission: Admission, text: str, when: datetime, message: str
) -> None:
    with pytest.raises(VitalsError, match=message):
        handover.write_note(session, admission_id=admission.id, text=text, noted_at=when,
                            entry=entry())  # fmt: skip


def test_one_live_handover_per_shift(session: Session, admission: Admission) -> None:
    morning = three_shifts(session)[0]
    first = handover.give(session, admission_id=admission.id, shift_id=morning.id, shift_day=DAY,
                          sbar=SBAR, entry=entry())  # fmt: skip

    with pytest.raises(VitalsError, match="already given"):
        handover.give(session, admission_id=admission.id, shift_id=morning.id, shift_day=DAY,
                      sbar=SBAR, entry=entry())  # fmt: skip
    handover.strike_handover(session, handover_id=first.id, reason="Typed in haste",
                             entry=entry())  # fmt: skip
    second = handover.give(session, admission_id=admission.id, shift_id=morning.id,
                           shift_day=DAY, sbar={"situation": "Stable"}, entry=entry())  # fmt: skip

    assert handover.handover_for(session, admission.id, morning.id, DAY) is second
    assert [w.struck is None for w in handover.handovers(session, admission.id)] == [True, False]
    assert session.get(Handover, first.id).situation == SBAR["situation"]


@pytest.mark.parametrize(
    ("shift_day", "sbar", "message"),
    [(DAY, {}, "at least one part"), (date(2026, 12, 5), SBAR, "during the stay"),
     (date(2026, 12, 1), SBAR, "during the stay")],
)  # fmt: skip
def test_handovers_are_checked(
    session: Session, admission: Admission, shift_day: date, sbar: dict[str, str], message: str
) -> None:
    morning = three_shifts(session)[0]

    with pytest.raises(VitalsError, match=message):
        handover.give(session, admission_id=admission.id, shift_id=morning.id,
                      shift_day=shift_day, sbar=sbar, entry=entry())  # fmt: skip


def test_handover_needs_a_shift(session: Session, admission: Admission) -> None:
    with pytest.raises(VitalsError, match="Choose a shift"):
        handover.give(session, admission_id=admission.id, shift_id="none", shift_day=DAY,
                      sbar=SBAR, entry=entry())  # fmt: skip


def test_the_ward_sheet_brings_each_patients_figures_together(
    session: Session, admission: Admission
) -> None:
    morning = three_shifts(session)[0]
    vitals.record(session, admission_id=admission.id, taken_at=at(10), entry=entry(),
                  reading=Reading(temp_c10=370, pulse=72, resp_rate=16, systolic=120,
                                  diastolic=80, spo2=97, on_oxygen=False,
                                  consciousness=Consciousness.ALERT))  # fmt: skip
    fluids.record(session, admission_id=admission.id, kind=Kind.IV, volume_ml=500, at=at(11),
                  note="", entry=entry())  # fmt: skip
    handover.give(session, admission_id=admission.id, shift_id=morning.id, shift_day=DAY,
                  sbar=SBAR, entry=entry())  # fmt: skip
    bed = session.get(Bed, session.scalars(select(BedMove.bed_id)).one())

    (row,) = handover.ward_sheet(session, ward_id=bed.ward_id, shift=morning, day=DAY, now=NOW)

    assert row.bed == "G-01" and row.occupant.admission_id == admission.id
    assert row.latest is not None and row.latest.score.total == 0
    assert row.balance.intake_ml == 500 and row.handover is not None
    assert handover.ward_sheet(session, ward_id="other", shift=morning, day=DAY, now=NOW) == []
