"""The vitals chart screen and the nursing settings (synthetic data only)."""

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
from vshms.ipd.models import BillingMode
from vshms.nursing.models import Spo2Scale, VitalSigns

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=INDIA)


@pytest.fixture
def page(app: FastAPI) -> str:
    """IPD on; a patient admitted yesterday."""
    Base.metadata.create_all(app.state.engine)
    now = datetime.now(INDIA)
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        category = beds.add_category(session, name="General", icu=False,
                                     rates=beds.Rates(80_000), actor_id="a", now=NOW)  # fmt: skip
        w = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
        (bed,) = beds.add_beds(session, ward_id=w.id, first_label="G-01", count=1, room="",
                               category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
        admission = adm.admit(session, patient_id=make_patient(session, 1).id, bed_id=bed.id,
                              admitted_at=now - timedelta(days=1),
                              billing_mode=BillingMode.RUNNING,
                              entry=adm.Entry("a", now, True, "Register"), device_code="1",
                              today=now.date())  # fmt: skip
        session.commit()
        return f"/ipd/admissions/{admission.id}/vitals"


def full_set(minutes_ago: int = 0, **change: str) -> dict[str, str]:
    moment = datetime.now(INDIA) - timedelta(minutes=minutes_ago)
    return {"temp": "98.6", "pulse": "72", "resp_rate": "16", "systolic": "120",
            "diastolic": "80", "spo2": "97", "on_oxygen": "air", "consciousness": "alert",
            "pain": "2", "sugar_mgdl": "", "on": moment.date().isoformat(),
            "at": moment.strftime("%H:%M"), **change}  # fmt: skip


def stored(app: FastAPI) -> list[VitalSigns]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(VitalSigns).order_by(VitalSigns.taken_at)))


def test_a_nurse_charts_vitals_and_sees_the_score_and_trends(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        client.post(page, data=full_set(minutes_ago=120))
        shown = client.post(page, data=full_set(pulse="135", resp_rate="26"),
                            follow_redirects=True).text  # fmt: skip

    assert "Vitals charted" in shown
    assert "NEWS2 6" in shown and "Medium" in shown  # pulse 3 + respiration 3
    assert "NEWS2 0" in shown and shown.count('class="trend"') == 6  # five signs and NEWS2
    assert [r.temp_c10 for r in stored(app)] == [370, 370]


def test_a_partial_set_shows_no_total(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        shown = client.post(page, data={"sugar_mgdl": "240", **{k: v for k, v in full_set().items()
                                                              if k in ("on", "at")}},
                            follow_redirects=True).text  # fmt: skip

    assert "NEWS2 —" in shown and "240" in shown


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"temp": "hot"}, "temperature as a number"),
        ({"pulse": "seventy"}, "pulse as a whole number"),
        ({"pulse": "720"}, "Check the pulse"),
        ({"at": ""}, "Enter the date and time"),
    ],
)
def test_problems_keep_what_was_typed(
    app: FastAPI, page: str, change: dict[str, str], message: str
) -> None:
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        response = client.post(page, data=full_set(**change))

    assert response.status_code == 422 and message in response.text
    assert 'value="16"' in response.text  # the respiration rate is still there
    assert stored(app) == []


def test_striking_out_a_set(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        client.post(page, data=full_set())
        (row,) = stored(app)
        shown = client.post(f"{page}/{row.id}/strike", data={"reason": "Wrong patient"},
                            follow_redirects=True).text  # fmt: skip
        again = client.post(f"{page}/{row.id}/strike", data={"reason": "x"},
                            follow_redirects=True).text  # fmt: skip

    assert "Struck out: Wrong patient" in shown and 'class="trend"' not in shown
    assert "No such set" in again


def test_switching_to_scale_2_needs_a_reason(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        refused = client.post(page + "/scale", data={"scale": "2", "reason": ""},
                              follow_redirects=True).text  # fmt: skip
        shown = client.post(page + "/scale", data={"scale": "2", "reason": "Dr Test, COPD"},
                            follow_redirects=True).text  # fmt: skip

    assert "whose decision" in refused
    assert "SpO2 scale 2 from now" in shown and "Switch to scale 1" in shown
    with app.state.session_factory() as session:
        assert [c.scale for c in session.scalars(select(Spo2Scale))] == [2]


def test_viewers_see_the_chart_but_cannot_chart(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view") as client:
        shown = client.get(page).text
        refused = [client.post(page, data=full_set()).status_code,
                   client.post(page + "/x/strike", data={}).status_code,
                   client.post(page + "/scale", data={}).status_code]  # fmt: skip
        restrict(app, "patient.view")
        no_view = client.get(page).status_code

    assert "Vitals" in shown and "Chart a set of vitals" not in shown
    assert refused == [403, 403, 403] and no_view == 403


def test_an_unknown_admission_is_not_found(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view") as client:
        assert client.get("/ipd/admissions/nobody/vitals").status_code == 404


def test_the_temperature_unit_setting(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "admin.masters", "ipd.view", "nursing.chart") as client:
        client.post("/settings/nursing", data={"temp_unit": "C"})
        settings_page = client.get("/settings/nursing").text
        client.post(page, data=full_set(temp="38.5"))
        restrict(app, "ipd.view")
        refused = client.get("/settings/nursing").status_code

    assert 'value="C" checked' in settings_page
    assert [r.temp_c10 for r in stored(app)] == [385]
    assert refused == 403


def test_times_are_shown_in_indian_time(app: FastAPI, page: str) -> None:
    moment = datetime.now(INDIA) - timedelta(hours=3)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        shown = client.post(page, data=full_set(on=moment.date().isoformat(),
                                                at=moment.strftime("%H:%M")),
                            follow_redirects=True).text  # fmt: skip

    assert moment.strftime("%d-%m-%Y") in shown
    assert moment.strftime("%I:%M").lstrip("0") in shown


def test_the_stays_pages_are_tabs_with_the_open_one_marked(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view") as client:
        shown = client.get(page).text

    account = page.removesuffix("/vitals")
    assert f'href="{page}" aria-current="page"' in shown
    assert f'href="{account}">Account</a>' in shown  # back to the stay's account
    assert f'href="{account}/drugs">Drug chart</a>' in shown
