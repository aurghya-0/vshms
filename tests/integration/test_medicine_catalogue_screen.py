"""Adding a medicine from the shipped catalogue on the masters screen (synthetic stock data)."""

from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import signed_in_client
from vshms.db import Base
from vshms.masters import catalogue
from vshms.masters.models import GenericDrug
from vshms.stock import demo_seed
from vshms.stock.models import Item

NOW = datetime(2026, 12, 5, 10, 30, tzinfo=UTC)
TODAY = date(2026, 12, 5)


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        demo_seed.seed(session, TODAY, NOW, "1")
    with signed_in_client(app) as client:
        yield client


def entry_id(app: FastAPI, source: str, code: str) -> int:
    with app.state.session_factory() as session:
        catalogue.ensure_loaded(session, NOW)
        found = session.scalars(
            select(GenericDrug.id).where(GenericDrug.source == source, GenericDrug.code == code)
        ).first()
    assert found is not None
    return found


def item(app: FastAPI, name: str) -> Item | None:
    with app.state.session_factory() as session:
        return session.scalars(select(Item).where(Item.name == name)).first()


def test_typing_in_the_catalogue_box_lists_matching_generics(ui: TestClient) -> None:
    found = ui.get("/stock/masters/catalogue", params={"cq": "amoxy 500"})

    assert found.status_code == 200
    assert 'name="pick"' in found.text and "Amoxycillin" in found.text


def test_a_generic_not_in_the_catalogue_says_to_fill_the_form_by_hand(ui: TestClient) -> None:
    found = ui.get("/stock/masters/catalogue", params={"cq": "zzqx imaginary"})

    assert "Not in the catalogue" in found.text and 'name="pick"' not in found.text


def test_the_catalogue_search_also_works_without_htmx(ui: TestClient) -> None:
    page = ui.get("/stock/masters", params={"cq": "cetirizine"})

    assert page.status_code == 200 and "Cetirizine" in page.text and 'name="pick"' in page.text


def test_picking_an_entry_fills_composition_unit_and_pack_but_not_tax_or_price(
    ui: TestClient, app: FastAPI
) -> None:
    picked = entry_id(app, "PMBJP", "23")  # Paracetamol tablets, 10's

    page = ui.get("/stock/masters", params={"pick": picked}).text

    assert 'name="catalogue_code" value="PMBJP:23"' in page
    assert 'id="unit" class="input" name="unit" value="tablet"' in page
    assert 'name="pack_size" inputmode="numeric" value="10"' in page
    assert 'id="gst_rate" class="input input--num" name="gst_rate" inputmode="decimal"' in page
    assert "From the catalogue" in page and "MRP is entered when stock is received" in page


def test_typing_a_brand_lists_it_with_its_composition_and_maker(ui: TestClient) -> None:
    listed = ui.get("/stock/masters/catalogue", params={"cq": "testoril"}).text

    assert "<b>Testoril LS Syrup</b>" in listed
    assert "Guaifenesin (50mg/5ml)" in listed and "Other Labs Pvt Ltd" in listed


def test_while_the_catalogue_loads_the_suggestions_say_so(ui: TestClient) -> None:
    with catalogue._loading:
        listed = ui.get("/stock/masters/catalogue", params={"cq": "testoril"}).text
        opening = ui.get("/stock/opening/enter/find", params={"q": "testoril"}).text

    assert "still loading" in listed and "Not in the catalogue" not in listed
    assert "still loading" in opening


def test_the_hospitals_own_medicine_is_listed_first_and_not_offered_again(
    ui: TestClient, app: FastAPI
) -> None:
    ui.post("/stock/masters/items", data={
        "name": "Testoril LS Syrup", "generic_name": "Ambroxol + Levosalbutamol + Guaifenesin",
        "catalogue_code": "BRAND:4", "unit": "bottle", "pack_size": "1"})  # fmt: skip

    listed = ui.get("/stock/masters/catalogue", params={"cq": "testoril"}).text

    assert "Already in your Medicine list" in listed
    assert listed.index("Already in your Medicine list") < listed.index("Testoril LS Syrup")
    assert f'name="pick" value="{entry_id(app, "BRAND", "4")}"' not in listed


def test_picking_a_brand_fills_its_name_and_composition(ui: TestClient, app: FastAPI) -> None:
    picked = entry_id(app, "BRAND", "4")  # Testoril LS Syrup, made up

    page = ui.get("/stock/masters", params={"pick": picked}).text

    assert 'name="name" required autocomplete="off"' in page
    assert 'value="Testoril LS Syrup"' in page
    assert (
        'name="generic_name" autocomplete="off" maxlength="250" value="Ambroxol (30mg/5ml) + '
        "Levosalbutamol (1mg/5ml) + Guaifenesin (50mg/5ml)" in page
    )
    assert 'name="catalogue_code" value="BRAND:4"' in page
    assert 'id="unit" class="input" name="unit" value="bottle"' in page


def test_a_medicine_added_from_the_catalogue_keeps_its_entry_and_brand_name(
    ui: TestClient, app: FastAPI
) -> None:
    response = ui.post(
        "/stock/masters/items",
        data={
            "name": "Crocin 500", "generic_name": "Paracetamol Tablets IP 500 mg",
            "catalogue_code": "PMBJP:23", "unit": "tablet", "pack_size": "10",
        },
        follow_redirects=True,
    )  # fmt: skip

    added = item(app, "Crocin 500")
    assert response.status_code == 200 and "Crocin 500 added" in response.text
    assert added is not None and added.catalogue_code == "PMBJP:23"
    assert added.generic_name == "Paracetamol Tablets IP 500 mg" and added.gst_rate_bp is None


def test_picking_an_entry_already_added_warns_but_does_not_block(
    ui: TestClient, app: FastAPI
) -> None:
    ui.post(
        "/stock/masters/items",
        data={"name": "Crocin 500", "generic_name": "Paracetamol Tablets IP 500 mg",
              "catalogue_code": "PMBJP:23"},
    )  # fmt: skip

    page = ui.get("/stock/masters", params={"pick": entry_id(app, "PMBJP", "23")}).text

    assert "Already added" in page and "Crocin 500" in page
    assert 'action="/stock/masters/items"' in page


def test_a_pharmacy_medicine_without_a_composition_is_refused(ui: TestClient, app: FastAPI) -> None:
    response = ui.post(
        "/stock/masters/items", data={"name": "Mystery tablet"}, follow_redirects=True
    )

    assert "needs its generic composition" in response.text
    assert item(app, "Mystery tablet") is None


def test_an_older_medicine_with_no_composition_is_flagged_in_the_list(
    ui: TestClient, app: FastAPI
) -> None:
    with app.state.session_factory() as session:
        old = session.scalars(select(Item).where(Item.code == "PARA500")).one()
        old.generic_name = ""  # as added before the rule existed
        session.commit()

    page = ui.get("/stock/masters").text

    assert "Composition missing" in page


def test_only_someone_with_stock_masters_may_search_the_catalogue(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app, "stock.view") as client:
        found = client.get("/stock/masters/catalogue", params={"cq": "amoxy"})

    assert found.status_code == 403


def test_the_counter_and_stock_list_show_the_composition_under_the_name(
    ui: TestClient, app: FastAPI
) -> None:
    with app.state.session_factory() as session:
        para = session.scalars(select(Item).where(Item.code == "PARA500")).one()
        para.generic_name = "Paracetamol Tablets IP 500 mg"
        session.commit()

    counter = ui.get("/pharmacy/items", params={"q": "paracetamol tablets ip"}).text
    stock = ui.get("/stock").text

    assert "Paracetamol 500 mg tablet" in counter and "Paracetamol Tablets IP 500 mg" in counter
    assert "Paracetamol Tablets IP 500 mg" in stock
