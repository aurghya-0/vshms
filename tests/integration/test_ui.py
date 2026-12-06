"""The reception screens through HTTP: pages, HTMX fragments, validation, and offline rules."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import IST_NOW, save_bill, seed_opd, signed_in_client
from vshms.masters import loader


def loader_sample() -> Path:
    return Path(loader.__file__).with_name("samples") / "pincodes_sample.csv"


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    """A client on a seeded database with a frozen clock (03-12-2026, 11:42 AM)."""
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def valid_registration(**overrides: str) -> dict[str, str]:
    form = {
        "name": "Kalyani Test",
        "sex": "F",
        "age_mode": "age",
        "age_value": "58",
        "age_unit": "years",
        "mobile": "98000 77777",
        "relation": "W/o",
        "guardian": "Sujit Test",
        "category": "General",
        "consent": "on",
        "doctor": "Dr. A. Rao",
        "action": "token",
    }
    form.update(overrides)
    return form


# --- home -----------------------------------------------------------------------------------


def test_home_shows_the_queue_with_patients_and_a_bill_action(ui: TestClient) -> None:
    page = ui.get("/").text

    assert "Meera Ghosh" in page
    assert "Dr. A. Rao" in page
    assert "/billing/new?uhid=KM1-004102&amp;token=A-06" in page
    assert "Allergy: Penicillin" in page


def test_home_search_fragment_notes_patients_who_share_a_mobile(ui: TestClient) -> None:
    fragment = ui.get("/patients/search", params={"q": "98000 12345"}).text

    assert "3 patients share the mobile 98000 12345" in fragment
    assert "<html" not in fragment


def test_search_with_no_match_offers_registration_prefilled(ui: TestClient) -> None:
    fragment = ui.get("/patients/search", params={"q": "Zzyzx"}).text

    assert "No patient matches" in fragment
    assert "/patients/new?name=Zzyzx" in fragment


def test_a_number_that_matches_nobody_prefills_the_mobile(ui: TestClient) -> None:
    fragment = ui.get("/patients/search", params={"q": "9999999999"}).text

    assert "/patients/new?mobile=9999999999" in fragment


def test_queue_filter_keeps_only_one_doctors_patients(ui: TestClient) -> None:
    fragment = ui.get("/queue", params={"doctor": "Dr. S. Khan"}).text

    assert "Sunita Paul" in fragment
    assert "Meera Ghosh" not in fragment


def test_an_empty_queue_explains_what_to_do(ui: TestClient) -> None:
    fragment = ui.get("/queue", params={"doctor": "Dr. P. Bose"}).text

    assert "No patients in Dr. P. Bose" in fragment
    assert "Register a patient" in fragment


def test_search_results_offer_a_token_for_a_returning_patient(ui: TestClient) -> None:
    fragment = ui.get("/patients/search", params={"q": "meera"}).text

    assert 'action="/patients/KM1-003876/token"' in fragment
    assert "Issue token" in fragment
    assert "Dr. A. Rao" in fragment
    assert "Dr. P. Bose" not in fragment  # not in today
    assert '<option value="">Choose a doctor</option>' in fragment  # no doctor pre-chosen


def test_issuing_a_token_puts_a_returning_patient_in_the_queue(ui: TestClient) -> None:
    response = ui.post("/patients/KM1-000812/token", data={"doctor": "Dr. A. Rao"})

    assert response.status_code == 303
    assert response.headers["location"] == "/?issued=KM1-000812&token=A-09"
    home = ui.get(response.headers["location"]).text
    assert "Token A-09 issued · Anil Das" in home
    assert "Registered" not in home


def test_a_patient_already_in_the_queue_cannot_get_a_second_token(ui: TestClient) -> None:
    response = ui.post("/patients/KM1-002871/token", data={"doctor": "Dr. A. Rao"})

    home = ui.get(response.headers["location"]).text
    assert "Rafiq Ali is already in the queue with token A-08." in home
    assert "A-09" not in ui.get("/queue").text


def test_a_token_needs_a_doctor_who_is_in_today(ui: TestClient) -> None:
    response = ui.post("/patients/KM1-000812/token", data={"doctor": "Dr. P. Bose"})

    assert "Choose a doctor to issue a token." in ui.get(response.headers["location"]).text


def test_an_unchosen_doctor_issues_no_token(ui: TestClient) -> None:
    response = ui.post("/patients/KM1-000812/token", data={"doctor": ""})

    assert "Choose a doctor to issue a token." in ui.get(response.headers["location"]).text
    assert "A-09" not in ui.get("/queue").text


def test_a_token_for_an_unknown_patient_is_a_404(ui: TestClient) -> None:
    assert ui.post("/patients/KM1-999999/token", data={"doctor": "Dr. A. Rao"}).status_code == 404


def test_a_paid_visit_links_to_its_bill_instead_of_offering_another(ui: TestClient) -> None:
    bill_id = save_bill(ui, uhid="KM1-004102")

    queue = ui.get("/queue").text

    assert f"/billing/bills/{bill_id}" in queue
    assert "View bill" in queue


# --- registration ---------------------------------------------------------------------------


def test_registration_form_has_no_sex_chosen_by_default(ui: TestClient) -> None:
    page = ui.get("/patients/new").text

    assert 'name="sex"' in page
    assert re.search(r'name="sex"[^>]*checked', page) is None
    assert "KM1-004392" in page


def test_registration_rejects_bad_input_with_messages_next_to_the_fields(ui: TestClient) -> None:
    response = ui.post("/patients", data={"name": "A", "mobile": "123", "age_mode": "age"})

    assert response.status_code == 422
    for message in (
        "Enter the full name.",
        "Choose the sex.",
        "Enter the age as a number.",
        "Enter a 10-digit mobile number.",
        "Consent must be confirmed before saving.",
    ):
        assert message in response.text
    assert 'aria-invalid="true"' in response.text


def test_registration_keeps_what_was_typed_when_it_fails(ui: TestClient) -> None:
    response = ui.post("/patients", data=valid_registration(consent="", guardian="Keep Me"))

    assert response.status_code == 422
    assert 'value="Kalyani Test"' in response.text
    assert 'value="Keep Me"' in response.text


def test_a_token_needs_a_doctor(ui: TestClient) -> None:
    response = ui.post("/patients", data=valid_registration(doctor=""))

    assert response.status_code == 422
    assert "Choose a doctor to issue a token." in response.text


def test_saving_with_a_token_registers_and_shows_the_new_patient_in_the_queue(
    ui: TestClient,
) -> None:
    response = ui.post("/patients", data=valid_registration())

    assert response.status_code == 303
    assert response.headers["location"] == "/?registered=KM1-004392&token=A-09"
    home = ui.get(response.headers["location"]).text
    assert "Registered Kalyani Test · KM1-004392" in home
    assert "Token A-09 issued" in home


def test_save_only_registers_without_a_token(ui: TestClient) -> None:
    response = ui.post("/patients", data=valid_registration(action="save", doctor=""))

    assert response.headers["location"] == "/?registered=KM1-004392&token="
    assert "No token issued yet." in ui.get(response.headers["location"]).text


def test_a_date_of_birth_in_the_future_is_refused(ui: TestClient) -> None:
    form = valid_registration(age_mode="dob", dob="2030-01-01")

    response = ui.post("/patients", data=form)

    assert "Date of birth cannot be in the future." in response.text


def test_an_age_mode_cannot_inject_script_into_the_page(ui: TestClient) -> None:
    form = valid_registration(age_mode="x'}); alert(1); ({'", consent="")

    response = ui.post("/patients", data=form)

    assert "alert(1)" not in response.text


def test_duplicate_check_warns_when_name_and_mobile_match(ui: TestClient) -> None:
    fragment = ui.get(
        "/patients/duplicate-check", params={"mobile": "98000 12345", "name": "Anil Das"}
    ).text

    assert "This looks like a patient already on file" in fragment
    assert "KM1-000812" in fragment
    assert 'href="/?q=KM1-000812"' in fragment
    assert "Find this patient" in fragment


def test_duplicate_check_only_notes_a_shared_mobile(ui: TestClient) -> None:
    fragment = ui.get(
        "/patients/duplicate-check", params={"mobile": "98000 12345", "name": "New Person"}
    ).text

    assert "Families often share a phone" in fragment
    assert "already on file" not in fragment


def test_duplicate_check_is_quiet_for_an_unused_mobile(ui: TestClient) -> None:
    assert ui.get("/patients/duplicate-check", params={"mobile": "9000011111"}).text.strip() == ""


def test_pin_code_fills_district_and_state(app: FastAPI, ui: TestClient) -> None:
    with app.state.session_factory() as db:
        loader.load_file(
            db, "pincodes", loader_sample(), source="sample", licence="synthetic", now=IST_NOW
        )
        db.commit()

    fragment = ui.get("/patients/pin-lookup", params={"pin": "743203"}).text

    assert "North 24 Parganas" in fragment
    assert "West Bengal" in fragment
    assert "readonly" in fragment


def test_an_unknown_pin_code_leaves_district_and_state_editable(ui: TestClient) -> None:
    fragment = ui.get("/patients/pin-lookup", params={"pin": "999999"}).text

    assert "not in the PIN directory on this computer" in fragment
    assert "readonly" not in fragment


# --- billing --------------------------------------------------------------------------------


def test_billing_without_a_patient_asks_who_it_is_for(ui: TestClient) -> None:
    page = ui.get("/billing/new").text

    assert "Which patient is this bill for?" in page


def test_billing_patient_search_lists_matches(ui: TestClient) -> None:
    page = ui.get("/billing/new", params={"q": "roy"}).text

    assert "Bikash Roy" in page
    assert "/billing/new?uhid=KM1-004102" in page


def test_a_new_bill_starts_with_the_consultation(ui: TestClient) -> None:
    page = ui.get("/billing/new", params={"uhid": "KM1-004102", "token": "A-06"}).text

    assert "Bill R1/26-27/00001" in page
    assert "OPD consultation" in page
    assert "₹500.00" in page
    assert "Paid in full" in page


def test_service_suggestions_filter_by_what_is_typed(ui: TestClient) -> None:
    fragment = ui.get("/billing/services", params={"q": "cb"}).text

    assert "Complete blood count" in fragment
    assert "Nebulisation" not in fragment


def test_service_suggestions_say_when_nothing_matches(ui: TestClient) -> None:
    assert "No service matches" in ui.get("/billing/services", params={"q": "zzz"}).text


def test_adding_a_service_updates_the_lines_and_the_summary(ui: TestClient) -> None:
    response = ui.post(
        "/billing/lines",
        params={"add": "cbc"},
        data={"uhid": "KM1-004102", "sid": ["consult"], "qty": ["1"]},
    )

    assert "Complete blood count" in response.text
    assert 'id="bill-summary"' in response.text
    assert 'hx-swap-oob="true"' in response.text
    assert "₹800.00" in response.text


def test_changing_a_quantity_reprices_the_line(ui: TestClient) -> None:
    response = ui.post("/billing/lines", data={"uhid": "KM1-004102", "sid": ["cbc"], "qty": ["3"]})

    assert "900.00" in response.text


def test_removing_the_last_service_shows_the_empty_state(ui: TestClient) -> None:
    response = ui.post(
        "/billing/lines",
        params={"remove": "consult"},
        data={"uhid": "KM1-004102", "sid": ["consult"], "qty": ["1"]},
    )

    assert "No services on this bill yet" in response.text


def test_a_discount_larger_than_the_bill_is_capped(ui: TestClient) -> None:
    response = ui.post(
        "/billing/lines",
        data={"uhid": "KM1-004102", "sid": ["cbc"], "qty": ["1"], "discount": "9999"},
    )

    assert "₹0.00" in response.text


def test_a_bad_discount_amount_is_flagged(ui: TestClient) -> None:
    response = ui.post(
        "/billing/lines",
        data={"uhid": "KM1-004102", "sid": ["cbc"], "qty": ["1"], "discount": "abc"},
    )

    assert "Enter the discount as an amount." in response.text


def test_a_part_payment_shows_the_balance_due(ui: TestClient) -> None:
    response = ui.post(
        "/billing/lines",
        data={"uhid": "KM1-004102", "sid": ["cbc"], "qty": ["1"], "received": "100"},
    )

    assert "Balance due" in response.text
    assert "₹200.00" in response.text


def test_saving_a_bill_stores_it_and_closes_the_queue_entry(ui: TestClient) -> None:
    response = ui.post(
        "/billing",
        data={
            "uhid": "KM1-004102",
            "token": "A-06",
            "sid": ["consult", "cbc"],
            "qty": ["1", "1"],
            "mode": "UPI",
        },
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/billing/bills/")
    bill = ui.get(response.headers["location"]).text
    assert "Bill R1/26-27/00001" in bill
    assert "₹800.00" in bill
    assert "Paid in full" in bill
    assert "कृपया रिपोर्ट के लिए" in bill
    assert "Done" in ui.get("/queue").text


def test_the_next_bill_gets_the_next_number(ui: TestClient) -> None:
    save_bill(ui, uhid="KM1-004102")

    assert "Bill R1/26-27/00002" in ui.get("/billing/new", params={"uhid": "KM1-004102"}).text


def test_a_bill_with_no_services_is_refused(ui: TestClient) -> None:
    response = ui.post("/billing", data={"uhid": "KM1-004102"})

    assert response.status_code == 422
    assert "Add at least one service before saving the bill." in response.text


def test_receiving_more_than_the_bill_is_refused(ui: TestClient) -> None:
    response = ui.post(
        "/billing",
        data={"uhid": "KM1-004102", "sid": ["cbc"], "qty": ["1"], "received": "1000"},
    )

    assert response.status_code == 422
    assert "Received amount is more than the bill." in response.text


def test_a_missing_bill_is_a_404(ui: TestClient) -> None:
    assert ui.get("/billing/bills/9999").status_code == 404


def test_the_status_bar_says_how_it_syncs_and_when_it_was_last_backed_up(
    app: FastAPI, ui: TestClient
) -> None:
    app.state.settings.backup_dir.mkdir(parents=True)
    (app.state.settings.backup_dir / "vshms-20261203-041200.db").write_bytes(b"x")  # 2 h ago
    page = ui.get("/").text
    bar = page[page.index('class="statusbar"') :].split("</footer>")[0]

    assert 'title="Register patient"' in page  # the narrow navigation pane's tooltip
    assert "Solo · works offline" in bar
    assert "Last backup 2 h ago" in bar


# --- login ----------------------------------------------------------------------------------


def test_login_shows_no_error_before_anything_is_entered(ui: TestClient) -> None:
    page = ui.get("/login").text

    assert "Macro" not in page
    assert "aria-invalid" not in page


# --- offline rules ----------------------------------------------------------------------------

PAGES = [
    "/",
    "/?q=das",
    "/patients/new",
    "/billing/new",
    "/billing/new?uhid=KM1-004102&token=A-06",
    "/login",
]


@pytest.mark.parametrize("path", PAGES)
def test_no_page_loads_anything_from_the_internet(ui: TestClient, path: str) -> None:
    html = ui.get(path).text

    assert re.search(r"""(?:src|href|action)=["']https?://""", html) is None
    assert "@import" not in html


@pytest.mark.parametrize(
    "asset",
    [
        "/static/css/app.css",
        "/static/js/app.js",
        "/static/vendor/htmx.min.js",
        "/static/vendor/alpine.min.js",
        "/static/fonts/noto-sans-latin-wght-normal.woff2",
        "/static/fonts/noto-sans-latin-ext-wght-normal.woff2",
        "/static/fonts/noto-sans-devanagari-devanagari-wght-normal.woff2",
    ],
)
def test_every_asset_the_pages_need_is_served_by_the_app(ui: TestClient, asset: str) -> None:
    response = ui.get(asset)

    assert response.status_code == 200
    assert len(response.content) > 500


def test_the_stylesheet_only_references_files_that_exist(ui: TestClient) -> None:
    css = ui.get("/static/css/app.css").text

    for url in re.findall(r'url\("(/static/[^"]+)"\)', css):
        assert ui.get(url).status_code == 200, url


def test_a_loaded_pin_directory_is_used_before_the_demo_sample(ui: TestClient) -> None:
    from sqlalchemy import select

    from vshms.db import Base
    from vshms.masters.models import PinCode

    app = ui.app
    Base.metadata.create_all(app.state.engine)  # type: ignore[attr-defined]
    with app.state.session_factory() as db:  # type: ignore[attr-defined]
        db.add(
            PinCode(pin="743203", office="Test", district="Loaded District", state="Loaded State")
        )
        db.commit()
        assert db.scalars(select(PinCode)).one().pin == "743203"

    fragment = ui.get("/patients/pin-lookup", params={"pin": "743203"}).text

    assert "Loaded District" in fragment and "North 24 Parganas" not in fragment


def test_stylesheet_and_script_links_carry_a_version_so_updates_are_not_cached(
    ui: TestClient,
) -> None:
    html = ui.get("/login").text

    assert re.search(r'href="/static/css/app\.css\?v=[0-9a-f]+"', html)
    assert re.search(r'src="/static/vendor/alpine\.min\.js\?v=[0-9a-f]+"', html)
