"""The clock routes use, so tests can fix the date (expiry days, 31 March -> 1 April)."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone

from fastapi import Request

Clock = Callable[[], datetime]

# Indian Standard Time is UTC+05:30 all year (no daylight saving), so a fixed offset is exact
# and needs no time-zone database (which Windows does not ship).
INDIA = timezone(timedelta(hours=5, minutes=30))


def system_clock() -> datetime:
    return datetime.now(UTC)


def now_utc(request: Request) -> datetime:
    clock: Clock = getattr(request.app.state, "clock", system_clock)
    return clock()


def today_local(request: Request) -> date:
    """The calendar date at the hospital (Indian Standard Time), not in UTC."""
    return now_utc(request).astimezone(INDIA).date()
