"""The UPI payment QR on the A4 OPD bill and the 80 mm receipt (owner's decisions, 08-12-2026):
printed only for an amount still due, once an administrator has set the UPI ID in Settings →
Modules. Synthetic data only; the UPI ID is made up."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import restrict, save_bill, seed_opd, signed_in_client
from vshms.admin import upi

VPA = "testhospital@okbank"


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def set_upi(app: FastAPI, vpa: str = VPA) -> None:
    with app.state.session_factory() as session:
        upi.set_payee(session, vpa=vpa, name="Test Hospital", actor_id="test",
                      now=datetime(2026, 12, 8, tzinfo=UTC))  # fmt: skip
        session.commit()


def part_paid(ui: TestClient) -> str:
    """A ₹200 consultation with ₹50 paid: ₹150 still due."""
    form = {"uhid": "KM1-004102", "token": "A-07", "mode": "Cash", "received": "50"}
    return save_bill(ui, sid=["consult"], qty=["1"], **form)


def receipt_length(html: str) -> int:
    return int(re.search(r"size: 80mm (\d+)mm", html).group(1))  # type: ignore[union-attr]


def test_an_amount_due_prints_a_qr_on_the_bill_and_the_receipt(
    app: FastAPI, ui: TestClient
) -> None:
    bill = part_paid(ui)
    without = receipt_length(ui.get(f"/billing/bills/{bill}/receipt").text)
    set_upi(app)

    a4 = ui.get(f"/billing/bills/{bill}/print").text
    receipt = ui.get(f"/billing/bills/{bill}/receipt").text

    for page in (a4, receipt):
        assert 'class="upi-qr"' in page
        assert "Scan to pay ₹" in page
    assert receipt_length(receipt) >= without + 30  # the roll is long enough for the QR


def test_no_qr_until_a_upi_id_is_set(ui: TestClient) -> None:
    bill = part_paid(ui)

    assert "upi-qr" not in ui.get(f"/billing/bills/{bill}/print").text
    assert "upi-qr" not in ui.get(f"/billing/bills/{bill}/receipt").text


def test_no_qr_on_a_bill_paid_in_full(app: FastAPI, ui: TestClient) -> None:
    set_upi(app)
    bill = save_bill(ui, uhid="KM1-004102", sid=["consult"], qty=["1"], mode="Cash")

    assert "upi-qr" not in ui.get(f"/billing/bills/{bill}/print").text
    assert "upi-qr" not in ui.get(f"/billing/bills/{bill}/receipt").text


def test_no_qr_on_a_cancelled_bill(app: FastAPI, ui: TestClient) -> None:
    set_upi(app)
    bill = part_paid(ui)

    ui.post(f"/billing/bills/{bill}/cancel", data={"reason": "Wrong patient"})

    assert "upi-qr" not in ui.get(f"/billing/bills/{bill}/receipt").text


def test_the_settings_panel_sets_and_clears_the_upi_id(app: FastAPI, ui: TestClient) -> None:
    saved = ui.post("/settings/modules/upi", data={"vpa": VPA, "payee_name": "Test Hospital"})
    page = ui.get("/settings/modules").text
    cleared = ui.post("/settings/modules/upi", data={"vpa": "", "payee_name": ""})

    assert saved.status_code == cleared.status_code == 303
    assert "UPI payment QR" in page and f'value="{VPA}"' in page
    with app.state.session_factory() as session:
        assert upi.current(session) is None


def test_a_wrong_upi_id_is_refused_with_a_reason(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/settings/modules/upi", data={"vpa": "not an id", "payee_name": "X"})

    assert response.status_code == 303 and "problem=" in response.headers["location"]
    with app.state.session_factory() as session:
        assert upi.current(session) is None


def test_setting_the_upi_id_needs_the_modules_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "billing.create")

    response = ui.post("/settings/modules/upi", data={"vpa": VPA, "payee_name": "Test Hospital"})

    assert response.status_code == 403
    with app.state.session_factory() as session:
        assert upi.current(session) is None
