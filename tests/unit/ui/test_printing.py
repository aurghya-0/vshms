from datetime import datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from vshms.config import Settings
from vshms.ui.demo import BillLine, Invoice
from vshms.ui.printing import hospital_context, receipt_page_height_mm, wrapped_rows

NOW = datetime(2026, 12, 3, 11, 42)


def invoice(*names: str, discount: str = "0", doctor: str = "") -> Invoice:
    lines = tuple(BillLine("x", name, "Lab", 1, Decimal("10"), Decimal("10")) for name in names)
    return Invoice(
        1,
        "R1/26-27/00001",
        "KM1-000001",
        lines,
        Decimal("10"),
        Decimal(discount),
        Decimal("10"),
        "Cash",
        Decimal("10"),
        Decimal("0"),
        NOW,
        doctor=doctor,
    )


def hospital(**overrides: str) -> dict[str, object]:
    return hospital_context(Settings(**overrides))  # type: ignore[arg-type]


def test_unset_hospital_details_are_empty_not_placeholders() -> None:
    ctx = hospital()

    assert ctx["address_lines"] == []
    assert ctx["contact"] == ""
    assert ctx["registration"] == ""
    assert ctx["missing"] == ["address", "phone", "registration number"]


def test_set_details_come_through_and_stop_being_reported_missing() -> None:
    ctx = hospital(
        hospital_address="12 Sample Road; Kalyani, West Bengal",
        hospital_phone="033 0000 0000",
        hospital_email="hello@example.org",
        hospital_registration="WB/CE/1",
    )

    assert ctx["address_lines"] == ["12 Sample Road", "Kalyani, West Bengal"]
    assert ctx["contact"] == "Ph: 033 0000 0000 · hello@example.org"
    assert ctx["missing"] == []


def test_a_hospital_without_a_gstin_is_not_missing_anything() -> None:
    ctx = hospital(hospital_address="A", hospital_phone="1", hospital_registration="R")

    assert ctx["gstin"] == ""
    assert ctx["missing"] == []


@pytest.mark.parametrize(
    "bad", ["red", "#12345", "#12345g", "#0b5d4b; } body { display: none", "url(x)"]
)
def test_the_accent_must_be_a_plain_hex_colour(bad: str) -> None:
    with pytest.raises(ValidationError):
        Settings(hospital_accent=bad)


def test_a_valid_accent_is_accepted() -> None:
    assert Settings(hospital_accent="#A1b2C3").hospital_accent == "#A1b2C3"


def test_wrapped_rows_counts_long_text_as_more_rows() -> None:
    assert wrapped_rows("short", 24) == 1
    assert wrapped_rows("x" * 25, 24) == 2
    assert wrapped_rows("", 24) == 1


def test_receipt_height_grows_with_every_extra_row() -> None:
    base = receipt_page_height_mm(invoice("A"), hospital())
    assert receipt_page_height_mm(invoice("A", "B"), hospital()) > base
    assert receipt_page_height_mm(invoice("A", discount="1"), hospital()) > base
    assert receipt_page_height_mm(invoice("A", doctor="Dr. A. Rao"), hospital()) > base
    assert receipt_page_height_mm(invoice("A"), hospital(hospital_address="One; Two")) > base


def test_a_long_service_name_that_wraps_adds_height() -> None:
    short = receipt_page_height_mm(invoice("CBC"), hospital())
    long = receipt_page_height_mm(invoice("Complete blood count with differential"), hospital())

    assert long > short
