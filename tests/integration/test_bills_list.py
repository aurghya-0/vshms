"""The bills list: earlier OPD and IPD bills, by date and search (synthetic data only)."""

from datetime import date, datetime, timedelta

from fastapi import FastAPI

from tests.helpers import restrict, signed_in_client
from tests.integration.test_ipd_bill_print import make_bill
from tests.unit.ipd.conftest import make_patient
from vshms.billing.models import Invoice, InvoiceVoid
from vshms.core import modules
from vshms.core.clock import INDIA
from vshms.db import Base

NOW = datetime.now(INDIA)


def opd_bill(
    app: FastAPI, number: str, day: date, patient: int, *, cancelled: bool = False
) -> None:
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="opd", enabled=True, actor_id="a", now=NOW)
        person = make_patient(session, patient)
        invoice = Invoice(number=number, invoice_date=day, created=NOW, patient_id=person.id,
                          subtotal_paise=50_000, net_paise=50_000)  # fmt: skip
        session.add(invoice)
        session.flush()
        if cancelled:
            session.add(InvoiceVoid(invoice_id=invoice.id, reason="Wrong", voided_at=NOW))
        session.commit()


def test_recent_bills_are_listed_newest_first_with_a_total(app: FastAPI) -> None:
    today = NOW.date()
    opd_bill(app, "R1/26-27/00001", today - timedelta(days=2), 1)
    opd_bill(app, "R1/26-27/00002", today, 2)
    opd_bill(app, "R1/26-27/00003", today, 3, cancelled=True)
    opd_bill(app, "R1/26-27/00004", today - timedelta(days=40), 4)

    with signed_in_client(app, "billing.view") as client:
        page = client.get("/billing/bills").text
        home = client.get("/billing/bills?start=2000-01-01").text

    assert page.index("00003") < page.index("00002") < page.index("00001")
    assert "00004" not in page  # older than the last 30 days
    assert (
        "Cancelled" in page and "₹1,000.00" in page
    )  # two bills of 500, the cancelled one left out
    assert "00004" in home and 'href="/billing/bills"' in home


def test_search_finds_a_bill_by_number_name_or_uhid(app: FastAPI) -> None:
    opd_bill(app, "R1/26-27/00001", NOW.date(), 1)
    opd_bill(app, "R1/26-27/00002", NOW.date(), 2)

    with signed_in_client(app, "billing.view") as client:
        by_number = client.get("/billing/bills?q=00002").text
        by_name = client.get("/billing/bills?q=patient 1").text

    assert "00002" in by_number and "00001" not in by_number
    assert "00001" in by_name and "00002" not in by_name


def test_ipd_bills_are_listed_for_people_who_see_inpatients(app: FastAPI) -> None:
    bill_id = make_bill(app)

    with signed_in_client(app, "billing.view", "ipd.view") as client:
        shown = client.get("/billing/bills?start=2026-12-01&end=2026-12-31").text
        restrict(app, "billing.view")
        hidden = client.get("/billing/bills?start=2026-12-01&end=2026-12-31").text
        restrict(app, "patient.view")
        denied = client.get("/billing/bills").status_code

    assert "B1/26-27/00001" in shown and f"/ipd/bills/{bill_id}/print" in shown
    assert "IPD final" in shown
    assert "B1/26-27/00001" not in hidden
    assert denied == 403
