"""The bed board and admitting a patient (synthetic data only)."""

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
from vshms.ipd import beds, deposits
from vshms.ipd.models import Admission, BillingMode, IpdCharge

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=INDIA)  # early: the test clock is later


@pytest.fixture
def ward(app: FastAPI) -> dict[str, str]:
    """IPD switched on, one ward with three general beds, and two patients."""
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        category = beds.add_category(session, name="General", icu=False,
                                     rates=beds.Rates(80_000), actor_id="a", now=NOW)  # fmt: skip
        w = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
        made = beds.add_beds(session, ward_id=w.id, first_label="G-01", count=3, room="",
                             category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
        beds.set_bed_in_service(session, bed_id=made[2].id, in_service=False, actor_id="a",
                                now=NOW)  # fmt: skip
        first, second = make_patient(session, 1), make_patient(session, 2)
        session.commit()
        return {"bed1": made[0].id, "bed2": made[1].id, "p1": first.uhid, "p2": second.uhid}


def now_fields(minutes_ago: int = 0) -> dict[str, str]:
    moment = datetime.now(INDIA) - timedelta(minutes=minutes_ago)
    return {"admitted_on": moment.date().isoformat(), "admitted_time": moment.strftime("%H:%M")}


def admit_form(ward: dict[str, str], **extra: str) -> dict[str, str]:
    return {"uhid": ward["p1"], "bed_id": ward["bed1"], "billing_mode": "at_discharge",
            **now_fields(), **extra}  # fmt: skip


def admissions(app: FastAPI) -> list[Admission]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(Admission)))


# ---- the module switch ------------------------------------------------------------------------


def test_ipd_pages_are_closed_until_the_module_is_switched_on(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)

    with signed_in_client(app) as client:
        response = client.get("/ipd")
        home = client.get("/").text

    assert response.status_code != 200
    assert 'href="/ipd"' not in home


def test_the_menu_shows_the_bed_board_once_ipd_is_on(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app) as client:
        page = client.get("/ipd").text

    assert 'href="/ipd"' in page and "Bed board" in page


# ---- the bed board ----------------------------------------------------------------------------


def test_the_board_shows_free_occupied_and_out_of_service_beds(
    app: FastAPI, ward: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        client.post("/ipd/admit", data=admit_form(ward))
        page = client.get("/ipd").text

    assert "Free: <b>1</b>" in page and "Occupied: <b>1</b>" in page
    assert "Test Patient 1" in page and "A1/" in page and "Day 1" in page
    assert "bed--free" in page and "bed--out" in page and "Out of service" in page
    assert f"/ipd/admit?bed_id={ward['bed2']}" in page


def test_opening_the_board_posts_the_days_for_running_bills(
    app: FastAPI, ward: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        client.post("/ipd/admit", data=admit_form(ward, billing_mode="running"))
        client.get("/ipd")
        client.get("/ipd")

    with app.state.session_factory() as session:
        lines = list(session.scalars(select(IpdCharge)))
    assert [(c.kind, c.amount_paise) for c in lines] == [("bed", 80_000)]


def test_a_bed_given_out_twice_offline_is_shown_as_a_conflict(
    app: FastAPI, ward: dict[str, str]
) -> None:
    with app.state.session_factory() as session:
        for number in (1, 2):
            patient = session.scalars(select(adm.Patient).where(
                adm.Patient.uhid == ward[f"p{number}"])).one()  # fmt: skip
            # What a second computer's sync would bring: two admissions to one bed.
            session.add(
                Admission(
                    number=f"A{number}/26-27/00001",
                    patient_id=patient.id,
                    admitted_at=NOW,
                    billing_mode="running",
                    entered_at=NOW,
                )
            )
            session.flush()
            admission = session.scalars(select(Admission).where(
                Admission.patient_id == patient.id)).one()  # fmt: skip
            session.add(adm.BedMove(admission_id=admission.id, bed_id=ward["bed1"],
                                    moved_at=NOW, entered_at=NOW))  # fmt: skip
        session.commit()

    with signed_in_client(app, "ipd.view") as client:
        page = client.get("/ipd").text

    assert "Two computers gave out the same bed" in page and "bed--conflict" in page


def test_the_bed_board_needs_ipd_view(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "patient.view") as client:
        assert client.get("/ipd").status_code == 403


# ---- admitting --------------------------------------------------------------------------------


def test_admitting_with_a_deposit(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit", "ipd.deposit") as client:
        response = client.post("/ipd/admit", data=admit_form(
            ward, deposit="5000", deposit_mode="UPI", deposit_reference="UPI 1"))  # fmt: skip

    assert response.status_code == 303 and "Admitted%3A%20A1" in response.headers["location"]
    assert "Test" not in response.headers["location"]  # no patient name in the URL
    (admission,) = admissions(app)
    with app.state.session_factory() as session:
        assert deposits.money_in_and_out(session, admission.id) == (500_000, 0)
        assert adm.get(session, admission.id).current_bed_id == ward["bed1"]


def test_a_deposit_needs_the_deposit_permission(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        form_page = client.get("/ipd/admit").text
        response = client.post("/ipd/admit", data=admit_form(ward, deposit="5000"))

    assert 'name="deposit"' not in form_page
    assert response.status_code == 422 and "may not take deposits" in response.text
    assert admissions(app) == []  # the admission was rolled back with it


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"uhid": ""}, "Choose the patient"),
        ({"bed_id": ""}, "Choose a bed"),
        ({"billing_mode": "weekly"}, "how this stay is billed"),
        ({"admitted_time": "late"}, "Enter the date and time"),
        ({"deposit": "abc"}, "deposit"),
    ],
)
def test_admission_problems_are_explained_and_the_form_kept(
    app: FastAPI, ward: dict[str, str], change: dict[str, str], message: str
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit", "ipd.deposit") as client:
        response = client.post("/ipd/admit", data=admit_form(ward, **change))

    assert response.status_code == 422 and message in response.text
    assert admissions(app) == []


def test_a_late_admission_needs_a_manager_and_a_reason(app: FastAPI, ward: dict[str, str]) -> None:
    late = admit_form(ward, **now_fields(minutes_ago=180))
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        refused = client.post("/ipd/admit", data=late)
        restrict(app, "ipd.view", "ipd.admit", "ipd.enter_late")  # now a manager
        no_reason = client.post("/ipd/admit", data=late)
        accepted = client.post("/ipd/admit", data={**late, "late_reason": "Ward register"})

    assert refused.status_code == 422 and no_reason.status_code == 422
    assert accepted.status_code == 303
    (admission,) = admissions(app)
    assert admission.late_reason == "Ward register"


def test_the_form_offers_only_free_beds_and_the_hospitals_usual_billing(
    app: FastAPI, ward: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        client.post("/ipd/admit", data=admit_form(ward))
        page = client.get("/ipd/admit").text

    assert f'value="{ward["bed2"]}"' in page and f'value="{ward["bed1"]}"' not in page
    assert 'value="at_discharge" checked' in page


def test_finding_a_patient_marks_those_already_admitted(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        client.post("/ipd/admit", data=admit_form(ward))
        found = client.get("/ipd/admit/patients", params={"q": "Test Patient"}).text
        nobody = client.get("/ipd/admit/patients", params={"q": "zzz"}).text

    assert "Already admitted" in found and f'value="{ward["p2"]}"' in found
    assert f'value="{ward["p1"]}"' not in found
    assert "Register the patient first" in nobody


def test_admitting_needs_ipd_admit(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view") as client:
        assert client.get("/ipd/admit").status_code == 403
        assert client.post("/ipd/admit", data=admit_form(ward)).status_code == 403
    assert admissions(app) == []


def test_a_chosen_bed_and_patient_are_filled_in(app: FastAPI, ward: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        page = client.get("/ipd/admit", params={"bed_id": ward["bed2"], "uhid": ward["p2"]}).text

    assert f'value="{ward["bed2"]}" selected' in page
    assert f'value="{ward["p2"]}" checked' in page
    assert f'value="{BillingMode.RUNNING.value}"' in page


def test_the_board_lists_each_bed_on_one_line_that_opens_its_patient(
    app: FastAPI, ward: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        client.post("/ipd/admit", data=admit_form(ward))
        page = client.get("/ipd").text
    (admission,) = admissions(app)

    assert 'class="table bedlist"' in page
    assert f'data-href="/ipd/admissions/{admission.id}"' in page  # Enter opens the patient
    assert f'data-href="/ipd/admit?bed_id={ward["bed2"]}"' in page  # Enter on a free bed admits


def test_admitting_from_the_board_is_alt_a_for_those_who_may_admit(
    app: FastAPI, ward: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        may = client.get("/ipd").text
        restrict(app, "ipd.view")
        may_not = client.get("/ipd").text

    assert 'href="/ipd/admit" data-key="Alt+A"' in may
    assert 'data-key="Alt+A"' not in may_not
