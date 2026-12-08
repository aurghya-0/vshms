"""Settings → Audit log: who did what and when, filtered by day, person and area, with a check
that the log is intact and a CSV download. Synthetic data only."""

from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from tests.helpers import IST_NOW, restrict, seed_opd, signed_in_client
from vshms.core import audit, audit_log
from vshms.core.accounts import User


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def add_events(app: FastAPI) -> str:
    """Three events: two by the signed-in tester today, one by the system yesterday."""
    with app.state.session_factory() as session:
        tester = session.scalars(select(User).where(User.username == "tester")).one()
        audit.record(
            session, action="opd.test_called", now=IST_NOW, actor_id=tester.id,
            entity_type="opd_token", entity_id="tok-1", detail={"token": "A-08"},
        )  # fmt: skip
        audit.record(session, action="invoice.test_made", now=IST_NOW, actor_id=tester.id,
                     detail={"number": "=1+2"})  # fmt: skip
        audit.record(session, action="backup.test_done", now=IST_NOW - timedelta(days=1))
        session.commit()
        return tester.id


def test_the_log_lists_who_did_what_and_when(app: FastAPI, ui: TestClient) -> None:
    add_events(app)

    page = ui.get("/settings/audit").text

    assert "Opd test called" in page and "token: A-08" in page
    assert "03-12-2026" in page and "02-12-2026" in page and "System" in page


def test_the_log_filters_by_day_person_and_area(app: FastAPI, ui: TestClient) -> None:
    tester_id = add_events(app)

    by_day = ui.get("/settings/audit?since=2026-12-02&until=2026-12-02").text
    by_person = ui.get(f"/settings/audit?who={tester_id}").text
    by_area = ui.get("/settings/audit?area=invoice").text

    assert "Backup test done" in by_day and "Opd test called" not in by_day
    assert "Opd test called" in by_person and "Backup test done" not in by_person
    assert "Invoice test made" in by_area and "Opd test called" not in by_area


def test_the_log_is_paged_newest_first(app: FastAPI, ui: TestClient) -> None:
    with app.state.session_factory() as session:
        for n in range(audit_log.PAGE + 5):
            audit.record(session, action=f"test.step_{n:03d}", now=IST_NOW + timedelta(seconds=n))
        session.commit()

    first = ui.get("/settings/audit?area=test").text
    second = ui.get("/settings/audit?area=test&page=2").text

    assert "Test step 104" in first and "Test step 004" not in first
    assert "Test step 004" in second and "Older" in first


def test_the_check_reports_an_intact_log_and_an_altered_one(app: FastAPI, ui: TestClient) -> None:
    add_events(app)

    intact = ui.get("/settings/audit?check=1").text
    with app.state.engine.begin() as connection:  # tamper behind the app's back
        connection.execute(text("drop trigger if exists core_audit_event_no_update"))
        connection.execute(
            text("update core_audit_event set detail = '{}' where action = 'opd.test_called'")
        )
    altered = ui.get("/settings/audit?check=1").text

    assert "The log is intact." in intact
    assert "The log has been altered" in altered


def test_the_csv_download_keeps_spreadsheets_from_running_formulas(
    app: FastAPI, ui: TestClient
) -> None:
    add_events(app)

    response = ui.get("/settings/audit.csv?area=invoice")

    assert response.headers["content-type"].startswith("text/csv")
    body = response.content.decode("utf-8-sig")
    assert "invoice.test_made" in body and "number: =1+2" in body
    assert "\n=" not in body and ",=" not in body


def test_the_log_needs_the_audit_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "settings.modules", "reports.view")

    assert ui.get("/settings/audit").status_code == 403
    assert ui.get("/settings/audit.csv").status_code == 403
