"""Settings → Modules → Printouts: the header colour on every printout and the style of printed
reports. Synthetic data only."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import restrict, signed_in_client
from vshms.admin import print_style
from vshms.db import Base

REPORT = "/reports/census/print?first=2026-12-01&last=2026-12-02"


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app) as client:
        yield client


def test_the_panel_offers_four_colours_and_three_report_styles(ui: TestClient) -> None:
    page = ui.get("/settings/modules").text

    assert "Printouts" in page
    for word in ("Green", "Red", "Blue", "Black", "Classic", "Ledger", "Plain"):
        assert word in page


def test_until_chosen_printouts_keep_the_settings_colour_and_classic_reports(
    app: FastAPI, ui: TestClient
) -> None:
    page = ui.get(REPORT).text

    assert f"--paper-accent: {app.state.settings.hospital_accent}" in page
    assert "report--classic" in page


def test_a_chosen_colour_and_style_reach_the_printed_report(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/settings/modules/printing",
                       data={"header_colour": "blue", "report_theme": "plain"})  # fmt: skip

    page = ui.get(REPORT).text

    assert response.status_code == 303 and "Saved" in response.headers["location"]
    assert f"--paper-accent: {print_style.COLOURS['blue']}" in page
    assert "report--plain" in page


def test_a_colour_not_on_the_list_is_explained(ui: TestClient) -> None:
    response = ui.post("/settings/modules/printing",
                       data={"header_colour": "#ff00ff", "report_theme": "classic"})  # fmt: skip

    assert response.status_code == 303 and "problem=" in response.headers["location"]


def test_choosing_the_print_style_needs_the_modules_permission(
    app: FastAPI, ui: TestClient
) -> None:
    restrict(app, "reports.view")

    response = ui.post("/settings/modules/printing",
                       data={"header_colour": "red", "report_theme": "ledger"})  # fmt: skip

    assert response.status_code == 403
    with app.state.session_factory() as session:
        assert print_style.current(session).header_colour == ""
