from datetime import date, datetime
from decimal import Decimal

import pytest

from vshms.ui.filters import dmy, financial_year, hm, inr, invoice_number


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "0.00"),
        (Decimal("999.5"), "999.50"),
        (Decimal("1234.5"), "1,234.50"),
        (Decimal("12345.67"), "12,345.67"),
        (Decimal("123456.5"), "1,23,456.50"),
        (12345678, "1,23,45,678.00"),
        (Decimal("-1500"), "-1,500.00"),
        (Decimal("0.005"), "0.01"),
        ("18640", "18,640.00"),
    ],
)
def test_inr_groups_in_lakhs_and_crores(value: Decimal | int | str, expected: str) -> None:
    assert inr(value) == expected


def test_inr_without_decimals() -> None:
    assert inr(Decimal("1234567.89"), places=0) == "12,34,568"


def test_inr_blank_for_missing_value() -> None:
    assert inr(None) == ""


def test_dmy_formats_day_first() -> None:
    assert dmy(date(2026, 12, 3)) == "03-12-2026"
    assert dmy(None) == ""


def test_hm_uses_twelve_hour_clock_without_leading_zero() -> None:
    assert hm(datetime(2026, 12, 3, 9, 5)) == "9:05 AM"
    assert hm(datetime(2026, 12, 3, 16, 5)) == "4:05 PM"


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 3, 31), "25-26"),
        (date(2026, 4, 1), "26-27"),
        (date(2026, 12, 3), "26-27"),
        (date(2027, 3, 31), "26-27"),
        (date(2027, 4, 1), "27-28"),
        (date(2099, 12, 31), "99-00"),
    ],
)
def test_financial_year_runs_april_to_march(day: date, expected: str) -> None:
    assert financial_year(day) == expected


def test_invoice_number_resets_with_the_financial_year() -> None:
    assert invoice_number("R1", date(2027, 3, 31), 5000) == "R1/26-27/05000"
    assert invoice_number("R1", date(2027, 4, 1), 1) == "R1/27-28/00001"


def test_invoice_number_fits_the_sixteen_character_gst_limit() -> None:
    assert len(invoice_number("R1", date(2026, 12, 3), 99999)) <= 16
