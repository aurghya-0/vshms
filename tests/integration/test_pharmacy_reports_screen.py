"""The pharmacy tabs of Reports: sales by day, sales by medicine and the Schedule H1, X and
narcotics registers, on screen, as CSV and printed; pharmacists see these and nothing else.
Synthetic data only."""

import csv
import io
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.unit.stock.factories import USER, make_item, receive
from vshms.core import modules
from vshms.core.accounts import User
from vshms.core.audit import AuditEvent
from vshms.core.clock import INDIA
from vshms.db import Base
from vshms.pharmacy import services as ph
from vshms.pharmacy.services import DispenseRequest, PatientRef, Prescriber
from vshms.stock import services as stock
from vshms.stock.models import DrugSchedule, StoreKind

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=INDIA).astimezone(UTC)
RANGE = "first=2026-12-10&last=2026-12-10"


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="pharmacy", enabled=True, actor_id="a", now=NOW)
        store = stock.create_store(session, code="PH1", name="Pharmacy", kind=StoreKind.PHARMACY)
        supplier = stock.create_supplier(session, name="Test Distributors")
        para = make_item(session)  # MRP 30.00 a strip of 10
        cefix = make_item(session, "CEFIX", schedule=DrugSchedule.H1)
        for item in (para, cefix):
            receive(session, store, supplier, item, quantity=100, today=date(2026, 12, 1))
        sell = {"store_id": store.id, "pharmacist_id": USER, "today": date(2026, 12, 10),
                "now": NOW, "may_dispense_scheduled": True}  # fmt: skip
        ph.dispense(session, requests=[DispenseRequest(para.id, 20)], **sell)  # type: ignore[arg-type]
        ph.dispense(session, requests=[DispenseRequest(cefix.id, 10)],
                    patient=PatientRef("p-1", "Test Patient Roy", "12 Sample Road"),
                    prescriber=Prescriber("Dr Test Sen", "WBMC-0000"), prescription_ref="Rx 41",
                    **sell)  # type: ignore[arg-type]  # fmt: skip
        session.add(User(id="u-second", username="second", full_name="Test Pharmacist Two"))
        for code, schedule in (("ALPRAX", DrugSchedule.X), ("MORPH", DrugSchedule.NDPS)):
            drug = make_item(session, code, schedule=schedule)
            receive(session, store, supplier, drug, quantity=50, today=date(2026, 12, 1))
            ph.dispense(session, requests=[DispenseRequest(drug.id, 4)],
                        patient=PatientRef("p-2", "Test Patient Pal", "3 Sample Lane"),
                        prescriber=Prescriber("Dr Test Ghosh", "WBMC-1111"),
                        prescription_ref=f"Rx {code}", second_signer_id="u-second",
                        **sell)  # type: ignore[arg-type]  # fmt: skip
        session.commit()
    with signed_in_client(app) as client:
        yield client


def test_pharmacy_sales_show_the_days_counter_money(ui: TestClient) -> None:
    page = ui.get(f"/reports?kind=pharmacy&{RANGE}").text

    assert "Pharmacy sales" in page and "10-12-2026" in page
    assert "114.00" in page  # 20 + 10 + 4 + 4 tablets, each at 3.00


def test_sales_by_medicine_list_each_medicine(ui: TestClient) -> None:
    page = ui.get(f"/reports?kind=medicines&{RANGE}").text

    assert "Item PARA500" in page and "60.00" in page
    assert "Item CEFIX" in page and "H1" in page


def test_the_h1_register_shows_the_patient_and_prescriber_and_is_audited(
    app: FastAPI, ui: TestClient
) -> None:
    page = ui.get(f"/reports?kind=h1&{RANGE}").text
    ui.get(f"/reports/h1.csv?{RANGE}")
    ui.get(f"/reports/h1/print?{RANGE}")

    assert "Test Patient Roy" in page and "Dr Test Sen" in page and "WBMC-0000" in page
    assert "Item PARA500" not in page  # an unscheduled medicine is not in the register
    with app.state.session_factory() as session:
        reads = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "pharmacy.register_read")
        ).all()
    assert len(reads) == 3 and json.loads(reads[0].detail)["first"] == "2026-12-10"


def test_the_schedule_x_register_lists_only_schedule_x(ui: TestClient) -> None:
    page = ui.get(f"/reports?kind=x&{RANGE}").text

    assert "Schedule X register" in page and "Item ALPRAX" in page and "Test Patient Pal" in page
    assert "Item CEFIX" not in page and "Item MORPH" not in page


def test_the_narcotics_register_shows_who_countersigned_in_print_and_csv(ui: TestClient) -> None:
    page = ui.get(f"/reports?kind=ndps&{RANGE}").text
    printed = ui.get(f"/reports/ndps/print?{RANGE}").text
    rows = list(csv.reader(io.StringIO(ui.get(f"/reports/ndps.csv?{RANGE}").content
                                       .decode("utf-8-sig"))))  # fmt: skip

    assert "Narcotics (NDPS) register" in page and "Item MORPH" in page
    assert "Item ALPRAX" not in page
    assert "Countersigned by" in printed and "Test Pharmacist Two" in printed
    assert rows[0][-1] == "Countersigned by" and rows[1][-1] == "Test Pharmacist Two"


@pytest.mark.parametrize("kind", ["x", "ndps"])
def test_every_look_at_the_x_and_narcotics_registers_is_audited(
    app: FastAPI, ui: TestClient, kind: str
) -> None:
    ui.get(f"/reports?kind={kind}&{RANGE}")
    ui.get(f"/reports/{kind}.csv?{RANGE}")
    ui.get(f"/reports/{kind}/print?{RANGE}")

    with app.state.session_factory() as session:
        reads = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "pharmacy.register_read")
        ).all()
    assert [json.loads(r.detail)["schedule"] for r in reads] == [kind.upper()] * 3


def test_the_pharmacy_reports_save_as_csv_and_print(ui: TestClient) -> None:
    response = ui.get(f"/reports/pharmacy.csv?{RANGE}")
    printed = ui.get(f"/reports/medicines/print?{RANGE}").text

    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0][0] == "Day" and rows[1][0] == "10-12-2026" and rows[-1][0] == "Total"
    assert "Sales by medicine" in printed and "Item PARA500" in printed


def test_a_pharmacist_sees_the_pharmacy_reports_only(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "pharmacy.dispense", "pharmacy.dispense_scheduled", "stock.view")

    opened = ui.get("/reports").text
    counter = ui.get("/pharmacy").text

    assert "Pharmacy sales" in opened and "Collections" not in opened
    for kind in ("h1", "x", "ndps"):
        assert ui.get(f"/reports?kind={kind}&{RANGE}").status_code == 200
    assert ui.get(f"/reports/medicines.csv?{RANGE}").status_code == 200
    for kind in ("collections", "dues"):
        assert ui.get(f"/reports?kind={kind}").status_code == 403
        assert ui.get(f"/reports/{kind}.csv").status_code == 403
        assert ui.get(f"/reports/{kind}/print").status_code == 403
    assert 'href="/reports"' in counter


def test_the_pharmacy_reports_need_reports_or_scheduled_dispensing(
    app: FastAPI, ui: TestClient
) -> None:
    restrict(app, "pharmacy.dispense", "stock.view")  # a counter assistant

    assert ui.get("/reports").status_code == 403
    assert ui.get(f"/reports?kind=h1&{RANGE}").status_code == 403
    for kind in ("h1", "x", "ndps"):
        assert ui.get(f"/reports/{kind}.csv?{RANGE}").status_code == 403
        assert ui.get(f"/reports/{kind}/print?{RANGE}").status_code == 403
    assert 'href="/reports"' not in ui.get("/pharmacy").text


def test_the_pharmacy_tabs_are_hidden_while_the_pharmacy_is_switched_off(
    app: FastAPI, ui: TestClient
) -> None:
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="pharmacy", enabled=False, actor_id="a", now=NOW)
        session.commit()

    page = ui.get("/reports").text

    assert "Collections" in page and "Pharmacy sales" not in page
    assert ui.get(f"/reports?kind=pharmacy&{RANGE}").status_code == 404
