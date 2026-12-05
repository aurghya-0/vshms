"""Discharge clearance on the admission page, and the printed discharge slip (synthetic data)."""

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
from vshms.ipd.models import DischargeKind, IpdClearance

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=INDIA)
WARD_ITEMS = ("medicines", "nursing", "belongings")


@pytest.fixture
def page(app: FastAPI) -> str:
    """IPD on; a two-day stay already ended (₹1,600.00 of bed charges), not yet billed."""
    Base.metadata.create_all(app.state.engine)
    now = datetime.now(INDIA)
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        category = beds.add_category(session, name="General", icu=False,
                                     rates=beds.Rates(80_000), actor_id="a", now=NOW)  # fmt: skip
        w = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
        (bed,) = beds.add_beds(session, ward_id=w.id, first_label="G-01", count=1, room="",
                               category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
        admission = adm.enter_stay(
            session, patient_id=make_patient(session, 1).id,
            moves=[adm.Move(bed.id, (now - timedelta(days=3)).replace(hour=9, minute=0))],
            discharged_at=(now - timedelta(days=1)).replace(hour=10, minute=0),
            kind=DischargeKind.DEATH, entry=adm.Entry("a", now, True, "Register"),
            device_code="1", today=now.date(),
        )  # fmt: skip
        session.commit()
        return f"/ipd/admissions/{admission.id}"


def settle(client, page: str) -> None:  # type: ignore[no-untyped-def]
    client.post(page + "/bills", data={"kind": "final"})
    client.post(page + "/deposits", data={"amount": "1600", "mode": "Cash"})


def test_clearance_appears_after_discharge_with_nothing_done(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "ipd.clear") as client:
        shown = client.get(page).text
        slip = client.get(page + "/slip")

    assert "Discharge clearance" in shown and "₹1,600.00 still to pay" in shown
    assert shown.count("/tick") == 3  # only the ward and desk items can be ticked
    assert "Let go anyway" not in shown  # a manager's button
    assert slip.status_code == 303 and "problem=" in slip.headers["location"]


def test_ticks_and_a_settled_bill_let_the_slip_print(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "ipd.clear", "ipd.bill", "ipd.deposit") as client:
        settle(client, page)
        for item in WARD_ITEMS:
            client.post(f"{page}/clearance/{item}/tick")
        shown = client.get(page).text
        slip = client.get(page + "/slip").text

    assert "Print the discharge slip" in shown and "Ticked by" in shown
    assert "DISCHARGE SLIP" in slip and "Test Patient 1" in slip
    assert "Death" in slip and "B1/26-27/00001" in slip
    assert "Unused medicines returned to the pharmacy" in slip and "Nurse in charge" in slip


def test_a_manager_lets_an_unpaid_balance_go_and_it_is_printed(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "ipd.clear", "ipd.bill", "ipd.enter_late") as client:
        client.post(page + "/bills", data={"kind": "final"})
        unpaid = client.get(page).text
        client.post(f"{page}/clearance/balance/override", data={"reason": "Will pay Monday"})
        for item in WARD_ITEMS:
            client.post(f"{page}/clearance/{item}/tick")
        slip = client.get(page + "/slip").text

    assert "₹1,600.00 still to pay" in unpaid
    assert "Let go: Will pay Monday" in slip


def test_problems_come_back_as_a_message(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "ipd.clear", "ipd.enter_late") as client:
        no_reason = client.post(f"{page}/clearance/balance/override", data={"reason": ""},
                                follow_redirects=True).text  # fmt: skip
        auto = client.post(f"{page}/clearance/bill/tick", follow_redirects=True).text

    assert "Say why the patient may leave without this" in no_reason
    assert "worked out from the account" in auto


def test_undo_a_tick_but_only_a_manager_undoes_an_override(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "ipd.view", "ipd.clear", "ipd.enter_late") as client:
        client.post(f"{page}/clearance/nursing/tick")
        client.post(f"{page}/clearance/bill/override", data={"reason": "Bill posted to them"})
        with app.state.session_factory() as session:
            rows = {r.item: r.id for r in session.scalars(select(IpdClearance))}
        restrict(app, "ipd.view", "ipd.clear")
        refused = client.post(f"{page}/clearance/{rows['bill']}/undo",
                              data={"reason": "Wrong"}, follow_redirects=True).text  # fmt: skip
        undone = client.post(f"{page}/clearance/{rows['nursing']}/undo",
                             data={"reason": "Wrong patient"},
                             follow_redirects=True).text  # fmt: skip

    assert "Only a manager" in refused
    assert "Undone" in undone and undone.count("/tick") == 3


@pytest.mark.parametrize(
    ("path", "needs"),
    [
        ("/clearance/nursing/tick", "ipd.clear"),
        ("/clearance/balance/override", "ipd.enter_late"),
        ("/clearance/x/undo", "ipd.clear"),
    ],
)
def test_clearance_actions_need_their_permission(
    app: FastAPI, page: str, path: str, needs: str
) -> None:
    with signed_in_client(app, "ipd.view") as client:
        refused = client.post(page + path, data={})
        restrict(app, "ipd.view", needs)
        allowed = client.post(page + path, data={})

    assert refused.status_code == 403 and allowed.status_code == 303


def test_the_slip_needs_ipd_view_and_a_discharge(app: FastAPI, page: str) -> None:
    with signed_in_client(app, "patient.view") as client:
        refused = client.get(page + "/slip")
        restrict(app, "ipd.view")
        missing = client.get("/ipd/admissions/nobody/slip")

    assert refused.status_code == 403 and missing.status_code == 404
