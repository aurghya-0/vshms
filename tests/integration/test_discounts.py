"""A discount needs a reason (owner's decision, 08-12-2026: anyone billing may give one, with a
reason), and Reports → Discounts lists who gave each and why. Synthetic data only."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, save_bill, seed_opd, signed_in_client
from vshms.billing.models import Invoice

BILL = {"uhid": "KM1-004102", "sid": ["cbc"], "qty": ["1"], "mode": "Cash"}
REPORT = "/reports?kind=discounts&first=2026-12-03&last=2026-12-03"


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def test_a_discount_without_a_reason_is_refused_and_the_bill_not_saved(
    app: FastAPI, ui: TestClient
) -> None:
    response = ui.post("/billing", data=BILL | {"discount": "50", "discount_reason": " "})

    assert response.status_code == 422 and "Type the reason for the discount." in response.text
    with app.state.session_factory() as session:
        assert session.scalars(select(Invoice)).first() is None


def test_the_reason_is_kept_and_shown_on_the_bill(app: FastAPI, ui: TestClient) -> None:
    bill_id = save_bill(ui, discount="50", discount_reason="Hospital staff family")

    page = ui.get(f"/billing/bills/{bill_id}").text

    assert "Hospital staff family" in page
    with app.state.session_factory() as session:
        assert session.get(Invoice, bill_id).discount_reason == "Hospital staff family"  # type: ignore[union-attr]


def test_the_reason_box_appears_once_a_discount_is_typed(ui: TestClient) -> None:
    without = ui.post("/billing/lines", data=BILL).text
    with_one = ui.post("/billing/lines", data=BILL | {"discount": "50"}).text

    assert 'name="discount_reason"' not in without
    assert 'name="discount_reason"' in with_one


def test_the_discounts_report_lists_who_gave_each_and_why(ui: TestClient) -> None:
    save_bill(ui, discount="50", discount_reason="Senior citizen")
    save_bill(ui)  # no discount: not listed
    cancelled = save_bill(ui, discount="20", discount_reason="Mistaken entry")
    ui.post(f"/billing/bills/{cancelled}/cancel", data={"reason": "Wrong patient"})

    page = ui.get(REPORT).text
    csv = ui.get(REPORT.replace("/reports?kind=discounts&", "/reports/discounts.csv?")).text

    assert "Senior citizen" in page and "Mistaken entry" not in page
    assert "Senior citizen" in csv and "50.00" in csv


def test_the_discounts_report_needs_permission_to_see_reports(app: FastAPI, ui: TestClient) -> None:
    save_bill(ui, discount="50", discount_reason="Senior citizen")
    restrict(app, "billing.create")

    page = ui.get(REPORT)

    assert page.status_code == 403
