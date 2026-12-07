"""Goods received and Orders to suppliers find a medicine in the catalogue too: the hospital's
own first, then catalogue entries (a pick adds the medicine to the Medicine list and the lines),
then a short form for one that is not listed. Brands in tests are made up."""

from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.helpers import restrict, signed_in_client
from vshms.db import Base
from vshms.masters import catalogue
from vshms.masters.models import GenericDrug
from vshms.stock import demo_seed
from vshms.stock.models import Item, Store

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
TODAY = date(2026, 12, 7)
SCREENS = [("/stock/receive/items", "/stock/receive/lines"),
           ("/stock/orders/items", "/stock/orders/lines")]  # fmt: skip


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        demo_seed.seed(session, TODAY, NOW, "1")
    with signed_in_client(app) as client:
        yield client


def store(app: FastAPI, code: str = "PH1") -> str:
    with app.state.session_factory() as session:
        return session.scalars(select(Store.id).where(Store.code == code)).one()


def entry(app: FastAPI, code: str) -> int:
    with app.state.session_factory() as session:
        catalogue.ensure_loaded(session, NOW)
        return session.scalars(
            select(GenericDrug.id).where(GenericDrug.source == "BRAND", GenericDrug.code == code)
        ).one()


def items_named(app: FastAPI, name: str) -> list[Item]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(Item).where(Item.name == name)))


def item_count(app: FastAPI) -> int:
    with app.state.session_factory() as session:
        return session.scalar(select(func.count()).select_from(Item)) or 0


@pytest.mark.parametrize(("find", "_lines"), SCREENS)
def test_the_search_lists_own_medicines_then_the_catalogue_then_adding_by_hand(
    app: FastAPI, ui: TestClient, find: str, _lines: str
) -> None:
    listed = ui.get(find, params={"store": store(app), "q": "650"}).text

    own = listed.index("Paracetamol 650")
    assert own < listed.index("From the medicine catalogue") < listed.index("Testolo 650 Tablet")
    assert listed.index("Testolo 650 Tablet") < listed.index("add a new medicine by hand")


@pytest.mark.parametrize(("_find", "lines"), SCREENS)
def test_picking_a_catalogue_brand_adds_it_to_the_medicine_list_and_the_lines(
    app: FastAPI, ui: TestClient, _find: str, lines: str
) -> None:
    picked = ui.post(lines, params={"pick": entry(app, "1")}, data={"store": store(app)})

    assert picked.status_code == 200 and "Testolo 650 Tablet" in picked.text
    [added] = items_named(app, "Testolo 650 Tablet")
    assert (added.generic_name, added.catalogue_code) == ("Paracetamol (650mg)", "BRAND:1")
    again = ui.get(_find, params={"store": store(app), "q": "testolo"}).text
    assert "Already in your Medicine list" not in again  # listed as the hospital's own now
    assert f"pick={entry(app, '1')}" not in again


def test_picking_a_brand_twice_adds_it_once(app: FastAPI, ui: TestClient) -> None:
    for _ in range(2):
        ui.post("/stock/receive/lines", params={"pick": entry(app, "1")},
                data={"store": store(app)})  # fmt: skip

    assert len(items_named(app, "Testolo 650 Tablet")) == 1


@pytest.mark.parametrize(("_find", "lines"), SCREENS)
def test_a_medicine_typed_by_hand_is_added_to_the_medicine_list_and_the_lines(
    app: FastAPI, ui: TestClient, _find: str, lines: str
) -> None:
    typed = {"new_name": "Our Gargle", "new_composition": "Povidone iodine (2%)",
             "new_unit": "bottle", "new_pack": "1"}  # fmt: skip

    added = ui.post(lines, params={"pick": "new"}, data={"store": store(app), **typed})

    assert "Our Gargle" in added.text and "HX-Retarget" not in added.headers
    [item] = items_named(app, "Our Gargle")
    assert (item.generic_name, item.unit, item.pack_size, item.catalogue_code) == (
        "Povidone iodine (2%)", "bottle", 1, "",
    )  # fmt: skip


def test_a_medicine_typed_without_its_composition_is_refused_and_the_lines_kept(
    app: FastAPI, ui: TestClient
) -> None:
    before = item_count(app)

    refused = ui.post("/stock/receive/lines", params={"pick": "new"},
                      data={"store": store(app), "q": "gargle", "new_name": "Our Gargle",
                            "new_pack": "1"})  # fmt: skip

    assert refused.headers["HX-Retarget"] == "#suggest"
    assert "needs its generic composition" in refused.text
    assert 'value="Our Gargle"' in refused.text  # what was typed is kept
    assert item_count(app) == before


@pytest.mark.parametrize(("find", "lines"), SCREENS)
def test_without_the_medicine_list_permission_only_own_medicines_are_offered(
    app: FastAPI, ui: TestClient, find: str, lines: str
) -> None:
    restrict(app, "stock.view", "stock.receive", "purchasing.order")
    before = item_count(app)

    listed = ui.get(find, params={"store": store(app), "q": "pa"}).text
    picked = ui.post(lines, params={"pick": entry(app, "1")}, data={"store": store(app)})

    assert "Paracetamol 500" in listed
    assert "From the medicine catalogue" not in listed and "by hand" not in listed
    assert "may not add medicines" in picked.text and item_count(app) == before


def test_a_general_store_is_not_offered_the_medicine_catalogue(
    app: FastAPI, ui: TestClient
) -> None:
    listed = ui.get("/stock/receive/items", params={"store": store(app, "HS1"), "q": "test"})

    assert "From the medicine catalogue" not in listed.text and "by hand" not in listed.text
