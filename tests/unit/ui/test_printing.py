from datetime import datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from vshms.colors import contrast_with_white
from vshms.config import Settings
from vshms.opd.reception import BillLine, Invoice, Patient
from vshms.ui.printing import hospital_context, receipt_page_height_mm, wrapped_rows

NOW = datetime(2026, 12, 3, 11, 42)
PATIENT = Patient("KM1-000001", "Test Person", "30 Y", "F", "98000 00000")


def invoice(
    *names: str, discount: str = "0", doctor: str = "", billed_by: str = "", qty: int = 1
) -> Invoice:
    lines = tuple(
        BillLine("x", name, "Lab", qty, Decimal("10"), Decimal("10") * qty) for name in names
    )
    return Invoice(
        "1",
        "R1/26-27/00001",
        PATIENT.uhid,
        lines,
        Decimal("10"),
        Decimal(discount),
        Decimal("10"),
        "Cash",
        Decimal("10"),
        Decimal("0"),
        NOW,
        doctor=doctor,
        billed_by=billed_by,
    )


def hospital(**overrides: str) -> dict[str, object]:
    return hospital_context(Settings(**overrides))  # type: ignore[arg-type]


def height(inv: Invoice, patient: Patient = PATIENT, **settings: str) -> int:
    return receipt_page_height_mm(inv, patient, hospital(**settings))


def test_unset_hospital_details_are_empty_not_placeholders() -> None:
    ctx = hospital()

    assert ctx["name"] == ""
    assert ctx["address_lines"] == []
    assert ctx["contact"] == ""
    assert ctx["registration"] == ""
    assert ctx["missing"] == ["hospital name", "address", "phone", "registration number"]


def test_set_details_come_through_and_stop_being_reported_missing() -> None:
    ctx = hospital(
        hospital_name="Kalyani Hospital",
        hospital_address="12 Sample Road; Kalyani, West Bengal",
        hospital_phone="033 0000 0000",
        hospital_email="hello@example.org",
        hospital_registration="WB/CE/1",
    )

    assert ctx["name"] == "Kalyani Hospital"
    assert ctx["address_lines"] == ["12 Sample Road", "Kalyani, West Bengal"]
    assert ctx["contact"] == "Ph: 033 0000 0000 · hello@example.org"
    assert ctx["missing"] == []


def test_a_hospital_without_a_gstin_is_not_missing_anything() -> None:
    ctx = hospital(
        hospital_name="H", hospital_address="A", hospital_phone="1", hospital_registration="R"
    )

    assert ctx["gstin"] == ""
    assert ctx["missing"] == []


@pytest.mark.parametrize(
    "bad", ["red", "#12345", "#12345g", "#0b5d4b; } body { display: none", "url(x)"]
)
def test_the_accent_must_be_a_plain_hex_colour(bad: str) -> None:
    with pytest.raises(ValidationError):
        Settings(hospital_accent=bad)


@pytest.mark.parametrize("pale", ["#e0a000", "#ffff00", "#cccccc", "#a1b2c3"])
def test_a_pale_accent_is_refused_because_the_name_would_not_read_on_paper(pale: str) -> None:
    with pytest.raises(ValidationError, match="too light"):
        Settings(hospital_accent=pale)


@pytest.mark.parametrize("dark", ["#0b5d4b", "#123456", "#000000", "#8a2be2"])
def test_a_dark_accent_is_accepted(dark: str) -> None:
    assert Settings(hospital_accent=dark).hospital_accent == dark


def test_contrast_matches_the_wcag_reference_values() -> None:
    assert contrast_with_white("#ffffff") == pytest.approx(1.0)
    assert contrast_with_white("#000000") == pytest.approx(21.0)
    assert contrast_with_white("#767676") == pytest.approx(4.54, abs=0.02)  # the AA grey


def test_wrapped_rows_counts_long_text_as_more_rows() -> None:
    assert wrapped_rows("short", 24) == 1
    assert wrapped_rows("x" * 25, 24) == 2
    assert wrapped_rows("", 24) == 1


def test_receipt_height_grows_with_every_extra_row() -> None:
    base = height(invoice("A"))

    assert height(invoice("A", "B")) > base
    assert height(invoice("A", discount="1")) > base
    assert height(invoice("A", doctor="Dr. A. Rao")) > base
    assert height(invoice("A"), hospital_address="One; Two") > base


def test_a_long_service_name_that_wraps_adds_height() -> None:
    assert height(invoice("Complete blood count with differential")) > height(invoice("CBC"))


def test_the_quantity_suffix_can_push_a_name_onto_a_second_row() -> None:
    name = "x" * 24  # fits alone, but not with ' x 2'

    assert height(invoice(name, qty=2)) > height(invoice(name, qty=1))


def test_a_long_patient_name_adds_height() -> None:
    long_name = Patient("KM1-000002", "Venkata Subramanian Iyer Raghunathan", "45 Y", "M", "1")

    assert height(invoice("A"), long_name) > height(invoice("A"))


def test_a_long_doctor_name_and_billed_by_line_add_height() -> None:
    assert height(invoice("A", doctor="Dr. Venkata Subramanian Raghunathan Iyer")) > height(
        invoice("A", doctor="Dr. A. Rao")
    )
    assert height(invoice("A", billed_by="Sr. Meenakshi Sundaram Venkataraman")) > height(
        invoice("A", billed_by="Priya S.")
    )


def test_a_receipt_with_no_hospital_name_is_shorter_than_one_with_a_long_name() -> None:
    assert height(invoice("A"), hospital_name="A Very Long Hospital And Research Centre") > height(
        invoice("A")
    )
