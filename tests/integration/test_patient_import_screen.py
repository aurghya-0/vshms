"""Settings → Import patients: check a CSV or Excel patient list, import it, find patients by
their old number, and record consent at the next visit (owner's decisions, 08-12-2026).
Synthetic data only."""

import re
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, seed_opd, signed_in_client
from vshms.core.audit import AuditEvent
from vshms.patients.models import Patient

FILE = (
    b"Reg No,Patient Name,Sex,Age,Mobile\n"
    b"OLD-9001,Test Import Roy,M,58,9831100001\n"
    b"OLD-9002,Test Import Das,F,31,9831100002\n"
    b"OLD-9003,,F,31,9831100003\n"
)


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def check(ui: TestClient, data: bytes = FILE, name: str = "old-list.csv"):  # type: ignore[no-untyped-def]
    return ui.post("/settings/patients/import/check", files={"file": (name, data, "text/csv")})


def carried(page: str) -> dict[str, str]:
    return {key: re.search(rf'name="{key}" value="([^"]*)"', page).group(1)  # type: ignore[union-attr]
            for key in ("file_name", "carried")}  # fmt: skip


def imported(app: FastAPI) -> list[Patient]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(Patient).where(Patient.old_number != "")))


def test_the_check_shows_what_will_happen_and_imports_nothing(app: FastAPI, ui: TestClient) -> None:
    response = check(ui)

    assert response.status_code == 200
    assert "Checked. Nothing has been imported yet." in response.text
    assert "Test Import Roy" in response.text and "The name is missing" in response.text
    assert imported(app) == []


def test_importing_the_checked_file_registers_the_patients(app: FastAPI, ui: TestClient) -> None:
    page = ui.post("/settings/patients/import/import", data=carried(check(ui).text)).text

    patients = imported(app)
    assert "Patients imported" in page
    assert sorted(p.old_number for p in patients) == ["OLD-9001", "OLD-9002"]
    assert all(p.consent_at is None for p in patients)
    for p in patients:
        assert f'href="/patients/{p.uhid}"' in page


def test_importing_the_same_file_again_adds_nothing(app: FastAPI, ui: TestClient) -> None:
    ui.post("/settings/patients/import/import", data=carried(check(ui).text))

    again = check(ui).text

    assert "Skipped: already registered as" in again
    assert len(imported(app)) == 2


def test_the_patient_page_asks_for_consent_and_records_it(app: FastAPI, ui: TestClient) -> None:
    ui.post("/settings/patients/import/import", data=carried(check(ui).text))
    uhid = imported(app)[0].uhid
    before = ui.get(f"/patients/{uhid}").text

    response = ui.post(f"/patients/{uhid}/consent")
    after = ui.get(response.headers["location"]).text

    assert "Consent not taken" in before and "Old number" in before
    assert response.status_code == 303
    assert "Consent not taken" not in after and "Consent recorded" in after
    with app.state.session_factory() as session:
        action = session.scalars(select(AuditEvent.action)
                                 .order_by(AuditEvent.created_at.desc())).first()  # fmt: skip
    assert action == "patient.consent_recorded"


def test_a_patient_registered_at_the_desk_is_not_asked_again(ui: TestClient) -> None:
    page = ui.get("/patients/KM1-002871").text

    assert "Consent not taken" not in page


def test_the_old_number_finds_the_patient(app: FastAPI, ui: TestClient) -> None:
    ui.post("/settings/patients/import/import", data=carried(check(ui).text))

    found = ui.get("/patients/search?q=OLD-9002")

    assert "Test Import Das" in found.text


def test_a_file_without_the_needed_columns_is_refused(ui: TestClient) -> None:
    response = check(ui, b"Name,Age\nTest Import Pal,30\n")

    assert response.status_code == 422 and "missing: sex, mobile" in response.text


def test_importing_needs_the_masters_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "patient.register", "patient.view")  # reception

    assert ui.get("/settings/patients/import").status_code == 403
    assert check(ui).status_code == 403
    assert 'href="/settings/patients/import"' not in ui.get("/patients/KM1-002871").text


def test_recording_consent_needs_the_register_permission(app: FastAPI, ui: TestClient) -> None:
    ui.post("/settings/patients/import/import", data=carried(check(ui).text))
    uhid = imported(app)[0].uhid
    restrict(app, "patient.view")

    page = ui.get(f"/patients/{uhid}").text

    assert ui.post(f"/patients/{uhid}/consent").status_code == 403
    assert "Consent not taken" in page and "Record consent" not in page


def test_reception_sees_consent_is_needed_in_the_search_results(
    app: FastAPI, ui: TestClient
) -> None:
    """At the next visit reception finds the patient by search and issues a token from there."""
    ui.post("/settings/patients/import/import", data=carried(check(ui).text))

    found = ui.get("/patients/search?q=OLD-9002").text
    desk_patient = ui.get("/patients/search?q=KM1-002871").text

    assert "Consent not taken" in found
    assert "Consent not taken" not in desk_patient
