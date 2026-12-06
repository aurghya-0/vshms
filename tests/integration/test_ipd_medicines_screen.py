"""Issuing and returning medicines on the admission page (synthetic data only)."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.unit.ipd.conftest import make_patient
from tests.unit.stock.factories import make_item, receive
from vshms.core import modules
from vshms.core.clock import INDIA
from vshms.db import Base
from vshms.ipd import admissions as adm
from vshms.ipd import beds
from vshms.ipd.models import BillingMode, IpdCharge
from vshms.stock import queries
from vshms.stock import services as stock
from vshms.stock.models import DrugSchedule, StoreKind

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=INDIA)


@pytest.fixture
def ward(app: FastAPI) -> dict[str, str]:
    """IPD on; a patient in G-01 since yesterday; paracetamol and alprazolam in the pharmacy."""
    Base.metadata.create_all(app.state.engine)
    now = datetime.now(INDIA)
    entry = adm.Entry("a", now, may_enter_late=True, late_reason="Register")
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        category = beds.add_category(session, name="General", icu=False,
                                     rates=beds.Rates(80_000), actor_id="a", now=NOW)  # fmt: skip
        w = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
        (bed,) = beds.add_beds(session, ward_id=w.id, first_label="G-01", count=1, room="",
                               category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
        store = stock.create_store(session, code="PH1", name="Main pharmacy",
                                   kind=StoreKind.PHARMACY)  # fmt: skip
        supplier = stock.create_supplier(session, name="Test Distributors",
                                         gstin="19AAAAA0000A1Z5")  # fmt: skip
        para = make_item(session)
        receive(session, store, supplier, para, quantity=100, batch_no="P1", today=now.date())
        alpraz = make_item(session, "ALPRAZ", schedule=DrugSchedule.H1)
        receive(session, store, supplier, alpraz, quantity=20, today=now.date())
        admitted = now - timedelta(days=1)
        admission = adm.admit(session, patient_id=make_patient(session, 1).id, bed_id=bed.id,
                              admitted_at=admitted, billing_mode=BillingMode.RUNNING,
                              entry=entry, device_code="1", today=admitted.date())  # fmt: skip
        session.commit()
        return {"page": f"/ipd/admissions/{admission.id}", "store": store.id, "para": para.id,
                "alpraz": alpraz.id}  # fmt: skip


def give(ward: dict[str, str], item: str, qty: str, **extra: str) -> dict[str, str]:
    return {"store_id": ward["store"], "item_id": ward[item], "quantity": qty,
            "charge_date": datetime.now(INDIA).date().isoformat(), **extra}  # fmt: skip


def medicine_lines(app: FastAPI) -> list[IpdCharge]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(IpdCharge).where(IpdCharge.kind == "medicine")
                                    .order_by(IpdCharge.entered_at)))  # fmt: skip


def on_hand(app: FastAPI, ward: dict[str, str], item: str) -> int:
    with app.state.session_factory() as session:
        return queries.on_hand(session, ward["store"], ward[item])


def test_the_search_shows_what_is_usable(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "pharmacy.dispense") as client:
        found = client.get("/ipd/medicines/items", params={"q": "para"}).text
        none = client.get("/ipd/medicines/items", params={"q": "zzz"}).text

    assert "Item PARA500" in found and "usable 100" in found
    assert "No medicine matches" in none


def test_a_nurse_issues_and_takes_back_medicines(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "pharmacy.dispense", "pharmacy.return") as client:
        page = client.get(ward["page"]).text
        issued = client.post(ward["page"] + "/medicines", data=give(ward, "para", "10"),
                             follow_redirects=True).text  # fmt: skip
        (line,) = medicine_lines(app)
        back = client.post(ward["page"] + f"/medicines/{line.id}/return",
                           data={"quantity": "4", "reason": "Not used"},
                           follow_redirects=True).text  # fmt: skip

    assert "Issue medicines" in page and "Prescription, for scheduled drugs" not in page
    assert "Medicine issued" in issued and "Item PARA500 (batch P1)" in issued
    assert "Medicine taken back" in back and "Returned: Item PARA500" in back
    assert 'data-most="6"' in back  # only what is left can come back (pre-filled in the box)
    assert [(c.qty, c.amount_paise) for c in medicine_lines(app)] == [(10, 3000), (-4, -1200)]
    assert on_hand(app, ward, "para") == 94


def test_scheduled_drugs_need_a_pharmacist(app: FastAPI, ward: dict[str, str]) -> None:
    rx = {"prescriber_name": "Dr Test", "prescriber_reg": "WBMC/00000",
          "prescription_ref": "IPD chart"}  # fmt: skip
    with signed_in_client(app, "ipd.view", "pharmacy.dispense") as client:
        refused = client.post(ward["page"] + "/medicines", data=give(ward, "alpraz", "2", **rx),
                              follow_redirects=True).text  # fmt: skip
        restrict(app, "ipd.view", "pharmacy.dispense", "pharmacy.dispense_scheduled")
        page = client.get(ward["page"]).text
        client.post(ward["page"] + "/medicines", data=give(ward, "alpraz", "2", **rx))

    assert "a pharmacist must dispense it" in refused
    assert "Prescription, for scheduled drugs" in page
    assert on_hand(app, ward, "alpraz") == 18


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"quantity": "0"}, "how many tablets"),
        ({"quantity": "ten"}, "how many tablets"),
        ({"item_id": ""}, "Choose the medicine"),
        ({"quantity": "500"}, "stock"),
    ],
)
def test_issue_problems_come_back_as_a_message(
    app: FastAPI, ward: dict[str, str], change: dict[str, str], message: str
) -> None:
    with signed_in_client(app, "ipd.view", "pharmacy.dispense") as client:
        page = client.post(ward["page"] + "/medicines", data={**give(ward, "para", "1"), **change},
                           follow_redirects=True).text  # fmt: skip

    assert message in page
    assert medicine_lines(app) == []


def test_nothing_left_to_return_hides_the_return(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "pharmacy.dispense", "pharmacy.return") as client:
        client.post(ward["page"] + "/medicines", data=give(ward, "para", "2"))
        (line,) = medicine_lines(app)
        page = client.post(ward["page"] + f"/medicines/{line.id}/return",
                           data={"quantity": "2", "reason": "Not used"},
                           follow_redirects=True).text  # fmt: skip

    assert "/return" not in page
    assert on_hand(app, ward, "para") == 100


def test_a_return_needs_a_whole_number(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "pharmacy.dispense", "pharmacy.return") as client:
        client.post(ward["page"] + "/medicines", data=give(ward, "para", "5"))
        (line,) = medicine_lines(app)
        page = client.post(ward["page"] + f"/medicines/{line.id}/return",
                           data={"quantity": "x", "reason": "Not used"},
                           follow_redirects=True).text  # fmt: skip

    assert "how many are coming back" in page


@pytest.mark.parametrize(
    ("method", "path", "needs"),
    [
        ("get", "/ipd/medicines/items?q=para", "pharmacy.dispense"),
        ("post", "/medicines", "pharmacy.dispense"),
        ("post", "/medicines/x/return", "pharmacy.return"),
    ],
)
def test_medicine_actions_need_their_permission(
    app: FastAPI, ward: dict[str, str], method: str, path: str, needs: str
) -> None:
    url = path if path.startswith("/ipd/medicines") else ward["page"] + path
    call = (lambda c: c.get(url)) if method == "get" else (lambda c: c.post(url, data={}))
    with signed_in_client(app, "ipd.view") as client:
        refused = call(client)
        restrict(app, "ipd.view", needs)
        allowed = call(client)

    assert refused.status_code == 403
    assert allowed.status_code in (200, 303)
