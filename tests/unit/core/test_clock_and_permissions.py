from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from vshms.config import Settings
from vshms.core.clock import system_clock, today_local


class _App:
    class state:
        clock = staticmethod(lambda: datetime(2027, 3, 31, 18, 30, tzinfo=UTC))


class _Request:
    app = _App


def test_the_hospital_date_is_indian_time_so_a_financial_year_turns_at_local_midnight() -> None:
    """18:30 UTC on 31 March is already 00:00 on 1 April in India."""
    assert today_local(_Request()) == date(2027, 4, 1)  # type: ignore[arg-type]


def test_the_system_clock_is_timezone_aware() -> None:
    assert system_clock().tzinfo is not None


@pytest.mark.parametrize("code", ["", "A/1", "TOOLONG", "a b"])
def test_device_code_must_be_short_letters_and_digits(code: str) -> None:
    with pytest.raises(ValidationError):
        Settings(device_code=code)


def test_device_code_defaults_to_1() -> None:
    assert Settings().device_code == "1"
