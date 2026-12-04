"""How many days to charge for a stay, and at which bed category (docs/IPD.md, part 3).

Pure functions: stays and times in, chargeable days out. Nothing here reads the database, so
every rule can be tested on its own, including the 31 March to 1 April boundary.

Three ways of counting, chosen per hospital (none is a legal rule; each is a common commercial
practice):

* **Calendar days** (the default): every date the patient was in a bed counts, except that the
  discharge date counts only if the patient left after the cut-off hour (12:00 by default, like a
  hotel checkout). Admitted and discharged on the same date is 1 day.
* **Midnights**: one day for each midnight the patient was in a bed at (a midnight census).
  A stay that crosses no midnight is 1 day.
* **24-hour blocks**: one day per full 24 hours from the admission time; a part-block longer than
  the grace period (6 hours by default) is one more day. At least 1 day.

When the patient was in beds of different categories during one charged day, the day is charged
at the category with the highest bed rate (to be confirmed in review: docs/IPD.md).

A stay still going on is counted up to ``as_of`` (now), so a running bill shows the days so far.
All dates are Indian dates (UTC+05:30).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from vshms.core.clock import INDIA

DAY = timedelta(days=1)


class CountRule(StrEnum):
    CALENDAR = "calendar"
    MIDNIGHT = "midnight"
    BLOCK_24H = "block_24h"


@dataclass(frozen=True)
class Policy:
    rule: CountRule = CountRule.CALENDAR
    cutoff_hour: int = 12  # calendar days: leaving after this hour counts the discharge date
    grace_hours: int = 6  # 24-hour blocks: a part-block longer than this is one more day


@dataclass(frozen=True)
class Span:
    """One bed stay: a category (and its bed rate, to pick the dearer one) over a time."""

    category_id: str
    bed_rate_paise: int
    start: datetime
    end: datetime | None  # None: still in this bed


@dataclass(frozen=True)
class BedDay:
    on: date  # the Indian date the charge is for
    category_id: str


def _local(moment: datetime) -> datetime:
    return moment.astimezone(INDIA)


def _midnight(on: date) -> datetime:
    return datetime.combine(on, time(0), tzinfo=INDIA)


def _dearest(spans: Sequence[Span], start: datetime, end: datetime, as_of: datetime) -> str:
    """The category with the highest bed rate among the spans overlapping [start, end)."""
    touching = [s for s in spans if s.start < end and (s.end or as_of) > start] or list(spans)
    return max(touching, key=lambda s: (s.bed_rate_paise, s.category_id)).category_id


def bed_days(spans: Sequence[Span], *, policy: Policy, as_of: datetime) -> list[BedDay]:
    """The days to charge for a stay made of ``spans`` (in time order, end to end)."""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: s.start)
    start = ordered[0].start
    end = ordered[-1].end or as_of
    if end < start:
        end = start
    if policy.rule == CountRule.CALENDAR:
        return _calendar(ordered, start, end, policy, as_of, open_stay=ordered[-1].end is None)
    if policy.rule == CountRule.MIDNIGHT:
        return _midnights(ordered, start, end, as_of)
    return _blocks(ordered, start, end, policy, as_of)


def _calendar(
    spans: Sequence[Span], start: datetime, end: datetime, policy: Policy, as_of: datetime,
    *, open_stay: bool,
) -> list[BedDay]:  # fmt: skip
    first, last = _local(start).date(), _local(end).date()
    left = _local(end)
    count_last = (
        open_stay  # still admitted: today counts
        or last == first  # same date: 1 day
        or left.time() > time(policy.cutoff_hour)  # left after the cut-off
    )
    final = last if count_last else last - DAY
    days, on = [], first
    while on <= final:
        days.append(BedDay(on, _dearest(spans, _midnight(on), _midnight(on + DAY), as_of)))
        on += DAY
    return days


def _midnights(
    spans: Sequence[Span], start: datetime, end: datetime, as_of: datetime
) -> list[BedDay]:
    first, last = _local(start).date(), _local(end).date()
    # Each midnight in (start, end] counts the date before it: the dates first .. last - 1.
    days = []
    on = first
    while on < last:
        days.append(BedDay(on, _dearest(spans, _midnight(on), _midnight(on + DAY), as_of)))
        on += DAY
    if not days:
        days.append(BedDay(first, _dearest(spans, start, max(end, start + DAY), as_of)))
    return days


def _blocks(
    spans: Sequence[Span], start: datetime, end: datetime, policy: Policy, as_of: datetime
) -> list[BedDay]:
    full, rest = divmod(end - start, DAY)
    count = full + (1 if rest > timedelta(hours=policy.grace_hours) else 0)
    count = max(count, 1)
    return [
        BedDay(_local(start + i * DAY).date(),
               _dearest(spans, start + i * DAY, start + (i + 1) * DAY, as_of))
        for i in range(count)
    ]  # fmt: skip
