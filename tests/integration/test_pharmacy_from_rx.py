"""The pharmacy counter fills a sale from a signed OPD prescription (docs/OPD.md part 5): the
day's prescriptions are listed, opening one fills a shelf medicine for each prescribed line with
the patient and doctor, and the pharmacist changes brands and quantities as usual. Synthetic data
only."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import IST_NOW, restrict, seed_opd, signed_in_client
from tests.integration.test_stock_ui import item_id, store_id
from vshms.admin.models import Practitioner
from vshms.core import audit
from vshms.opd.models import QueueToken
from vshms.pharmacy import from_rx
from vshms.stock import demo_seed

RAFIQ = "A-08"  # Rafiq Ali's token, with Dr. A. Rao
VISIT = {
    "complaints": "Fever for 3 days",
    "diagnosis": "Test viral fever",
    "generic": ["Paracetamol 650 mg", "Cetirizine 10 mg", "Testamycin 250 mg"],
    "brand": ["", "", ""],
    "dose": ["1-0-1 x5d AF", "0-0-1 x3d", "1-0-1 x5d"],
    "quantity": ["", "", ""],
    "instructions": ["", "", ""],
}


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with app.state.session_factory() as session:
        demo_seed.seed(session, IST_NOW.date(), IST_NOW, "1")
        rao = session.scalars(
            select(Practitioner).where(Practitioner.full_name == "Dr. A. Rao")
        ).one()
        rao.council, rao.registration_number = "WBMC", "TEST-12345"
        session.commit()
    with signed_in_client(app) as client:
        yield client


def signed(app: FastAPI, ui: TestClient, **changes: object) -> str:
    """Signs Rafiq Ali's visit; returns the consultation's id."""
    with app.state.session_factory() as session:
        token_id = session.scalars(select(QueueToken.id).where(QueueToken.token == RAFIQ)).one()
    response = ui.post(f"/doctor/visits/{token_id}", data=VISIT | changes)
    assert response.status_code == 303, response.text[:300]
    with app.state.session_factory() as session:
        rx = from_rx.signed_on(session, IST_NOW.date())
    return rx[0].consult.id


def test_todays_signed_prescriptions_are_listed(app: FastAPI, ui: TestClient) -> None:
    consult_id = signed(app, ui)

    page = ui.get("/pharmacy/prescriptions").text

    assert "Rafiq Ali" in page and "Dr. A. Rao" in page
    assert f'href="/pharmacy?rx={consult_id}"' in page


def test_opening_a_prescription_fills_the_sale_from_the_shelf(app: FastAPI, ui: TestClient) -> None:
    consult_id = signed(app, ui)

    page = ui.get(f"/pharmacy?rx={consult_id}").text

    lines = page[page.index('id="bill-lines"') :]
    assert item_id(app, "PARA650") in lines and item_id(app, "CETZ10") in lines
    assert 'value="10" aria-label="Quantity of Paracetamol 650' in lines  # 1-0-1 for 5 days
    assert "Not on the shelf" in page  # Testamycin is not stocked
    assert f'name="rx" value="{consult_id}"' in page
    assert "Rafiq Ali" in page and "morning 1" in page


def test_a_sale_from_a_prescription_records_the_patient_and_marks_it_given(
    app: FastAPI, ui: TestClient
) -> None:
    consult_id = signed(app, ui)
    form = {"store": store_id(app, "PH1"), "rx": consult_id,
            "iid": [item_id(app, "PARA650")], "qty": ["10"]}  # fmt: skip

    sold = ui.post("/pharmacy/dispense", data=form)
    listed = ui.get("/pharmacy/prescriptions").text
    again = ui.get(f"/pharmacy?rx={consult_id}").text

    assert sold.status_code == 303, sold.text[:300]
    assert "Rafiq Ali" in ui.get(sold.headers["location"]).text
    assert ">Given<" in listed
    assert "already given against this prescription" in again
    with app.state.session_factory() as session:
        event = session.scalars(
            select(audit.AuditEvent).where(audit.AuditEvent.action == from_rx.GIVEN)
        ).one()
    assert event.entity_id == consult_id


def test_a_changed_prescription_fills_from_its_newest_version(app: FastAPI, ui: TestClient) -> None:
    consult_id = signed(app, ui)
    with app.state.session_factory() as session:
        token_id = session.scalars(select(QueueToken.id).where(QueueToken.token == RAFIQ)).one()
    shorter = VISIT | {"dose": ["1-0-1 x3d AF", "0-0-1 x3d", "1-0-1 x5d"], "reason": "Shorter"}
    ui.post(f"/doctor/visits/{token_id}/change", data=shorter)

    page = ui.get(f"/pharmacy?rx={consult_id}").text

    assert 'value="6" aria-label="Quantity of Paracetamol 650' in page


def test_the_brand_written_is_preferred_when_it_is_on_the_shelf(
    app: FastAPI, ui: TestClient
) -> None:
    consult_id = signed(app, ui, generic=["Paracetamol", "", ""], brand=["", "", ""],
                        dose=["1-0-1 x5d", "", ""])  # fmt: skip
    with app.state.session_factory() as session:
        rx = from_rx.get(session, consult_id)
        assert rx is not None
        first = from_rx.picks(session, rx, store_id=store_id(app, "PH1"), today=IST_NOW.date())

    assert first[0].item is not None and first[0].item.name.startswith("Paracetamol")


def test_an_unknown_prescription_is_not_found(ui: TestClient) -> None:
    assert ui.get("/pharmacy?rx=no-such-id").status_code == 404


def test_the_prescription_list_needs_permission_to_dispense(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "patient.view")

    assert ui.get("/pharmacy/prescriptions").status_code == 403
