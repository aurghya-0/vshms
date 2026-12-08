"""Cancelling an OPD bill (owner's decision, 08-12-2026): the whole bill is cancelled with a
reason and the money given back; the counter then makes a new bill for what was done. No part
refunds. A reprint shows CANCELLED. Synthetic data only."""

import re
from collections.abc import Iterator
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, save_bill, seed_opd, signed_in_client
from vshms.billing.models import Invoice, InvoiceVoid
from vshms.core.audit import AuditEvent


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


@pytest.fixture
def bill(ui: TestClient) -> str:
    form = {"uhid": "KM1-004102", "token": "A-06", "mode": "Cash"}
    return save_bill(ui, sid=["consult", "cbc"], qty=["1", "1"], **form)


def cancel(ui: TestClient, bill: str, reason: str = "X-ray not done; billed again"):  # type: ignore[no-untyped-def]
    return ui.post(f"/billing/bills/{bill}/cancel", data={"reason": reason})


def test_the_bill_offers_cancelling_to_someone_who_may_refund(ui: TestClient, bill: str) -> None:
    page = ui.get(f"/billing/bills/{bill}").text

    title = page[: page.index("</title>")]
    body = page[page.index("<body") :]
    assert "data-dialog" not in title  # the box belongs on the screen, not in the window title
    assert f'action="/billing/bills/{bill}/cancel"' in body and 'data-dialog="cancel"' in body


def test_cancelling_keeps_the_bill_and_records_why(app: FastAPI, ui: TestClient, bill: str) -> None:
    response = cancel(ui, bill)

    page = ui.get(response.headers["location"]).text
    assert response.status_code == 303 and "Bill cancelled" in unquote(response.headers["location"])
    assert "Cancelled" in page and "X-ray not done; billed again" in page
    assert "Bill saved" not in page and "Cancel this bill" not in page
    assert "Given back" in page and "Paid in full" not in page
    assert "/billing/new?uhid=KM1-004102&amp;token=A-06" in page  # make the new bill
    with app.state.session_factory() as session:
        invoice = session.get(Invoice, bill)
        void = session.scalars(select(InvoiceVoid)).one()
        event = session.scalars(select(AuditEvent).where(AuditEvent.action == "invoice.voided"))
        assert invoice is not None and invoice.net_paise > 0  # the bill itself is unchanged
        assert void.invoice_id == bill and void.reason == "X-ray not done; billed again"
        assert event.one().entity_id == bill


def test_a_cancel_needs_a_reason(app: FastAPI, ui: TestClient, bill: str) -> None:
    response = cancel(ui, bill, reason="  ")

    assert response.status_code == 303 and "problem=" in response.headers["location"]
    with app.state.session_factory() as session:
        assert session.scalars(select(InvoiceVoid)).first() is None


def test_a_bill_is_cancelled_once(ui: TestClient, bill: str) -> None:
    cancel(ui, bill)

    again = cancel(ui, bill)

    assert "already cancelled" in unquote(again.headers["location"])


def test_cancelling_needs_the_refund_permission(app: FastAPI, ui: TestClient, bill: str) -> None:
    restrict(app, "billing.view", "billing.create")

    page = ui.get(f"/billing/bills/{bill}").text
    response = cancel(ui, bill)

    assert "Cancel this bill" not in page
    assert response.status_code == 403
    with app.state.session_factory() as session:
        assert session.scalars(select(InvoiceVoid)).first() is None


def receipt_length(html: str) -> int:
    return int(re.search(r"size: 80mm (\d+)mm", html).group(1))  # type: ignore[union-attr]


def test_a_reprint_of_a_cancelled_bill_says_so(ui: TestClient, bill: str) -> None:
    before = receipt_length(ui.get(f"/billing/bills/{bill}/receipt").text)
    cancel(ui, bill)

    a4 = ui.get(f"/billing/bills/{bill}/print").text
    receipt = ui.get(f"/billing/bills/{bill}/receipt").text

    for printed in (a4, receipt):
        sheet = printed[printed.index("<article") : printed.rindex("</article>")]
        assert "CANCELLED" in sheet and "X-ray not done; billed again" in sheet
    assert receipt_length(receipt) >= before + 8  # two more rows on the roll


def test_an_unknown_bill_cannot_be_cancelled(ui: TestClient) -> None:
    assert cancel(ui, "no-such-bill").status_code == 404
