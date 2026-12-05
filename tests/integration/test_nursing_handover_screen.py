"""Nursing notes, shift handover, the ward sheet and the shift settings (synthetic data only)."""

from datetime import datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.integration.test_nursing_vitals_screen import page as page
from vshms.core.clock import INDIA
from vshms.ipd.models import Ward
from vshms.nursing import handover
from vshms.nursing.models import Handover, NursingNote, NursingShift

SBAR = {"situation": "Post-op day 1", "background": "Appendicectomy",
        "assessment": "Comfortable, NEWS2 0", "recommendation": "Walk twice"}  # fmt: skip


def notes_url(page: str) -> str:
    return page.replace("/vitals", "/notes")


def add_shifts(app: FastAPI) -> None:
    """Two shifts covering the whole day, so every test runs inside one."""
    with app.state.session_factory() as session:
        for name, start, end in (("Day", 8 * 60, 20 * 60), ("Night", 20 * 60, 8 * 60)):
            handover.add_shift(session, name=name, start=start, end=end, actor_id="a",
                               now=datetime.now(INDIA))  # fmt: skip
        session.commit()


def shift_choice(shown: str) -> str:
    return shown.split('name="shift"><option value="')[1].split('"')[0]


def note(minutes_ago: int = 5, **change: str) -> dict[str, str]:
    moment = datetime.now(INDIA) - timedelta(minutes=minutes_ago)
    return {"text": "Slept well.\nNo complaints.", "on": moment.date().isoformat(),
            "at": moment.strftime("%H:%M"), **change}  # fmt: skip


def test_a_nurse_writes_and_strikes_out_notes(app: FastAPI, page: str) -> None:
    url = notes_url(page)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        written = client.post(url, data=note(), follow_redirects=True).text
        with app.state.session_factory() as session:
            (row,) = session.scalars(select(NursingNote))
        struck = client.post(f"{url}/{row.id}/strike", data={"reason": "Wrong bed"},
                             follow_redirects=True).text  # fmt: skip
        refused = client.post(url, data=note(text="  "), follow_redirects=True).text

    assert "Note written" in written and "Slept well." in written
    assert "Struck out: Wrong bed" in struck
    assert "Write the note" in refused


def test_handover_waits_for_the_shifts(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        shown = client.get(notes_url(page)).text

    assert "Settings → Nursing" in shown and 'name="situation"' not in shown


def test_a_nurse_gives_a_handover_once_per_shift(app: FastAPI, page: str) -> None:
    add_shifts(app)
    url = notes_url(page)
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        choice = shift_choice(client.get(url).text)
        given = client.post(url.replace("/notes", "/handover"), data={"shift": choice, **SBAR},
                            follow_redirects=True).text  # fmt: skip
        again = client.post(url.replace("/notes", "/handover"), data={"shift": choice, **SBAR},
                            follow_redirects=True).text  # fmt: skip

    assert "Handover given" in given and "Walk twice" in given
    assert "already given" in again
    with app.state.session_factory() as session:
        assert len(session.scalars(select(Handover)).all()) == 1


def test_the_ward_sheet_shows_each_patient(app: FastAPI, page: str) -> None:
    add_shifts(app)
    with app.state.session_factory() as session:
        ward_id = session.scalars(select(Ward.id)).one()
    with signed_in_client(app, "ipd.view", "nursing.chart") as client:
        choice = shift_choice(client.get(notes_url(page)).text)
        client.post(page.replace("/vitals", "/handover"), data={"shift": choice, **SBAR})
        board = client.get("/ipd").text
        sheet = client.get(f"/ipd/wards/{ward_id}/handover?shift={choice}").text
        missing = client.get("/ipd/wards/nowhere/handover").status_code

    assert f"/ipd/wards/{ward_id}/handover" in board
    assert "Test Patient 1" in sheet and "Walk twice" in sheet and "G-01" in sheet
    assert missing == 404


def test_the_ward_sheet_needs_shifts(app: FastAPI, page: str) -> None:
    with app.state.session_factory() as session:
        ward_id = session.scalars(select(Ward.id)).one()
    with signed_in_client(app, "ipd.view") as client:
        shown = client.get(f"/ipd/wards/{ward_id}/handover", follow_redirects=True).text

    assert "Set the shifts" in shown


def test_viewers_read_but_cannot_write(app: FastAPI, page: str) -> None:
    add_shifts(app)
    url = notes_url(page)
    with signed_in_client(app, "ipd.view") as client:
        shown = client.get(url).text
        refused = [client.post(url, data=note()).status_code,
                   client.post(url + "/x/strike", data={}).status_code,
                   client.post(url.replace("/notes", "/handover"), data={}).status_code,
                   client.post(url.replace("/notes", "/handover/x/strike"), data={}).status_code,
                   client.post("/settings/nursing/shifts", data={}).status_code]  # fmt: skip
        restrict(app, "patient.view")
        no_view = client.get(url).status_code

    assert "Notes and handover" in shown and 'name="text"' not in shown
    assert refused == [403] * 5 and no_view == 403


def test_an_unknown_admission_is_not_found(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view") as client:
        assert client.get("/ipd/admissions/nobody/notes").status_code == 404


def test_shift_settings(app: FastAPI, page: str) -> None:
    add_shifts(app)
    with signed_in_client(app, "admin.masters") as client:
        overlap = client.post("/settings/nursing/shifts", data={"name": "Extra", "start": "10:00",
                              "end": "11:00"}, follow_redirects=True).text  # fmt: skip
        with app.state.session_factory() as session:
            day = session.scalars(select(NursingShift).where(NursingShift.name == "Day")).one()
        client.post(f"/settings/nursing/shifts/{day.id}", data={"name": "Morning",
                    "start": "08:00", "end": "14:00"})  # fmt: skip
        shown = client.get("/settings/nursing").text
        removed = client.post(f"/settings/nursing/shifts/{day.id}", data={"remove": "1"},
                              follow_redirects=True).text  # fmt: skip

    assert "overlaps the Day shift" in overlap
    assert 'value="Morning"' in shown and 'value="14:00"' in shown
    assert "Shift removed" in removed and 'value="Morning"' not in removed


def test_the_settings_page_shows_the_shifts_once(app: FastAPI, page: str) -> None:
    add_shifts(app)
    with signed_in_client(app, "admin.masters") as client:
        shown = client.get("/settings/nursing").text

    assert shown.count('id="shifts"') == 1
    assert "<title>Nursing settings" in shown and "<title>Nursing settings\n<section" not in shown
