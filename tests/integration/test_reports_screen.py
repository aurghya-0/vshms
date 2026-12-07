"""Reports: collections, closings, census, doctor-wise revenue and dues, on screen, as CSV and
printed. Synthetic data only."""

import csv
import io
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import restrict, signed_in_client
from tests.unit.billing.test_closing import bill, services_rate
from tests.unit.ipd.conftest import make_patient
from vshms.billing import closing
from vshms.core.clock import INDIA
from vshms.db import Base

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=INDIA)


def at(hour: int, day: int = 10) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=INDIA)


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW.astimezone(UTC)
    with app.state.session_factory() as session:
        services_rate(session)
        patient = make_patient(session, 1)
        bill(session, patient, at(9, day=9), "Cash")
        closing.close_automatically(session, now=at(23, day=9).astimezone(UTC))
        bill(session, patient, at(9), "Cash")
        bill(session, patient, at(11), "UPI", received=30_000)  # ₹200 still owed
        session.commit()
    with signed_in_client(app) as client:
        yield client


def test_collections_show_todays_money_by_mode_with_a_total(ui: TestClient) -> None:
    page = ui.get("/reports").text

    assert "Collections" in page and "10-12-2026" in page
    assert "OPD bills" in page and "500.00" in page and "300.00" in page
    assert "800.00" in page  # the total of cash and UPI


def test_every_report_opens_over_a_date_range(ui: TestClient) -> None:
    for kind, words in [("closings", "Not counted"), ("census", "OPD visits"),
                        ("doctors", "No doctor named"), ("dues", "200.00")]:  # fmt: skip
        page = ui.get(f"/reports?kind={kind}&first=2026-12-09&last=2026-12-10").text

        assert words in page, kind


def test_a_csv_file_has_the_same_rows_with_plain_figures(ui: TestClient) -> None:
    response = ui.get("/reports/collections.csv?first=2026-12-09&last=2026-12-10")

    assert response.status_code == 200
    assert "collections-2026-12-09-to-2026-12-10.csv" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0][:3] == ["Day", "Computer", "For"]
    assert rows[-1][0] == "Total" and rows[-1][6] == "1300.00"
    assert [r[0] for r in rows[1:-1]] == ["09-12-2026", "10-12-2026"]


def test_the_report_prints_on_a4(ui: TestClient) -> None:
    page = ui.get("/reports/census/print?first=2026-12-10&last=2026-12-10").text

    assert "Daily census" in page and "sheet--landscape" in page
    assert "/reports?kind=census" in page  # the way back


def test_a_range_backwards_is_explained_not_a_crash(ui: TestClient) -> None:
    page = ui.get("/reports?kind=census&first=2026-12-10&last=2026-12-01").text

    assert "The first day comes after the last day." in page
    assert ui.get("/reports/census.csv?first=2026-12-10&last=2026-12-01").status_code == 400


def test_reports_need_the_reports_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "billing.view", "billing.close")

    assert ui.get("/reports").status_code == 403
    assert ui.get("/reports/dues.csv").status_code == 403
    assert ui.get("/reports/dues/print").status_code == 403
    assert "/reports" not in ui.get("/billing/closing").text


def test_someone_with_the_reports_permission_sees_the_menu_link(
    app: FastAPI, ui: TestClient
) -> None:
    restrict(app, "reports.view", "billing.close")

    assert ui.get("/reports").status_code == 200
    assert 'href="/reports"' in ui.get("/billing/closing").text


def test_the_date_range_does_not_fill_the_toolbar_search_box(ui: TestClient) -> None:
    page = ui.get("/reports?kind=census&first=2026-12-09&last=2026-12-10").text

    assert 'value="first=' not in page
