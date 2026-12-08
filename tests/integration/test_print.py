"""The print views: A4 bill, 80 mm receipt, patient card."""

import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import save_bill, seed_opd, signed_in_client
from vshms.admin import print_style
from vshms.config import Settings
from vshms.core.clock import INDIA

FULL_HOSPITAL: dict[str, Any] = {
    "hospital_name": "Kalyani Test Hospital",
    "hospital_address": "12 Sample Road; Kalyani, West Bengal 741235",
    "hospital_phone": "033 0000 0000",
    "hospital_emergency_phone": "033 0000 0001",
    "hospital_registration": "WB/CE/0000",
    "hospital_gstin": "19AAAAA0000A1Z5",
    "hospital_tax_note": "Tax note as confirmed by the CA.",
    "hospital_accent": "#123456",
}


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app, datetime(2026, 12, 3, 14, 23, tzinfo=INDIA))
    with signed_in_client(app) as client:
        yield client


@pytest.fixture
def bill(ui: TestClient) -> str:
    """A saved three-service bill with a token; returns its id (the first invoice: ...00001)."""
    form = {"uhid": "KM1-004102", "token": "A-06", "mode": "UPI"}
    return save_bill(ui, sid=["consult", "cbc", "dressing"], qty=["1", "1", "1"], **form)


def configure(app: FastAPI, **overrides: Any) -> None:
    app.state.settings = Settings(data_dir=app.state.settings.data_dir, **overrides)


def paper(html: str) -> str:
    """Just the printed sheet(s): everything between the first <article and the last </article>."""
    return html[html.index("<article") : html.rindex("</article>")]


# --- A4 bill ------------------------------------------------------------------------------


def test_the_a4_bill_carries_the_bill_patient_and_amounts(ui: TestClient, bill: str) -> None:
    sheet = paper(ui.get(f"/billing/bills/{bill}/print").text)

    for expected in (
        "R1/26-27/00001",
        "Bikash Roy",
        "28 Y / Male",
        "KM1-004102",
        "98000 45091",
        "Dr. A. Rao",
        "OPD token A-06",
        "OPD consultation",
        "950.00",
        "Rupees Nine Hundred Fifty Only",
        "UPI · 03-12-2026",
        "Billed by: Test tester",
        "कृपया रिपोर्ट के लिए",
    ):
        assert expected in sheet, expected


def test_the_a4_bill_takes_the_hospitals_print_style(
    app: FastAPI, ui: TestClient, bill: str
) -> None:
    before = paper(ui.get(f"/billing/bills/{bill}/print").text)
    with app.state.session_factory() as session:
        print_style.choose(session, header_colour="red", report_theme="ledger", actor_id="a",
                           now=datetime(2026, 12, 3, 15, 0, tzinfo=INDIA))  # fmt: skip
        session.commit()

    after = paper(ui.get(f"/billing/bills/{bill}/print").text)

    assert "theme--classic" in before
    assert "theme--ledger" in after


def test_the_a4_page_is_declared_at_its_real_size_with_real_margins(
    ui: TestClient, bill: str
) -> None:
    page = ui.get(f"/billing/bills/{bill}/print").text

    assert "@page { size: 210mm 297mm; margin: 11mm 12.5mm 9mm; }" in page


def test_the_a4_bill_never_claims_a_page_count(ui: TestClient, bill: str) -> None:
    sheet = paper(ui.get(f"/billing/bills/{bill}/print").text)

    assert "Page 1 of 1" not in sheet
    assert "Printed 03-12-2026 2:23 PM" in sheet


def test_the_a4_discount_row_appears_only_when_a_discount_was_given(ui: TestClient) -> None:
    plain = save_bill(ui, uhid="KM1-002871")
    discounted = save_bill(ui, uhid="KM1-004102", discount="50", discount_reason="Staff family")

    assert "Discount" not in paper(ui.get(f"/billing/bills/{plain}/print").text)
    assert "Discount" in paper(ui.get(f"/billing/bills/{discounted}/print").text)


def test_a_duplicate_is_marked_by_a_distinct_ink_mark_not_just_a_grey_word(
    ui: TestClient, bill: str
) -> None:
    sheet = paper(ui.get(f"/billing/bills/{bill}/print").text)

    assert 'class="copy-mark"' in sheet
    assert "DUPLICATE COPY" in sheet
    assert ">Original<" in sheet


def test_an_unset_hospital_name_is_left_off_every_document(ui: TestClient, bill: str) -> None:
    for path in (
        f"/billing/bills/{bill}/print",
        f"/billing/bills/{bill}/receipt",
        "/patients/KM1-003876/card",
    ):
        sheet = paper(ui.get(path).text)
        assert "Sample Nursing Home" not in sheet
        assert 'class="letterhead__name"' not in sheet
        assert 'class="hospital"' not in sheet


def test_the_screens_fall_back_to_a_neutral_name_when_none_is_set(ui: TestClient) -> None:
    assert "Your hospital" in ui.get("/").text


def test_unset_hospital_details_never_print_as_placeholders(ui: TestClient, bill: str) -> None:
    page = ui.get(f"/billing/bills/{bill}/print").text
    sheet = paper(page)

    assert "Clinical Establishment Reg. No." not in sheet
    assert "GSTIN" not in sheet
    assert "[" not in sheet
    assert "None" not in sheet
    assert "hospital name, address, phone, registration number" in page  # screen-only warning


def test_set_hospital_details_print_and_the_warning_goes_away(
    app: FastAPI, ui: TestClient, bill: str
) -> None:
    configure(app, **FULL_HOSPITAL)

    page = ui.get(f"/billing/bills/{bill}/print").text
    sheet = paper(page)

    for expected in (
        "Kalyani Test Hospital",
        "12 Sample Road",
        "Kalyani, West Bengal 741235",
        "Ph: 033 0000 0000",
        "Clinical Establishment Reg. No.: WB/CE/0000",
        "GSTIN 19AAAAA0000A1Z5",
        "Tax note as confirmed by the CA.",
    ):
        assert expected in sheet, expected
    assert "--paper-accent: #123456" in page
    assert "Hospital details missing" not in page


def test_a_hospital_name_with_markup_is_escaped(app: FastAPI, ui: TestClient, bill: str) -> None:
    configure(app, hospital_name="<script>alert(1)</script>")

    page = ui.get(f"/billing/bills/{bill}/print").text

    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_the_bill_offers_original_and_duplicate_and_a_letterhead_option(
    ui: TestClient, bill: str
) -> None:
    page = ui.get(f"/billing/bills/{bill}/print").text

    assert 'value="original"' in page
    assert 'value="duplicate"' in page
    assert "My paper has a letterhead" in page
    assert 'class="toolbar no-print"' in page  # the toolbar never prints


def test_a_part_paid_bill_shows_its_balance(ui: TestClient) -> None:
    part = save_bill(ui, received="100")

    sheet = paper(ui.get(f"/billing/bills/{part}/print").text)

    assert "Rupees Three Hundred Only" in sheet
    assert "200.00" in sheet  # balance due


def test_an_unknown_bill_is_a_404_on_every_print_view(ui: TestClient) -> None:
    assert ui.get("/billing/bills/9999/print").status_code == 404
    assert ui.get("/billing/bills/9999/receipt").status_code == 404


# --- 80 mm receipt ------------------------------------------------------------------------


def test_the_receipt_has_a_scannable_barcode_of_the_bill_number(ui: TestClient, bill: str) -> None:
    sheet = paper(ui.get(f"/billing/bills/{bill}/receipt").text)

    assert 'class="barcode"' in sheet
    assert 'aria-label="Bill number R1/26-27/00001"' in sheet
    assert "Paid by UPI" in sheet
    assert "धन्यवाद" in sheet


def test_the_receipt_page_is_80_mm_wide_and_as_long_as_its_rows(ui: TestClient, bill: str) -> None:
    one_line = save_bill(ui)

    long = re.search(r"size: 80mm (\d+)mm", ui.get(f"/billing/bills/{bill}/receipt").text)
    short = re.search(r"size: 80mm (\d+)mm", ui.get(f"/billing/bills/{one_line}/receipt").text)

    assert long and short
    assert int(long.group(1)) > int(short.group(1))


def test_the_receipt_marks_a_duplicate_and_shows_a_discount_only_when_given(
    ui: TestClient,
) -> None:
    first = save_bill(ui, discount="50", discount_reason="Staff family")
    second = save_bill(ui, uhid="KM1-004102")

    with_discount = paper(ui.get(f"/billing/bills/{first}/receipt").text)
    without = paper(ui.get(f"/billing/bills/{second}/receipt").text)

    assert "Discount" in with_discount
    assert "Discount" not in without
    assert "DUPLICATE" in with_discount  # hidden until chosen, but present for the toggle


def test_the_receipt_barcode_is_sized_in_whole_printer_dots(ui: TestClient, bill: str) -> None:
    sheet = paper(ui.get(f"/billing/bills/{bill}/receipt").text)
    modules = re.search(r'style="--modules: (\d+)"', sheet)

    assert modules is not None
    assert int(modules.group(1)) > 100  # the stylesheet multiplies this by 0.25 mm per bar


def test_the_receipt_has_no_letterhead_option(ui: TestClient, bill: str) -> None:
    assert "My paper has a letterhead" not in ui.get(f"/billing/bills/{bill}/receipt").text


# --- patient card ----------------------------------------------------------------------------


def test_the_card_has_front_and_back_and_a_uhid_barcode(ui: TestClient) -> None:
    page = ui.get("/patients/KM1-003876/card").text
    sheet = paper(page)

    assert sheet.count('class="card"') == 2
    assert "Meera Ghosh" in sheet
    assert "Female · 34 Y" in sheet
    assert 'aria-label="UHID KM1-003876"' in sheet
    assert "कृपया हर बार यह कार्ड साथ लाएँ।" in sheet
    assert "@page { size: 85.6mm 54mm; margin: 0; }" in page


def test_the_card_back_shows_the_emergency_number_only_when_it_is_set(
    app: FastAPI, ui: TestClient
) -> None:
    assert "Emergency, 24 hours" not in ui.get("/patients/KM1-003876/card").text
    configure(app, **FULL_HOSPITAL)

    assert "Emergency, 24 hours: 033 0000 0001" in ui.get("/patients/KM1-003876/card").text


def test_a_patient_name_with_markup_is_escaped_on_the_card(ui: TestClient) -> None:
    ui.post(
        "/patients",
        data={
            "name": "<b>Bold</b> Name",
            "sex": "F",
            "age_mode": "age",
            "age_value": "30",
            "age_unit": "years",
            "mobile": "98000 77777",
            "category": "General",
            "consent": "on",
            "action": "save",
        },
    )

    card = ui.get("/patients/KM1-004392/card").text

    assert "<b>Bold</b>" not in card
    assert "&lt;b&gt;Bold&lt;/b&gt;" in card


def test_an_unknown_patient_card_is_a_404(ui: TestClient) -> None:
    assert ui.get("/patients/KM1-999999/card").status_code == 404


# --- where the documents are reached from ---------------------------------------------------


def test_the_saved_bill_links_to_all_three_documents(ui: TestClient, bill: str) -> None:
    page = ui.get(f"/billing/bills/{bill}").text

    assert f"/billing/bills/{bill}/print" in page
    assert f"/billing/bills/{bill}/receipt" in page
    assert "/patients/KM1-004102/card" in page


def test_registering_a_patient_offers_the_card_but_issuing_a_token_does_not(
    ui: TestClient,
) -> None:
    registered = ui.get("/?registered=KM1-000812&token=").text
    issued = ui.get("/?issued=KM1-000812&token=A-09").text

    assert "/patients/KM1-000812/card" in registered
    assert "/patients/KM1-000812/card" not in issued


# --- offline ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/billing/bills/{}/print", "/billing/bills/{}/receipt", "/patients/KM1-003876/card"]
)
def test_print_views_load_nothing_from_the_internet(ui: TestClient, bill: str, path: str) -> None:
    html = ui.get(path.format(bill)).text

    assert re.search(r"""(?:src|href|action)=["']https?://""", html) is None
    assert "@import" not in html


def test_the_print_stylesheet_is_served_by_the_app(ui: TestClient) -> None:
    css = ui.get("/static/css/print.css").text

    assert ui.get("/static/css/print.css").status_code == 200
    assert "@media print" in css
    assert ".no-print" in css


def test_printouts_do_not_take_the_list_screens_sheet_border(ui: TestClient) -> None:
    """The list screens style a .sheet with a border and a minimum height (app.css); a printed
    page is also a .sheet, so the print stylesheet, loaded after it, must undo both."""
    css = ui.get("/static/css/print.css").text

    first_sheet_rule = css[css.index(".sheet {") : css.index("}", css.index(".sheet {"))]
    assert "border: 0" in first_sheet_rule
    assert "min-height: 0" in first_sheet_rule


def test_the_print_toolbar_grows_to_hold_its_buttons(ui: TestClient) -> None:
    """The main screens' toolbar has a fixed 40 px height (app.css); the print preview's bar is
    also a .toolbar but holds 44 px controls, so print.css must let it grow or they hang out of
    the bar."""
    css = ui.get("/static/css/print.css").text

    toolbar_rule = css[css.index(".toolbar {") : css.index("}", css.index(".toolbar {"))]
    assert "height: auto" in toolbar_rule
