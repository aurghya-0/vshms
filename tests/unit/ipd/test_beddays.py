"""Counting bed days: calendar days with a cut-off, midnights, and 24-hour blocks. All times are
Indian (UTC+05:30); the examples are the ones a billing clerk would check by hand."""

from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vshms.core.clock import INDIA
from vshms.ipd.beddays import BedDay, CountRule, Policy, Span, bed_days

CALENDAR = Policy(CountRule.CALENDAR, cutoff_hour=12)
MIDNIGHT = Policy(CountRule.MIDNIGHT)
BLOCKS = Policy(CountRule.BLOCK_24H, grace_hours=6)
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=INDIA)


def at(day: int, hour: int, minute: int = 0, month: int = 12, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=INDIA)


def general(start: datetime, end: datetime | None) -> Span:
    return Span("general", 80000, start, end)


def dates(days: list[BedDay]) -> list[date]:
    return [d.on for d in days]


# ---- calendar days ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "count"),
    [
        (at(1, 10), at(1, 18), 1),  # same date: 1 day
        (at(1, 23), at(2, 10), 1),  # overnight, left before noon: admission day only
        (at(1, 10), at(2, 12), 1),  # left exactly at noon: not after the cut-off
        (at(1, 10), at(2, 12, 1), 2),  # a minute after noon: discharge day counts
        (at(1, 10), at(4, 9), 3),  # 1, 2, 3 December
        (at(1, 0, 5), at(1, 23, 55), 1),
    ],
)
def test_calendar_days_count_the_discharge_date_only_after_the_cut_off(
    start: datetime, end: datetime, count: int
) -> None:
    days = bed_days([general(start, end)], policy=CALENDAR, as_of=NOW)

    assert len(days) == count
    assert days[0].on == start.date()


def test_a_different_cut_off_hour_is_respected() -> None:
    stay = [general(at(1, 10), at(2, 11))]

    assert len(bed_days(stay, policy=Policy(CountRule.CALENDAR, cutoff_hour=10), as_of=NOW)) == 2
    assert len(bed_days(stay, policy=Policy(CountRule.CALENDAR, cutoff_hour=12), as_of=NOW)) == 1


def test_a_stay_still_going_on_counts_today() -> None:
    days = bed_days([general(at(18, 22), None)], policy=CALENDAR, as_of=NOW)

    assert dates(days) == [date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 20)]


def test_dates_are_indian_dates_even_for_times_stored_in_utc() -> None:
    # 20:00 UTC on 31 March is 01:30 on 1 April in India, the first day of a financial year
    start = datetime(2027, 3, 31, 20, 0, tzinfo=UTC)
    end = datetime(2027, 4, 1, 12, 30, tzinfo=UTC)  # 18:00 in India

    days = bed_days([general(start, end)], policy=CALENDAR, as_of=NOW)

    assert dates(days) == [date(2027, 4, 1)]


def test_a_stay_across_31_march_charges_both_financial_years() -> None:
    days = bed_days([general(at(30, 10, month=3, year=2027), at(2, 14, month=4, year=2027))],
                    policy=CALENDAR, as_of=NOW)  # fmt: skip

    assert dates(days) == [date(2027, 3, 30), date(2027, 3, 31), date(2027, 4, 1),
                           date(2027, 4, 2)]  # fmt: skip


def test_a_day_with_a_move_to_a_dearer_bed_is_charged_at_the_dearer_bed() -> None:
    stays = [
        Span("general", 80000, at(1, 10), at(2, 15)),
        Span("icu", 500000, at(2, 15), at(3, 9)),
    ]

    days = bed_days(stays, policy=CALENDAR, as_of=NOW)

    assert [(d.on.day, d.category_id) for d in days] == [(1, "general"), (2, "icu")]


def test_a_day_with_a_move_to_a_cheaper_bed_is_still_charged_at_the_dearer_bed() -> None:
    stays = [Span("icu", 500000, at(1, 10), at(2, 8)), Span("general", 80000, at(2, 8), at(3, 14))]

    days = bed_days(stays, policy=CALENDAR, as_of=NOW)

    assert [(d.on.day, d.category_id) for d in days] == [(1, "icu"), (2, "icu"), (3, "general")]


# ---- midnights --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "count"),
    [
        (at(1, 10), at(1, 18), 1),  # no midnight: still 1 day
        (at(1, 23), at(2, 1), 1),  # one midnight
        (at(1, 10), at(4, 9), 3),  # three midnights
        (at(1, 10), at(3, 0), 2),  # leaving exactly at midnight: that census counts
    ],
)
def test_midnights_count_one_day_per_midnight_in_a_bed(
    start: datetime, end: datetime, count: int
) -> None:
    assert len(bed_days([general(start, end)], policy=MIDNIGHT, as_of=NOW)) == count


# ---- 24-hour blocks ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hours", "count"),
    [(3, 1), (24, 1), (30, 1), (30.5, 2), (48, 2), (54, 2), (55, 3)],
)
def test_blocks_count_full_days_plus_one_after_the_grace_period(hours: float, count: int) -> None:
    start = at(1, 10)

    days = bed_days([general(start, start + timedelta(hours=hours))], policy=BLOCKS, as_of=NOW)

    assert len(days) == count


def test_nothing_to_count_without_a_stay() -> None:
    assert bed_days([], policy=CALENDAR, as_of=NOW) == []


# ---- invariants -------------------------------------------------------------------------------

moments = st.datetimes(
    min_value=datetime(2026, 1, 1), max_value=datetime(2028, 12, 31), timezones=st.just(INDIA)
)


@given(start=moments, hours=st.integers(min_value=0, max_value=24 * 40),
       rule=st.sampled_from(list(CountRule)), cutoff=st.integers(0, 23),
       grace=st.integers(0, 23))  # fmt: skip
def test_every_rule_charges_at_least_one_day_once_each_and_within_the_stay(
    start: datetime, hours: int, rule: CountRule, cutoff: int, grace: int
) -> None:
    """Invariants for every rule: at least 1 day; no date charged twice; dates in order; every
    date lies between the admission date and the discharge date; and the count is never more
    than one day above the number of whole days in the stay."""
    end = start + timedelta(hours=hours)

    days = bed_days([general(start, end)], policy=Policy(rule, cutoff, grace), as_of=end)

    on = dates(days)
    assert len(on) >= 1
    assert on == sorted(set(on))
    assert start.date() <= on[0] and on[-1] <= end.date()
    assert len(on) <= (end.date() - start.date()).days + 1


@given(start=moments, hours=st.integers(min_value=0, max_value=24 * 40))
def test_calendar_and_midnight_counts_differ_by_at_most_one_day(
    start: datetime, hours: int
) -> None:
    """Invariant: the calendar rule counts the midnights, plus possibly the discharge date."""
    end = start + timedelta(hours=hours)
    stay = [general(start, end)]

    calendar = len(bed_days(stay, policy=CALENDAR, as_of=end))
    midnights = len(bed_days(stay, policy=MIDNIGHT, as_of=end))

    assert midnights <= calendar <= midnights + 1


@given(start=moments, first_hours=st.integers(1, 24 * 5), second_hours=st.integers(1, 24 * 5))
def test_each_day_is_charged_at_a_bed_the_patient_was_in_that_day(
    start: datetime, first_hours: int, second_hours: int
) -> None:
    """Invariant: the category charged for a date is one the patient occupied on that date."""
    move = start + timedelta(hours=first_hours)
    end = move + timedelta(hours=second_hours)
    stays = [Span("general", 80000, start, move), Span("icu", 500000, move, end)]

    for day in bed_days(stays, policy=CALENDAR, as_of=end):
        day_start = datetime.combine(day.on, datetime.min.time(), tzinfo=INDIA)
        day_end = day_start + timedelta(days=1)
        occupied = {
            s.category_id for s in stays if s.start < day_end and (s.end or end) > day_start
        }
        assert day.category_id in occupied
