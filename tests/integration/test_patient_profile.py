"""The patient page: who may open it, and which parts each role sees (synthetic data)."""

from datetime import date

from fastapi import FastAPI

from tests.helpers import restrict, signed_in_client
from tests.unit.ipd.conftest import NOW, make_patient
from vshms.billing.models import Invoice
from vshms.core import modules
from vshms.db import Base

UHID = "KM1-000001"


def seed(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        patient = make_patient(session, 1)
        patient.allergy = "Penicillin"
        session.add(Invoice(
            number="R1/26-27/00004", invoice_date=date(2026, 12, 1), created=NOW,
            patient_id=patient.id, subtotal_paise=50_000, net_paise=50_000,
        ))  # fmt: skip
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        session.commit()


def test_the_desk_opens_a_patient_with_their_bills(app: FastAPI) -> None:
    seed(app)
    with signed_in_client(app, "patient.view", "billing.view", "ipd.view") as client:
        response = client.get(f"/patients/{UHID}")

    assert response.status_code == 200
    page = response.text
    assert "Test Patient 1" in page and "Penicillin" in page and "40 Y" in page
    assert "R1/26-27/00004" in page and "500.00" in page
    assert "Admissions" in page and "Never admitted." in page


def test_without_billing_and_ipd_those_parts_are_left_out(app: FastAPI) -> None:
    seed(app)
    with signed_in_client(app, "patient.view") as client:
        page = client.get(f"/patients/{UHID}").text

    assert "Test Patient 1" in page
    assert "R1/26-27/00004" not in page and "OPD bills" not in page
    assert "Never admitted." not in page


def test_opening_a_patient_needs_patient_view(app: FastAPI) -> None:
    seed(app)
    with signed_in_client(app, "stock.view") as client:
        refused = client.get(f"/patients/{UHID}").status_code
        restrict(app, "patient.view")
        allowed = client.get(f"/patients/{UHID}").status_code

    assert (refused, allowed) == (403, 200)


def test_an_unknown_uhid_is_not_found(app: FastAPI) -> None:
    seed(app)
    with signed_in_client(app, "patient.view") as client:
        assert client.get("/patients/KM1-999999").status_code == 404


def test_search_results_link_to_the_patient(app: FastAPI) -> None:
    seed(app)
    with signed_in_client(app, "patient.view", "queue.manage") as client:
        found = client.get("/patients/search?q=Test+Patient").text

    assert f'href="/patients/{UHID}"' in found


def test_the_new_patient_form_is_not_taken_for_a_uhid(app: FastAPI) -> None:
    seed(app)
    with signed_in_client(app, "patient.view", "patient.register") as client:
        page = client.get("/patients/new").text

    assert "Patient not found." not in page and "<form" in page


def test_printing_the_card_and_billing_are_keys(app: FastAPI) -> None:
    seed(app)
    with signed_in_client(app, "patient.view", "billing.create") as client:
        biller = client.get(f"/patients/{UHID}").text
        restrict(app, "patient.view")
        viewer = client.get(f"/patients/{UHID}").text

    assert 'data-key="Alt+P"' in biller and f"/patients/{UHID}/card" in biller
    assert 'data-key="Alt+B"' in biller and f"/billing/new?uhid={UHID}" in biller
    assert 'data-key="Alt+P"' in viewer and 'data-key="Alt+B"' not in viewer
