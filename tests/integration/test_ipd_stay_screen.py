"""The discharge-day screen: a whole stay entered at once (synthetic data only)."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.unit.ipd.conftest import make_patient
from vshms.core import modules
from vshms.core.clock import INDIA
from vshms.db import Base
from vshms.ipd import admissions as adm
from vshms.ipd import beds
from vshms.ipd.models import Admission

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=INDIA)


@pytest.fixture
def ward(app: FastAPI) -> dict[str, str]:
    """IPD on; two General beds and one Private bed; one registered patient."""
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        general = beds.add_category(session, name="General", icu=False,
                                    rates=beds.Rates(80_000), actor_id="a", now=NOW)  # fmt: skip
        private = beds.add_category(session, name="Private", icu=False,
                                    rates=beds.Rates(250_000), actor_id="a", now=NOW)  # fmt: skip
        w = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
        g = beds.add_beds(session, ward_id=w.id, first_label="G-01", count=2, room="",
                          category_id=general.id, actor_id="a", now=NOW)  # fmt: skip
        (p,) = beds.add_beds(session, ward_id=w.id, first_label="P-1", count=1, room="",
                             category_id=private.id, actor_id="a", now=NOW)  # fmt: skip
        make_patient(session, 1)
        session.commit()
        return {"g1": g[0].id, "g2": g[1].id, "p1": p.id}


def day(days_ago: int) -> str:
    return (datetime.now(INDIA) - timedelta(days=days_ago)).date().isoformat()


def stay_form(ward: dict[str, str], **change: str | list[str]) -> dict[str, str | list[str]]:
    return {
        "uhid": "KM1-000001", "bed_id": ward["g1"], "admitted_on": day(3), "admitted_time": "09:00",
        "move_bed": [ward["p1"], ""], "move_on": [day(2), ""], "move_at": ["18:00", ""],
        "discharged_on": day(1), "discharged_time": "11:00", "kind": "normal",
        "late_reason": "From the ward register", **change,
    }  # fmt: skip


def test_the_form_offers_every_bed_and_a_patient_search(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.enter_late") as client:
        page = client.get("/ipd/stay").text
        found = client.get("/ipd/stay/patients", params={"q": "Test Patient"}).text

    assert "Enter a past stay" in page and "P-1 · Female ward · Private" in page
    assert 'value="KM1-000001"' in found


def test_a_whole_stay_is_entered_and_shown_for_checking(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.enter_late", "ipd.bill") as client:
        response = client.post("/ipd/stay", data=stay_form(ward))
        page = client.get(response.headers["location"]).text

    assert response.status_code == 303
    assert "Test Patient" not in response.headers["location"]  # no name in a logged URL
    with app.state.session_factory() as session:
        (admission,) = session.scalars(select(Admission))
        state = adm.get(session, admission.id)
    assert [s.bed_id for s in state.stays] == [ward["g1"], ward["p1"]]
    assert state.discharge is not None and state.admission.late_reason == "From the ward register"
    # two days: the discharge day is before the noon cut-off; the move day is charged Private
    assert "Check the bed days to be added (2)" in page and "₹3,300.00" in page
    assert page.count("· General</span>") == 1 and page.count("· Private</span>") == 1
    assert "Make the final bill" in page


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"uhid": ""}, "Choose the patient"),
        ({"bed_id": ""}, "Choose the bed"),
        ({"kind": "flew"}, "Choose how the patient left"),
        ({"admitted_time": ""}, "Enter the date and time"),
        ({"late_reason": ""}, "Say why the admission is being entered late"),
        ({"discharged_on": day(4)}, "after the one before"),
    ],
)
def test_problems_keep_what_was_typed(
    app: FastAPI, ward: dict[str, str], change: dict[str, str], message: str
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.enter_late") as client:
        response = client.post("/ipd/stay", data=stay_form(ward, **change))

    assert response.status_code == 422 and message in response.text
    assert f'value="{ward["p1"]}" selected' in response.text  # the move is kept
    with app.state.session_factory() as session:
        assert session.scalars(select(Admission)).all() == []


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/ipd/stay"), ("get", "/ipd/stay/patients?q=Test"), ("post", "/ipd/stay")],
)
def test_the_screen_needs_enter_late(
    app: FastAPI, ward: dict[str, str], method: str, path: str
) -> None:
    def call(client):  # type: ignore[no-untyped-def]
        return client.get(path) if method == "get" else client.post(path, data=stay_form(ward))

    with signed_in_client(app, "ipd.view", "ipd.admit", "ipd.discharge") as client:
        refused = call(client)
        restrict(app, "ipd.view", "ipd.enter_late")
        allowed = call(client)

    assert refused.status_code == 403
    assert allowed.status_code in (200, 303)
