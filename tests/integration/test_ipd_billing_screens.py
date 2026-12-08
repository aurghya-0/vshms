"""IPD bills from the tariff card: Settings → Tariff card and the bill screens (synthetic data)."""

import re
from datetime import datetime

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.unit.ipd.conftest import make_patient
from vshms.admin import print_style
from vshms.billing.models import Invoice, InvoiceVoid
from vshms.core import modules
from vshms.core.clock import INDIA
from vshms.db import Base
from vshms.tariff import card as tariff
from vshms.tariff.models import TariffCharge, TariffRoom

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=INDIA)
STAY = {"in_day": "2026-12-01", "in_time": "10:00", "out_day": "2026-12-04", "out_time": "11:00"}


def switch_on(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipdbill", enabled=True, actor_id="a", now=NOW)
        session.commit()


@pytest.fixture
def ready(app: FastAPI) -> dict[str, str]:
    """IPD billing on; the usual card with General at ₹1,000 bed and ₹200 admission, ICU at
    ₹5,000 bed; ECG ₹250,
    ventilator left blank; one patient."""
    switch_on(app)
    with app.state.session_factory() as session:
        tariff.start_from_usual(session, actor_id="a", now=NOW)
        current = tariff.card(session)
        named = {x.name: x.id for x in [*current.rooms, *current.room_charges, *current.extras]}
        rates = {(named["Bed charges"], named["General"]): 100_000,
                 (named["Bed charges"], named["ICU"]): 500_000,
                 (named["Admission charges"], named["General"]): 20_000}  # fmt: skip
        tariff.save(session, tariff.Changes(rates, {named["ECG"]: 25_000}, frozenset()),
                    actor_id="a", now=NOW)  # fmt: skip
        named["uhid"] = make_patient(session, 1).uhid
        session.commit()
    return named


def bill_form(ready: dict[str, str], *lines: tuple[str, str, str, str], **change: str) -> dict:
    rows = lines or ((ready["Admission charges"], "Admission charges", "1", ""),
                     (ready["Bed charges"], "Bed charges", "3", ""),
                     (ready["ECG"], "ECG", "2", ""))  # fmt: skip
    form: dict[str, object] = {
        "uhid": ready["uhid"], "room_id": ready["General"], **STAY, "doctor": "Dr. Test",
        "discount": "", "mode": "Cash", "received": "",
        "line_charge": [r[0] for r in rows], "line_name": [r[1] for r in rows],
        "line_qty": [r[2] for r in rows], "line_rate": [r[3] for r in rows],
    }  # fmt: skip
    form.update(change)
    return form


def test_ipd_billing_is_closed_until_the_module_is_switched_on(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)

    with signed_in_client(app) as client:
        bill = client.get("/ipd-bills/new").status_code
        card = client.get("/settings/tariff").status_code
        menu = client.get("/menu").text

    assert bill != 200 and card != 200
    assert 'href="/ipd-bills/new"' not in menu


def test_the_menu_offers_the_bill_and_the_card_once_on(app: FastAPI) -> None:
    switch_on(app)

    with signed_in_client(app) as client:
        menu = client.get("/menu").text

    assert 'href="/ipd-bills/new" data-key="H"' in menu
    assert 'href="/settings/tariff" data-key="X"' in menu


def test_an_empty_card_offers_the_usual_list_and_fills_it(app: FastAPI) -> None:
    switch_on(app)

    with signed_in_client(app) as client:
        empty = client.get("/settings/tariff").text
        started = client.post("/settings/tariff/start")
        card = client.get("/settings/tariff").text

    assert "Start from the usual list" in empty
    assert started.status_code == 303
    assert "Semi-private" in card and "Bio-medical waste (BMW) charges" in card
    assert 'data-key="F5"' in card  # saving the card is F5


def test_the_card_is_for_administrators_only(app: FastAPI, ready: dict[str, str]) -> None:
    with signed_in_client(app, "billing.create") as client:
        shown = client.get("/settings/tariff").status_code
        saved = client.post("/settings/tariff", data={}).status_code

    assert shown == 403 and saved == 403


def test_saving_the_card_stores_rates_typed_in_rupees(app: FastAPI, ready: dict[str, str]) -> None:
    bed, general, ecg = ready["Bed charges"], ready["General"], ready["ECG"]
    on = [ready[n] for n in ("General", "Semi-private", "Deluxe", "ICU", "Bed charges", "ECG")]

    with signed_in_client(app, "admin.masters") as client:
        response = client.post("/settings/tariff", data={
            f"r_{bed}_{general}": "1,250.50", f"x_{ecg}": "300", "on": on,
        })  # fmt: skip

    with app.state.session_factory() as session:
        current = tariff.card(session, include_off=True)
        nursing = session.get(TariffCharge, ready["Nursing charges"])
        assert current.rate(bed, general) == 125_050
        assert session.get(TariffCharge, ecg).rate_paise == 30_000  # type: ignore[union-attr]
        assert nursing is not None and not nursing.active  # its box was left unticked
    assert "saved" in response.headers["location"]


def test_a_rate_that_is_not_an_amount_is_explained(app: FastAPI, ready: dict[str, str]) -> None:
    with signed_in_client(app, "admin.masters") as client:
        response = client.post("/settings/tariff", data={f"x_{ready['ECG']}": "three hundred"})

    assert "problem=" in response.headers["location"]


def test_adding_a_room_and_a_charge_from_their_boxes(app: FastAPI, ready: dict[str, str]) -> None:
    with signed_in_client(app, "admin.masters") as client:
        client.post("/settings/tariff/rooms", data={"name": "Private", "icu": ""})
        client.post("/settings/tariff/charges", data={"name": "Dressing", "unit": "use"})
        card = client.get("/settings/tariff").text

    with app.state.session_factory() as session:
        names = session.scalars(select(TariffRoom.name)).all()
    assert "Private" in names and "Dressing" in card


def test_without_a_patient_the_bill_screen_asks_whom_it_is_for(
    app: FastAPI, ready: dict[str, str]
) -> None:
    with signed_in_client(app, "billing.create") as client:
        pick = client.get("/ipd-bills/new").text
        found = client.get("/ipd-bills/new", params={"q": "Test Patient"}).text

    assert "Which patient is this IPD bill for?" in pick
    assert f'href="/ipd-bills/new?uhid={ready["uhid"]}"' in found


def test_the_bill_screen_carries_the_card_and_counts_the_days(
    app: FastAPI, ready: dict[str, str]
) -> None:
    with signed_in_client(app, "billing.create") as client:
        page = client.get("/ipd-bills/new", params={"uhid": ready["uhid"]}).text
        days = client.get("/ipd-bills/days", params={**STAY, "room_id": ready["General"]}).json()
        wrong = client.get("/ipd-bills/days", params={**STAY, "room_id": ready["General"],
                                                      "out_day": "2026-11-30"}).json()  # fmt: skip

    assert 'x-data="stayBill"' in page and "Semi-private" in page and "ECG" in page
    assert days == {"days": 3, "rooms": [{"id": ready["General"], "days": 3, "first": True}]}
    assert wrong["days"] == 0 and "after the admission" in wrong["problem"]


def test_saving_a_bill_opens_it_and_it_prints_and_is_listed(
    app: FastAPI, ready: dict[str, str]
) -> None:
    with signed_in_client(app, "billing.create", "billing.view") as client:
        saved = client.post("/ipd-bills/new", data=bill_form(ready))
        page = client.get(saved.headers["location"]).text
        printed = client.get(saved.headers["location"] + "/print").text
        listed = client.get("/billing/bills", params={"start": "2026-12-04"}).text

    with app.state.session_factory() as session:
        invoice = session.scalars(select(Invoice)).one()
    assert saved.status_code == 303 and saved.headers["location"] == f"/ipd-bills/{invoice.id}"
    assert invoice.number == "H1/26-27/00001" and invoice.net_paise == 20_000 + 300_000 + 50_000
    assert "3,700.00" in page and "Dr. Test" in page and 'data-key="Alt+P"' in page
    assert "IPD FINAL BILL" in printed and "General · 3 days" in printed
    assert f'href="/ipd-bills/{invoice.id}"' in listed


def test_the_printed_ipd_bill_takes_the_hospitals_print_style(
    app: FastAPI, ready: dict[str, str]
) -> None:
    with app.state.session_factory() as session:
        print_style.choose(session, header_colour="black", report_theme="ledger", actor_id="a",
                           now=NOW)  # fmt: skip
        session.commit()

    with signed_in_client(app, "billing.create", "billing.view") as client:
        saved = client.post("/ipd-bills/new", data=bill_form(ready))
        printed = client.get(saved.headers["location"] + "/print").text

    assert "sheet--a4 theme--ledger" in printed


def test_a_refused_bill_explains_and_keeps_what_was_typed(
    app: FastAPI, ready: dict[str, str]
) -> None:
    lines = ((ready["Ventilator"], "Ventilator", "2", ""), ("other", "Dressing", "1", "150"))

    with signed_in_client(app, "billing.create") as client:
        response = client.post("/ipd-bills/new", data=bill_form(ready, *lines))

    assert response.status_code == 422
    assert "Ventilator has no rate yet" in response.text
    assert re.search(r"Dressing.{0,40}150", response.text.replace("&#34;", '"'))


def test_billing_needs_billing_create(app: FastAPI, ready: dict[str, str]) -> None:
    with signed_in_client(app, "billing.view") as client:
        shown = client.get("/ipd-bills/new").status_code
        saved = client.post("/ipd-bills/new", data=bill_form(ready)).status_code

    assert shown == 403 and saved == 403


def test_cancelling_a_bill_needs_billing_refund_and_keeps_it(
    app: FastAPI, ready: dict[str, str]
) -> None:
    with signed_in_client(app, "billing.create", "billing.view") as client:
        page = client.post("/ipd-bills/new", data=bill_form(ready)).headers["location"]
        refused = client.post(page + "/cancel", data={"reason": "Typed the wrong room"})
        restrict(app, "billing.view", "billing.refund")
        no_reason = client.post(page + "/cancel", data={"reason": ""})
        cancelled = client.post(page + "/cancel", data={"reason": "Typed the wrong room"})
        shown = client.get(page).text

    with app.state.session_factory() as session:
        assert session.scalars(select(Invoice)).one() is not None  # the bill stays on record
        assert len(session.scalars(select(InvoiceVoid)).all()) == 1
    assert refused.status_code == 403
    assert "problem=" in no_reason.headers["location"]
    assert (
        "Bill+cancelled" in cancelled.headers["location"]
        or "Bill%20cancelled" in cancelled.headers["location"]
    )
    assert "Cancelled" in shown and 'data-key="Alt+X"' not in shown


def test_importing_a_card_from_a_file(app: FastAPI) -> None:
    switch_on(app)
    data = b"Particular,Charged,General,Rate\nBed charges,per day,1000,\nECG,each time,,250\n"

    with signed_in_client(app, "admin.masters") as client:
        done = client.post(
            "/settings/tariff/import", files={"file": ("card.csv", data, "text/csv")}
        )
        no_file = client.post("/settings/tariff/import", data={})
        card = client.get("/settings/tariff").text

    assert "imported" in done.headers["location"]
    assert "problem=" in no_file.headers["location"]
    assert 'data-key="Alt+I"' in card and "ECG" in card and 'value="250"' in card


def test_the_days_split_by_room_when_the_patient_was_moved(
    app: FastAPI, ready: dict[str, str]
) -> None:
    query = [*({**STAY, "room_id": ready["General"]}).items(), ("move_room", ready["ICU"]),
             ("move_day", "2026-12-02"), ("move_time", "18:00")]  # fmt: skip

    with signed_in_client(app) as client:
        days = client.get("/ipd-bills/days", params=query).json()

    assert days["days"] == 3
    assert [(r["id"], r["days"]) for r in days["rooms"]] == [
        (ready["General"], 1),
        (ready["ICU"], 2),
    ]


def test_a_bill_with_a_move_saves_and_shows_the_move(app: FastAPI, ready: dict[str, str]) -> None:
    form = bill_form(
        ready, (ready["Admission charges"], "Admission charges", "1", ""),
        (ready["Bed charges"], "Bed charges", "1", ""),
        (ready["Bed charges"], "Bed charges", "2", ""),
        move_room=ready["ICU"], move_day="2026-12-02", move_time="18:00",
    )  # fmt: skip
    form["line_room"] = [ready["General"], ready["General"], ready["ICU"]]

    with signed_in_client(app) as client:
        saved = client.post("/ipd-bills/new", data=form, follow_redirects=True)

    assert saved.status_code == 200, saved.text[:400]
    assert "then ICU from 02-12-2026 6:00 PM" in saved.text
    with app.state.session_factory() as session:
        invoice = session.scalars(select(Invoice)).one()
        assert invoice.subtotal_paise == 20_000 + 100_000 + 2 * 500_000


def test_the_doctor_is_typed_with_the_hospitals_doctors_offered(
    app: FastAPI, ready: dict[str, str]
) -> None:
    form = bill_form(ready, doctor="Dr. Visiting Surgeon")

    with signed_in_client(app) as client:
        page = client.get("/ipd-bills/new", params={"uhid": ready["uhid"]}).text
        client.post("/ipd-bills/new", data=form, follow_redirects=True)

    assert (
        'role="combobox"' in page and "data-doctors=" in page and '<select id="doctor"' not in page
    )
    with app.state.session_factory() as session:
        assert session.scalars(select(Invoice)).one().doctor_name == "Dr. Visiting Surgeon"


def test_a_new_patient_is_registered_on_the_way_to_the_bill(
    app: FastAPI, ready: dict[str, str]
) -> None:
    with signed_in_client(app) as client:
        pick = client.get("/ipd-bills/new", params={"q": "Ramesh"}).text
        form_page = client.get("/patients/new", params={"then": "ipd-bill", "name": "Ramesh"}).text
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', form_page)
        data = {"then": "ipd-bill", "action": "save", "name": "Ramesh Test", "sex": "M",
                "age_mode": "age", "age_value": "40", "age_unit": "years", "mobile": "9800000001",
                "category": "General", "relation": "S/o", "consent": "on"}  # fmt: skip
        if csrf:
            data["csrf_token"] = csrf.group(1)
        saved = client.post("/patients", data=data, follow_redirects=False)

    assert 'href="/patients/new?then=ipd-bill&amp;name=Ramesh"' in pick
    assert "Save and make the IPD bill" in form_page and "Doctor for the OPD token" not in form_page
    assert saved.status_code == 303, saved.text[:600]
    assert saved.headers["location"].startswith("/ipd-bills/new?uhid=")


def test_registering_ignores_an_unknown_next_step(app: FastAPI, ready: dict[str, str]) -> None:
    with signed_in_client(app) as client:
        page = client.get("/patients/new", params={"then": "https://example.com"}).text

    assert 'name="then"' not in page and "Save and issue token" in page


def opd_off(app: FastAPI) -> None:
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="opd", enabled=False, actor_id="a", now=NOW)
        session.commit()


def test_ipd_billing_works_with_the_opd_switched_off(app: FastAPI, ready: dict[str, str]) -> None:
    opd_off(app)

    with signed_in_client(app) as client:
        menu = client.get("/menu").text
        saved = client.post("/ipd-bills/new", data=bill_form(ready))
        printed = client.get(saved.headers["location"] + "/print")
        listed = client.get("/billing/bills", params={"start": "2026-12-04"}).text
        queue = client.get("/queue").status_code
        opd_bill = client.get("/billing/new").status_code

    assert saved.status_code == 303 and printed.status_code == 200
    assert 'href="/ipd-bills/new"' in menu and 'href="/patients/new"' in menu
    assert 'href="/billing/bills"' in menu and 'href="/billing/new"' not in menu
    assert "/ipd-bills/" in listed
    assert queue != 200 and opd_bill != 200


def test_without_the_opd_registering_always_leads_on_to_the_ipd_bill(
    app: FastAPI, ready: dict[str, str]
) -> None:
    opd_off(app)
    data = {"action": "save", "name": "Ramesh Test", "sex": "M", "age_mode": "age",
            "age_value": "40", "age_unit": "years", "mobile": "9800000002",
            "category": "General", "relation": "S/o", "consent": "on"}  # fmt: skip

    with signed_in_client(app) as client:
        page = client.get("/patients/new").text
        saved = client.post("/patients", data=data, follow_redirects=False)

    assert "Save and make the IPD bill" in page and "Save and issue token" not in page
    assert saved.status_code == 303, saved.text[:400]
    assert saved.headers["location"].startswith("/ipd-bills/new?uhid=")


def test_registering_is_closed_when_neither_opd_nor_ipd_billing_is_on(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    opd_off(app)

    with signed_in_client(app) as client:
        page = client.get("/patients/new").status_code

    assert page != 200


def test_the_bills_list_leaves_out_ipd_bills_when_ipd_billing_is_off(
    app: FastAPI, ready: dict[str, str]
) -> None:
    with signed_in_client(app) as client:
        client.post("/ipd-bills/new", data=bill_form(ready))
        with app.state.session_factory() as session:
            modules.set_enabled(session, code="ipdbill", enabled=False, actor_id="a", now=NOW)
            session.commit()

        listed = client.get("/billing/bills", params={"start": "2026-12-04"}).text

    assert "/ipd-bills/" not in listed


def test_an_ipd_bill_discount_needs_a_reason(app: FastAPI, ready: dict[str, str]) -> None:
    with signed_in_client(app) as client:
        refused = client.post("/ipd-bills/new", data=bill_form(ready, discount="100"))
        reasoned = bill_form(ready, discount="100", discount_reason="BPL card")
        saved = client.post("/ipd-bills/new", data=reasoned)

    assert refused.status_code == 422 and "reason for the discount" in refused.text
    assert saved.status_code == 303, saved.text[:400]
    with app.state.session_factory() as session:
        invoice = session.scalars(select(Invoice)).one()
    assert (invoice.discount_paise, invoice.discount_reason) == (10000, "BPL card")
