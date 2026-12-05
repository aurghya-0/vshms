"""The intake and output screen and the chart-day setting (synthetic data only)."""

from datetime import datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.integration.test_nursing_vitals_screen import page as page
from vshms.core.clock import INDIA
from vshms.nursing import fluids
from vshms.nursing.models import FluidEntry


def entry(kind: str, ml: str, minutes_ago: int = 5, **change: str) -> dict[str, str]:
    moment = datetime.now(INDIA) - timedelta(minutes=minutes_ago)
    return {"kind": kind, "ml": ml, "note": "", "on": moment.date().isoformat(),
            "at": moment.strftime("%H:%M"), **change}  # fmt: skip


def fluids_url(page: str) -> str:
    return page.replace("/vitals", "/fluids")


def stored(app: FastAPI) -> list[FluidEntry]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(FluidEntry).order_by(FluidEntry.at)))


def test_a_nurse_charts_intake_and_output_and_sees_the_balance(app: FastAPI, page: str) -> None:
    url = fluids_url(page)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        client.post(url, data=entry("iv", "500", note="NS"))
        client.post(url, data=entry("oral", "250"))
        client.post(url, data=entry("urine", "400"))
        shown = client.post(url, data=entry("stool", ""), follow_redirects=True).text

    assert "Charted" in shown
    assert "750 ml" in shown and "400 ml" in shown and "+350 ml" in shown
    assert "not measured" in shown and "NS" in shown
    assert [r.volume_ml for r in stored(app)] == [500, 250, 400, None]


def test_problems_keep_what_was_typed(app: FastAPI, page: str) -> None:
    url = fluids_url(page)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        no_kind = client.post(url, data=entry("", "300"))
        no_amount = client.post(url, data=entry("urine", "", note="catheter bag"))
        words = client.post(url, data=entry("iv", "half"))

    assert no_kind.status_code == 422 and "Choose what it was" in no_kind.text
    assert "amount in ml" in no_amount.text and 'value="catheter bag"' in no_amount.text
    assert "whole number" in words.text
    assert stored(app) == []


def test_striking_out_an_entry(app: FastAPI, page: str) -> None:
    url = fluids_url(page)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        client.post(url, data=entry("iv", "1000"))
        (row,) = stored(app)
        # The form sends the entry's own chart day; near the day's start hour "today" differs.
        day = fluids.chart_day(row.at, fluids.DEFAULT_DAY_START).isoformat()
        shown = client.post(f"{url}/{row.id}/strike", data={"reason": "Wrong bag", "day": day},
                            follow_redirects=True).text  # fmt: skip
        again = client.post(f"{url}/{row.id}/strike", data={"reason": "x"},
                            follow_redirects=True).text  # fmt: skip

    assert "Struck out: Wrong bag" in shown and "+0 ml" not in shown and ">0 ml<" in shown
    assert "No such entry" in again


def test_moving_between_chart_days(app: FastAPI, page: str) -> None:
    url = fluids_url(page)
    earlier = datetime.now(INDIA) - timedelta(hours=23, minutes=58)  # just after the admission
    day = fluids.chart_day(earlier, fluids.DEFAULT_DAY_START)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        client.post(url, data=entry("oral", "273", minutes_ago=23 * 60 + 58))
        today = client.get(url).text
        that_day = client.get(f"{url}?day={day.isoformat()}").text
        bad_day = client.get(url + "?day=someday").status_code

    assert "Day after" not in today and "Day before" in today
    assert ">273<" in that_day
    assert bad_day == 200


def test_viewers_see_the_chart_but_cannot_chart(app: FastAPI, page: str) -> None:
    url = fluids_url(page)
    with signed_in_client(app, "ipd.view") as client:
        shown = client.get(url).text
        refused = [client.post(url, data=entry("iv", "100")).status_code,
                   client.post(url + "/x/strike", data={}).status_code]  # fmt: skip
        restrict(app, "patient.view")
        no_view = client.get(url).status_code

    assert "Intake and output" in shown and "Chart intake or output" not in shown
    assert refused == [403, 403] and no_view == 403


def test_an_unknown_admission_is_not_found(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view") as client:
        assert client.get("/ipd/admissions/nobody/fluids").status_code == 404


def test_the_chart_day_start_setting(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "admin.masters") as client:
        client.post("/settings/nursing", data={"temp_unit": "F", "day_start_hour": "6"})
        saved = client.get("/settings/nursing").text
        refused = client.post("/settings/nursing", data={"temp_unit": "F", "day_start_hour": "25"},
                              follow_redirects=True).text  # fmt: skip

    assert '<option value="6" selected>06:00</option>' in saved
    assert "0 to 23" in refused


def test_the_summary_names_each_kind_once(app: FastAPI, page: str) -> None:
    url = fluids_url(page)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        client.post(url, data=entry("oral", "200"))
        shown = client.post(url, data=entry("vomit", ""), follow_redirects=True).text

    summary = shown.split('<p class="hint">Oral')[1].split("</p>")[0]
    assert summary.strip().endswith("not measured") and summary.count(" · ") == 1
