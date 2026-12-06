"""The admission page: the stay, charges, deposits, refunds and bills (synthetic data only)."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.unit.ipd.conftest import make_patient
from vshms.billing.models import ServiceRate
from vshms.core import modules
from vshms.core.clock import INDIA
from vshms.db import Base
from vshms.ipd import admissions as adm
from vshms.ipd import beds, deposits
from vshms.ipd.models import Admission, BillingMode, IpdBill, IpdCharge, IpdReceipt

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=INDIA)


@pytest.fixture
def stay(app: FastAPI) -> dict[str, str]:
    """IPD on; a patient admitted two days ago to G-01; G-02 free; a service on the rate list."""
    Base.metadata.create_all(app.state.engine)
    admitted = datetime.now(INDIA) - timedelta(days=2)
    entry = adm.Entry("a", datetime.now(INDIA), may_enter_late=True, late_reason="Register")
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        category = beds.add_category(session, name="General", icu=False,
                                     rates=beds.Rates(80_000), actor_id="a", now=NOW)  # fmt: skip
        w = beds.add_ward(session, name="Female ward", actor_id="a", now=NOW)
        made = beds.add_beds(session, ward_id=w.id, first_label="G-01", count=2, room="",
                             category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
        session.add(ServiceRate(code="ecg", name="ECG", department="Cardiology",
                                rate_paise=30_000))  # fmt: skip
        patient = make_patient(session, 1)
        admission = adm.admit(session, patient_id=patient.id, bed_id=made[0].id,
                              admitted_at=admitted, billing_mode=BillingMode.AT_DISCHARGE,
                              entry=entry, device_code="1", today=admitted.date())  # fmt: skip
        session.commit()
        return {"id": admission.id, "bed2": made[1].id, "page": f"/ipd/admissions/{admission.id}"}


def today() -> str:
    return datetime.now(INDIA).date().isoformat()


def now_at(minutes_ago: int = 0) -> dict[str, str]:
    moment = datetime.now(INDIA) - timedelta(minutes=minutes_ago)
    return {"on": moment.date().isoformat(), "at": moment.strftime("%H:%M")}


def rows(app: FastAPI, model: type) -> list:  # type: ignore[type-arg]
    with app.state.session_factory() as session:
        return list(session.scalars(select(model)))


def test_the_page_shows_the_stay_and_the_account(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view") as client:
        page = client.get(stay["page"]).text

    assert "Test Patient 1" in page and "A1/26-27/00001" in page
    assert "G-01 · Female ward · General" in page and "In bed" in page
    assert "Bed days not yet entered" in page and "To pay" in page
    assert "Add a charge" not in page and "Take a deposit" not in page  # only ipd.view


def test_an_unknown_admission_is_not_found(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view") as client:
        assert client.get("/ipd/admissions/missing").status_code == 404


def test_charges_are_added_from_the_rate_list_or_typed_and_reversed(
    app: FastAPI, stay: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.charge") as client:
        client.post(stay["page"] + "/charges",
                    data={"service_code": "ecg", "qty": "1", "charge_date": today()})  # fmt: skip
        typed = client.post(stay["page"] + "/charges", data={
            "description": "Dressing set", "rate": "250", "qty": "2", "charge_date": today()},
            follow_redirects=True)  # fmt: skip
        dressing = next(c for c in rows(app, IpdCharge) if c.description == "Dressing set")
        reversed_ = client.post(stay["page"] + f"/charges/{dressing.id}/reverse",
                                data={"reason": "Not used"}, follow_redirects=True)  # fmt: skip

    assert "Charge added" in typed.text
    assert sorted((c.description, c.amount_paise) for c in rows(app, IpdCharge)) == [
        ("Dressing set", -50_000), ("Dressing set", 50_000), ("ECG", 30_000),
    ]  # fmt: skip
    assert "Charge reversed" in reversed_.text and "Reversal" in reversed_.text


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"description": "", "rate": "100", "qty": "1"}, "what the charge is for"),
        ({"description": "X", "rate": "abc", "qty": "1"}, "rate"),
        ({"description": "X", "rate": "100", "qty": "two"}, "whole number"),
        ({"description": "X", "rate": "100", "qty": "1", "charge_date": ""}, "date of the charge"),
    ],
)
def test_charge_problems_come_back_as_a_message(
    app: FastAPI, stay: dict[str, str], data: dict[str, str], message: str
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.charge") as client:
        page = client.post(stay["page"] + "/charges", data={"charge_date": today(), **data},
                           follow_redirects=True).text  # fmt: skip

    assert message in page
    assert rows(app, IpdCharge) == []


def test_deposits_refunds_and_cancelling_a_receipt(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.deposit", "billing.refund") as client:
        client.post(stay["page"] + "/deposits", data={"amount": "5000", "mode": "Cash"})
        client.post(stay["page"] + "/deposits", data={"amount": "100", "mode": "UPI",
                                                      "reference": "X1"})  # fmt: skip
        wrong = next(r for r in rows(app, IpdReceipt) if r.amount_paise == 10_000)
        client.post(stay["page"] + f"/receipts/{wrong.id}/cancel", data={"reason": "Typo"})
        refund = {"mode": "Cash", "reason": "Excess"}
        too_much = client.post(stay["page"] + "/refunds", data={"amount": "5000", **refund},
                               follow_redirects=True)  # fmt: skip
        page = client.post(stay["page"] + "/refunds", data={"amount": "100", **refund},
                           follow_redirects=True).text  # fmt: skip

    assert "can be given back" in too_much.text
    assert "Refund paid" in page and "Cancelled" in page and "V1/26-27/00001" in page
    with app.state.session_factory() as session:
        assert deposits.money_in_and_out(session, stay["id"]) == (500_000, 10_000)


def test_moving_discharging_and_the_final_bill(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.transfer", "ipd.discharge", "ipd.bill") as client:
        client.post(stay["page"] + "/transfer", data={"bed_id": stay["bed2"], **now_at(2)})
        client.post(stay["page"] + "/discharge", data={"kind": "lama", **now_at()})
        page = client.post(stay["page"] + "/bills", data={"kind": "final"},
                           follow_redirects=True).text  # fmt: skip

    assert "G-02 · Female ward · General" in page and "LAMA" in page
    assert "Bill made" in page and "B1/26-27/00001" in page and "Final bill made" in page
    assert "Add a charge" not in page  # the stay is locked
    (bill,) = rows(app, IpdBill)
    assert f"/ipd/bills/{bill.id}/print" in page


def test_an_interim_bill_while_in_bed(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.bill", "billing.refund") as client:
        page = client.get(stay["page"]).text
        client.post(stay["page"] + "/bills", data={"kind": "interim"})
        (bill,) = rows(app, IpdBill)
        after = client.post(stay["page"] + f"/bills/{bill.id}/cancel", data={"reason": "Wrong"},
                            follow_redirects=True).text  # fmt: skip
        bad = client.post(stay["page"] + "/bills", data={"kind": "weekly"},
                          follow_redirects=True).text  # fmt: skip

    assert "Make an interim bill" in page and "Make the final bill" not in page
    assert "Bill cancelled" in after and "S1/26-27/00001" in after
    assert "Choose an interim or a final bill" in bad


def test_corrections_undo_a_move_and_a_discharge(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.transfer", "ipd.discharge") as client:
        client.post(stay["page"] + "/transfer", data={"bed_id": stay["bed2"], **now_at(2)})
        moved = client.post(stay["page"] + "/undo-transfer", data={"reason": "Wrong bed"},
                            follow_redirects=True).text  # fmt: skip
        client.post(stay["page"] + "/discharge", data={"kind": "normal", **now_at()})
        undone = client.post(stay["page"] + "/undo-discharge", data={"reason": "Still here"},
                             follow_redirects=True).text  # fmt: skip
        bad_kind = client.post(stay["page"] + "/discharge", data={"kind": "flew", **now_at()},
                               follow_redirects=True).text  # fmt: skip

    assert "Transfer undone" in moved and "Discharge undone" in undone
    assert "In bed" in undone and "Choose how the patient left" in bad_kind


def test_cancelling_an_admission_returns_to_the_board(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.enter_late", "ipd.deposit") as client:
        client.post(stay["page"] + "/deposits", data={"amount": "100", "mode": "Cash"})
        held = client.post(stay["page"] + "/cancel", data={"reason": "Wrong patient"},
                           follow_redirects=True).text  # fmt: skip

    assert "cancel or refund the receipts first" in held
    assert len(rows(app, Admission)) == 1


def test_cancelling_an_admission_with_no_money(app: FastAPI, stay: dict[str, str]) -> None:
    with signed_in_client(app, "ipd.view", "ipd.enter_late") as client:
        response = client.post(stay["page"] + "/cancel", data={"reason": "Wrong patient"})

    assert response.status_code == 303 and response.headers["location"].startswith("/ipd?done=")


@pytest.mark.parametrize(
    ("path", "needs"),
    [
        ("/charges", "ipd.charge"),
        ("/deposits", "ipd.deposit"),
        ("/refunds", "billing.refund"),
        ("/bills", "ipd.bill"),
        ("/transfer", "ipd.transfer"),
        ("/discharge", "ipd.discharge"),
        ("/undo-transfer", "ipd.transfer"),
        ("/undo-discharge", "ipd.discharge"),
        ("/cancel", "ipd.enter_late"),
        ("/receipts/x/cancel", "billing.refund"),
        ("/bills/x/cancel", "billing.refund"),
        ("/charges/x/reverse", "ipd.charge"),
    ],
)
def test_each_action_needs_its_permission(
    app: FastAPI, stay: dict[str, str], path: str, needs: str
) -> None:
    with signed_in_client(app, "ipd.view") as client:
        refused = client.post(stay["page"] + path, data={})
        restrict(app, "ipd.view", needs)
        allowed = client.post(stay["page"] + path, data={})

    assert refused.status_code == 403
    assert allowed.status_code == 303  # reached the action (and was told what was missing)


def test_no_clearance_or_slip_while_the_patient_is_in_bed(
    app: FastAPI, stay: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.clear") as client:
        page = client.get(stay["page"]).text
        slip = client.get(stay["page"] + "/slip", follow_redirects=True).text

    assert "Discharge clearance" not in page
    assert "Enter the discharge first" in slip


def test_the_stays_actions_are_keys_that_open_small_boxes(
    app: FastAPI, stay: dict[str, str]
) -> None:
    with signed_in_client(app, "ipd.view", "ipd.charge", "ipd.deposit", "ipd.transfer",
                          "ipd.discharge", "ipd.enter_late") as client:  # fmt: skip
        staff = client.get(stay["page"]).text
        restrict(app, "ipd.view")
        viewer = client.get(stay["page"]).text

    for k, box in [("Alt+C", "charge"), ("Alt+R", "deposit"), ("Alt+T", "transfer"),
                   ("Alt+D", "discharge")]:  # fmt: skip
        assert f'data-key="{k}"' in staff and f'data-dialog="{box}"' in staff
    assert 'data-key="Alt+X"' in staff and f'data-url="{stay["page"]}/cancel"' in staff
    assert 'data-ask="Discharge this patient?"' in staff
    assert 'data-dialog="charge"' not in viewer and 'data-key="Alt+X"' not in viewer
