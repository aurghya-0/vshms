"""OPD triage from the queue (docs/OPD.md part 2; owner's decisions, 05-12-2026): reception or a
nurse takes BP, pulse, temperature, SpO2, weight and height for a waiting patient. Every value is
optional and never holds up the queue; a second set replaces the first on screen and both stay on
record. Synthetic data only."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, seed_opd, signed_in_client
from vshms.opd.models import QueueToken, Status, Triage


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def waiting(app: FastAPI) -> str:
    with app.state.session_factory() as session:
        return session.scalars(
            select(QueueToken.id).where(QueueToken.status == Status.WAITING.value)
        ).first()  # type: ignore[return-value]


def triage_rows(app: FastAPI, token_id: str) -> list[Triage]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(Triage).where(Triage.token_id == token_id)
                                    .order_by(Triage.created_at)))  # fmt: skip


VITALS = {"systolic": "128", "diastolic": "84", "pulse": "88", "temp": "99.1", "spo2": "97",
          "weight": "62.5", "height": "158"}  # fmt: skip


def test_the_queue_offers_vitals_for_a_waiting_patient(app: FastAPI, ui: TestClient) -> None:
    page = ui.get("/queue").text

    assert f'href="/queue/{waiting(app)}/vitals"' in page


def test_vitals_are_recorded_and_shown_on_the_queue(app: FastAPI, ui: TestClient) -> None:
    token = waiting(app)

    response = ui.post(f"/queue/{token}/vitals", data=VITALS)
    queue = ui.get("/queue").text

    (row,) = triage_rows(app, token)
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert (row.systolic, row.diastolic, row.pulse, row.spo2) == (128, 84, 88, 97)
    assert (row.temp_c10, row.weight_g, row.height_mm) == (373, 62_500, 1_580)  # 99.1 °F
    assert "BP 128/84" in queue and "SpO2 97%" in queue and "99.1 °F" in queue


def test_one_reading_is_enough(app: FastAPI, ui: TestClient) -> None:
    token = waiting(app)

    response = ui.post(f"/queue/{token}/vitals", data={"weight": "8.2"})

    assert response.status_code == 303
    assert triage_rows(app, token)[0].weight_g == 8_200


def test_a_reading_that_cannot_be_right_is_refused_with_the_form_kept(
    app: FastAPI, ui: TestClient
) -> None:
    token = waiting(app)

    wrong = VITALS | {"systolic": "80", "diastolic": "90"}

    response = ui.post(f"/queue/{token}/vitals", data=wrong)

    assert response.status_code == 422
    assert "diastolic pressure must be lower" in response.text
    assert 'value="88"' in response.text  # what was typed stays
    assert triage_rows(app, token) == []


def test_taking_vitals_again_shows_the_new_set_and_keeps_the_old(
    app: FastAPI, ui: TestClient
) -> None:
    token = waiting(app)
    ui.post(f"/queue/{token}/vitals", data=VITALS)

    ui.post(f"/queue/{token}/vitals", data=VITALS | {"pulse": "76"})
    form = ui.get(f"/queue/{token}/vitals").text

    first, second = triage_rows(app, token)
    assert second.replaces_id == first.id and first.pulse == 88
    assert 'value="76"' in form  # the form opens with the newest set


def test_taking_vitals_needs_the_triage_permission(app: FastAPI, ui: TestClient) -> None:
    token = waiting(app)
    restrict(app, "patient.view", "queue.manage", "billing.create")

    queue = ui.get("/queue").text

    assert "/vitals" not in queue
    assert ui.get(f"/queue/{token}/vitals").status_code == 403
    assert ui.post(f"/queue/{token}/vitals", data=VITALS).status_code == 403


def test_an_unknown_token_is_not_found(ui: TestClient) -> None:
    assert ui.get("/queue/no-such-token/vitals").status_code == 404
