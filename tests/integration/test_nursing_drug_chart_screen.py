"""The drug chart and MAR screen and the dose-time settings (synthetic data only)."""

from datetime import datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.integration.test_nursing_vitals_screen import page as page
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.nursing import drugs
from vshms.nursing.models import DoseRecord, DrugOrder, DrugOrderStop

TIMES = {
    "times_OD": "08:00", "times_BD": "08:00, 20:00", "times_TDS": "08:00, 14:00, 20:00",
    "times_QID": "06:00, 12:00, 18:00, 00:00", "times_HS": "22:00", "window": "60",
}  # fmt: skip
CHART = ("ipd.view", "nursing.chart", "nursing.transcribe")


def drugs_url(page: str) -> str:
    return page.replace("/vitals", "/drugs")


def set_times(app: FastAPI) -> None:
    minutes = {f: [h * 60 for h in hours] for f, hours in (
        (drugs.Frequency.OD, (8,)), (drugs.Frequency.BD, (8, 20)),
        (drugs.Frequency.TDS, (8, 14, 20)), (drugs.Frequency.QID, (0, 6, 12, 18)),
        (drugs.Frequency.HS, (22,)))}  # fmt: skip
    with app.state.session_factory() as session:
        drugs.set_dose_times(session, times=minutes, window_min=60, actor_id="a",
                             now=datetime.now(INDIA))  # fmt: skip
        session.commit()


def an_order(minutes_ago: int = 30, **change: str) -> dict[str, str]:
    moment = datetime.now(INDIA) - timedelta(minutes=minutes_ago)
    return {"drug": "Ondansetron 4 mg injection", "dose": "4 mg", "route": "iv",
            "frequency": "STAT", "every": "", "on": moment.date().isoformat(),
            "at": moment.strftime("%H:%M"), "end_on": "", "prescriber": "Dr Test",
            "instructions": "slow IV", **change}  # fmt: skip


def now_fields() -> dict[str, str]:
    moment = datetime.now(INDIA) - timedelta(minutes=1)
    return {"on": moment.date().isoformat(), "at": moment.strftime("%H:%M")}


def test_the_drug_chart_waits_for_dose_times(app: FastAPI, page: str) -> None:
    with signed_in_client(app, *CHART) as client:
        shown = client.get(drugs_url(page)).text

    assert "Settings → Nursing" in shown and 'name="drug"' not in shown


def test_an_administrator_sets_the_dose_times(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "admin.masters") as client:
        wrong = client.post("/settings/nursing/doses", data={**TIMES, "times_BD": "08:00"},
                            follow_redirects=True).text  # fmt: skip
        saved = client.post("/settings/nursing/doses", data=TIMES, follow_redirects=True).text

    assert "BD needs 2 different times" in wrong
    assert "Dose times saved" in saved and 'value="06:00, 12:00, 18:00, 00:00"' not in saved
    assert 'value="00:00, 06:00, 12:00, 18:00"' in saved


def test_a_nurse_transcribes_an_order_and_charts_the_dose(app: FastAPI, page: str) -> None:
    set_times(app)
    url = drugs_url(page)
    with signed_in_client(app, *CHART) as client:
        added = client.post(url, data=an_order(), follow_redirects=True).text
        due = added.split('name="due" value="')[1].split('"')[0]
        with app.state.session_factory() as session:
            order = session.scalars(select(DrugOrder)).one()
        charted = client.post(f"{url}/{order.id}/doses", data={
            "due": due, "outcome": "given", "reason": "", **now_fields()},
            follow_redirects=True).text  # fmt: skip

    assert "Order added to the drug chart" in added and "Ondansetron 4 mg injection" in added
    assert "Due" in added and "Dr Test" in added
    assert "Dose charted" in charted and "Given" in charted
    with app.state.session_factory() as session:
        assert session.scalars(select(DoseRecord)).one().outcome == "given"


def test_an_order_from_the_medicine_list_is_linked_to_it(app: FastAPI, page: str) -> None:
    set_times(app)
    from vshms.stock import services
    from vshms.stock.models import StoreKind

    with app.state.session_factory() as session:
        item = services.create_item(
            session,
            code="ODN4",
            name="Ondansetron 4 mg injection",
            generic_name="Ondansetron",
            store_kind=StoreKind.PHARMACY,
        )
        session.commit()
    with signed_in_client(app, *CHART) as client:
        names = client.get("/ipd/drug-names?drug=ondan").text
        client.post(drugs_url(page), data=an_order())

    assert '<option value="Ondansetron 4 mg injection">' in names
    with app.state.session_factory() as session:
        assert session.scalars(select(DrugOrder)).one().item_id == item.id


def test_a_dose_not_given_needs_a_reason_and_can_be_struck(app: FastAPI, page: str) -> None:
    set_times(app)
    url = drugs_url(page)
    with signed_in_client(app, *CHART) as client:
        added = client.post(url, data=an_order(), follow_redirects=True).text
        due = added.split('name="due" value="')[1].split('"')[0]
        with app.state.session_factory() as session:
            order = session.scalars(select(DrugOrder)).one()
        refused = client.post(f"{url}/{order.id}/doses", data={
            "due": due, "outcome": "held", "reason": "", **now_fields()},
            follow_redirects=True).text  # fmt: skip
        client.post(
            f"{url}/{order.id}/doses",
            data={"due": due, "outcome": "refused", "reason": "Patient declined", **now_fields()},
        )
        with app.state.session_factory() as session:
            dose = session.scalars(select(DoseRecord)).one()
        struck = client.post(
            url.replace("/drugs", f"/doses/{dose.id}/strike"),
            data={"reason": "Wrong drug"},
            follow_redirects=True,
        ).text

    assert "Say why the dose was not given" in refused
    assert "Struck out" in struck and "Doses struck out (1)" in struck


def test_an_order_is_stopped_with_a_reason(app: FastAPI, page: str) -> None:
    set_times(app)
    url = drugs_url(page)
    with signed_in_client(app, *CHART) as client:
        client.post(url, data=an_order(frequency="BD"))
        with app.state.session_factory() as session:
            order = session.scalars(select(DrugOrder)).one()
        stopped = client.post(f"{url}/{order.id}/stop",
                              data={"reason": "Dr Test: vomiting stopped"},
                              follow_redirects=True).text  # fmt: skip

    assert "Order stopped" in stopped and "vomiting stopped" in stopped
    with app.state.session_factory() as session:
        assert session.scalars(select(DrugOrderStop)).one().order_id == order.id


def test_a_refused_order_says_why(app: FastAPI, page: str) -> None:
    set_times(app)
    with signed_in_client(app, *CHART) as client:
        shown = client.post(drugs_url(page), data=an_order(prescriber=""),
                            follow_redirects=True).text  # fmt: skip

    assert "Enter the doctor who wrote the order" in shown


def test_charting_and_transcribing_need_their_permissions(app: FastAPI, page: str) -> None:
    set_times(app)
    url = drugs_url(page)
    with app.state.session_factory() as session:
        order = drugs.transcribe(
            session, admission_id=url.split("/")[3], drug="Paracetamol 500 mg tablet", dose="1",
            route="oral", frequency="SOS", every_hours=None,
            start_at=datetime.now(INDIA) - timedelta(hours=1), end_at=None, prescriber="Dr Test",
            instructions="", entry=adm.Entry("a", datetime.now(INDIA)),
        )  # fmt: skip
        session.commit()
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        shown = client.get(url).text
        may_chart = client.post(f"{url}/{order.id}/doses", data={
            "due": "", "outcome": "given", "reason": "", **now_fields()},
            follow_redirects=True).text  # fmt: skip
        no_transcribe = [client.post(url, data=an_order()).status_code,
                         client.post(f"{url}/{order.id}/stop", data={}).status_code,
                         client.post(f"{url}/{order.id}/strike", data={}).status_code,
                         client.get("/ipd/drug-names?drug=para").status_code]  # fmt: skip
        restrict(app, "ipd.view")
        viewer = client.get(url).text
        no_chart = client.post(f"{url}/{order.id}/doses", data={}).status_code
        no_settings = client.post("/settings/nursing/doses", data=TIMES).status_code
        restrict(app, "patient.view")
        no_view = client.get(url).status_code

    assert 'name="drug"' not in shown and "Chart an SOS dose" in shown
    assert "Dose charted" in may_chart
    assert no_transcribe == [403] * 4
    assert "Paracetamol 500 mg tablet" in viewer and "Chart an SOS dose" not in viewer
    assert (no_chart, no_settings, no_view) == (403, 403, 403)


def test_the_drug_chart_is_linked_from_the_admission(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view") as client:
        shown = client.get(page.replace("/vitals", "")).text
        missing = client.get("/ipd/admissions/nobody/drugs").status_code

    assert drugs_url(page) in shown and missing == 404
