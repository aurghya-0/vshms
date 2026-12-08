"""The A5 prescription printout (docs/OPD.md part 4; owner's decisions, 05-12-2026): the
letterhead, the generic name first with the brand after it, how to take each medicine in English
and in the patient's language, the follow-up date, and the doctor's name, qualification and
registration number. The language is chosen per patient on the print preview and remembered.
Synthetic data only."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, seed_opd, signed_in_client
from vshms.admin.models import Practitioner
from vshms.core import audit
from vshms.opd.models import QueueToken
from vshms.patients.models import Patient

RAFIQ = "A-08"  # Rafiq Ali's token, with Dr. A. Rao
VISIT = {
    "complaints": "Fever for 3 days",
    "diagnosis": "Test viral fever",
    "advice": "Plenty of fluids",
    "follow_up_on": "2026-12-10",
    "generic": ["Paracetamol 650 mg", "Cetirizine 10 mg"],
    "brand": ["Testdolo 650", ""],
    "dose": ["1-0-1 x5d AF", "0-0-1 x3d"],
    "quantity": ["", ""],
    "instructions": ["", "May cause sleepiness"],
}


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with app.state.session_factory() as session:
        rao = session.scalars(
            select(Practitioner).where(Practitioner.full_name == "Dr. A. Rao")
        ).one()
        rao.qualification, rao.council, rao.registration_number = "MBBS, MD", "WBMC", "TEST-12345"
        session.commit()
    with signed_in_client(app) as client:
        yield client


def signed_visit(app: FastAPI, ui: TestClient, **changes: object) -> str:
    """Rafiq Ali's visit (token A-08, Dr. A. Rao), signed. Returns the token's id."""
    with app.state.session_factory() as session:
        token_id = session.scalars(select(QueueToken.id).where(QueueToken.token == RAFIQ)).one()
    response = ui.post(f"/doctor/visits/{token_id}", data=VISIT | changes)
    assert response.status_code == 303, response.text
    return token_id


def language_of(app: FastAPI, uhid: str = "KM1-002871") -> str:
    with app.state.session_factory() as session:
        return session.scalars(select(Patient.language).where(Patient.uhid == uhid)).one()


def test_the_printout_puts_the_generic_first_and_the_doctors_registration(
    app: FastAPI, ui: TestClient
) -> None:
    token_id = signed_visit(app, ui)

    page = ui.get(f"/doctor/visits/{token_id}/print").text

    assert page.index("Paracetamol 650 mg") < page.index("Testdolo 650")  # generic, then brand
    assert "Rafiq Ali" in page and "KM1-002871" in page and "Test viral fever" in page
    assert "morning 1" in page and "after food" in page and "for 5 days" in page
    assert "May cause sleepiness" in page and "Plenty of fluids" in page
    assert "10-12-2026" in page  # the follow-up date, as every date prints
    assert "Dr. A. Rao" in page and "MBBS, MD" in page and "WBMC" in page and "TEST-12345" in page


def test_without_a_language_chosen_only_english_prints(app: FastAPI, ui: TestClient) -> None:
    token_id = signed_visit(app, ui)

    page = ui.get(f"/doctor/visits/{token_id}/print").text

    assert "सुबह" not in page and "সকাল" not in page


def test_the_language_chosen_on_the_preview_prints_and_is_remembered(
    app: FastAPI, ui: TestClient
) -> None:
    token_id = signed_visit(app, ui)

    response = ui.post(f"/doctor/visits/{token_id}/print/language", data={"language": "bn"})
    page = ui.get(f"/doctor/visits/{token_id}/print").text

    assert response.status_code == 303
    assert language_of(app) == "bn"
    assert "সকাল 1" in page and "খাওয়ার পরে" in page  # morning 1, after food, in Bengali
    assert "morning 1" in page  # English stays
    with app.state.session_factory() as session:
        event = session.scalars(
            select(audit.AuditEvent).order_by(audit.AuditEvent.seq.desc())
        ).first()
    assert event is not None and event.action == "patient.language_changed"


def test_an_unknown_language_is_refused(app: FastAPI, ui: TestClient) -> None:
    token_id = signed_visit(app, ui)

    response = ui.post(f"/doctor/visits/{token_id}/print/language", data={"language": "xx"})

    assert response.status_code == 422 and language_of(app) == ""


def test_a_changed_consultation_prints_its_newest_version(app: FastAPI, ui: TestClient) -> None:
    token_id = signed_visit(app, ui)
    shorter = VISIT | {"dose": ["1-0-1 x3d AF", "0-0-1 x3d"], "reason": "Shorter course"}
    ui.post(f"/doctor/visits/{token_id}/change", data=shorter)

    page = ui.get(f"/doctor/visits/{token_id}/print").text

    assert "for 3 days" in page and "for 5 days" not in page and "Version 2" in page


def test_an_unsigned_visit_has_nothing_to_print(app: FastAPI, ui: TestClient) -> None:
    with app.state.session_factory() as session:
        token_id = session.scalars(select(QueueToken.id).where(QueueToken.token == RAFIQ)).one()

    assert ui.get(f"/doctor/visits/{token_id}/print").status_code == 404


def test_a_missing_registration_number_is_pointed_out_on_screen(
    app: FastAPI, ui: TestClient
) -> None:
    token_id = signed_visit(app, ui)
    with app.state.session_factory() as session:
        rao = session.scalars(
            select(Practitioner).where(Practitioner.full_name == "Dr. A. Rao")
        ).one()
        rao.registration_number = ""
        session.commit()

    page = ui.get(f"/doctor/visits/{token_id}/print").text

    assert "has no registration number" in page


def test_the_signed_visit_offers_the_printout(app: FastAPI, ui: TestClient) -> None:
    token_id = signed_visit(app, ui)

    page = ui.get(f"/doctor/visits/{token_id}").text

    assert f'href="/doctor/visits/{token_id}/print"' in page


def test_printing_needs_permission_to_see_patients(app: FastAPI, ui: TestClient) -> None:
    token_id = signed_visit(app, ui)
    restrict(app, "billing.create")

    assert ui.get(f"/doctor/visits/{token_id}/print").status_code == 403
    response = ui.post(f"/doctor/visits/{token_id}/print/language", data={"language": "hi"})
    assert response.status_code == 403 and language_of(app) == ""


def test_the_language_choice_carries_the_security_token(app: FastAPI, ui: TestClient) -> None:
    """The print frame does not load the app's script, which adds the CSRF token to forms, so
    the language form carries it itself (without it the choice was refused as expired)."""
    token_id = signed_visit(app, ui)

    page = ui.get(f"/doctor/visits/{token_id}/print").text

    form = page[page.index('action="/doctor/visits/') :]
    assert 'name="csrf_token" value="' in form[: form.index("</form>")]
