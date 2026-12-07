"""Settings → Modules → Closing the day: when the day ends, and manual closing with a count."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import restrict, signed_in_client
from vshms.billing import closing
from vshms.db import Base


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app) as client:
        yield client


def saved(app: FastAPI) -> closing.Policy:
    with app.state.session_factory() as session:
        return closing.policy(session)


def test_the_page_shows_10_pm_and_closing_by_itself_until_changed(ui: TestClient) -> None:
    page = ui.get("/settings/modules").text

    assert "Closing the day" in page
    assert '<option value="1320" selected>22:00</option>' in page
    assert (
        'name="manual" value="1" >' in page
        or 'name="manual" value="1" \n' in page
        or ('id="manual" type="checkbox" name="manual" value="1" checked' not in page)
    )


def test_an_administrator_sets_midnight_and_manual_closing(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/settings/modules/closing", data={"day_ends": "1440", "manual": "1"})

    assert response.status_code == 303 and "Saved" in response.headers["location"]
    assert saved(app) == closing.Policy(1440, True)
    page = ui.get("/settings/modules").text
    assert '<option value="1440" selected>Midnight</option>' in page
    assert 'value="1" checked' in page


def test_an_unchecked_box_turns_manual_closing_off(app: FastAPI, ui: TestClient) -> None:
    ui.post("/settings/modules/closing", data={"day_ends": "1320", "manual": "1"})

    ui.post("/settings/modules/closing", data={"day_ends": "1320"})

    assert saved(app) == closing.Policy(1320, False)


def test_a_time_outside_noon_to_midnight_is_refused(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/settings/modules/closing", data={"day_ends": "480"})

    assert "between%20noon%20and%20midnight" in response.headers["location"]
    assert saved(app) == closing.Policy()


def test_someone_without_the_modules_setting_cannot_change_closing(
    app: FastAPI, ui: TestClient
) -> None:
    restrict(app, "billing.close")

    response = ui.post("/settings/modules/closing", data={"day_ends": "1440", "manual": "1"})

    assert response.status_code == 403 and saved(app) == closing.Policy()
