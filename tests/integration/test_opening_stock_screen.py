"""The opening stock import screen, end to end over HTTP (synthetic medicines only)."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.helpers import restrict, signed_in_client
from vshms.db import Base
from vshms.stock import opening, services
from vshms.stock.models import Item, MovementKind, StockMovement, Store, StoreKind

NOW = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)
FILE = (
    "name,composition,unit,pack_size,batch_no,expiry,quantity,mrp\n"
    "Paracip 500,Paracetamol 500 mg,tablet,10,PC1,03/2028,340,20.50\n"
    "Azee 500,,tablet,3,AZ1,11/2027,27,71.30\n"  # refused: no composition
)


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        services.create_store(session, code="PH1", name="Main pharmacy", kind=StoreKind.PHARMACY)
        session.commit()
    with signed_in_client(app) as client:
        yield client


def store_id(app: FastAPI) -> str:
    with app.state.session_factory() as session:
        return session.scalars(select(Store.id)).one()


def count(app: FastAPI, model: type) -> int:
    with app.state.session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def check(app: FastAPI, client: TestClient, text: str = FILE):  # type: ignore[no-untyped-def]
    return client.post(
        "/stock/opening/check",
        data={"store": store_id(app)},
        files={"file": ("old-stock.csv", text.encode("utf-8"), "text/csv")},
    )


def carried(page: str) -> dict[str, str]:
    fields = dict(re.findall(r'name="(store|file_name|carried)" value="([^"]*)"', page))
    assert set(fields) == {"store", "file_name", "carried"}
    return fields


def test_the_screen_explains_the_file_and_offers_a_sample(app: FastAPI, ui: TestClient) -> None:
    page = ui.get("/stock/opening")
    sample = ui.get("/stock/opening/sample.csv")

    assert page.status_code == 200
    assert "Import opening stock" in page.text and "Main pharmacy (PH1)" in page.text
    assert 'enctype="multipart/form-data"' in page.text
    assert sample.headers["content-type"].startswith("text/csv")
    assert "attachment" in sample.headers["content-disposition"]
    assert sample.content.startswith(b"\xef\xbb\xbf")  # Excel opens it as UTF-8
    assert sample.content.decode("utf-8-sig") == opening.SAMPLE


def test_the_medicines_screen_links_to_the_import(ui: TestClient) -> None:
    assert 'href="/stock/opening"' in ui.get("/stock/masters").text


def test_checking_shows_what_would_happen_and_keeps_nothing(app: FastAPI, ui: TestClient) -> None:
    page = check(app, ui)

    assert page.status_code == 200
    assert "Checked. Nothing has been imported yet." in page.text
    assert "Rows: 1" in page.text and "Loose units: 340" in page.text
    assert "needs its generic composition" in page.text
    assert "Will be refused: 1" in page.text and "Import these rows" in page.text
    assert count(app, Item) == 0 and count(app, StockMovement) == 0


def test_importing_after_the_check_keeps_the_rows_that_were_accepted(
    app: FastAPI, ui: TestClient
) -> None:
    fields = carried(check(app, ui).text)

    done = ui.post("/stock/opening/import", data=fields)

    assert done.status_code == 200 and "Opening stock imported" in done.text
    assert "Refused: 1" in done.text and "Imported: 1" in done.text
    with app.state.session_factory() as session:
        moves = list(session.scalars(select(StockMovement)))
        assert [(m.kind, m.quantity) for m in moves] == [(MovementKind.OPENING, 340)]
        assert session.scalars(select(Item.name)).all() == ["Paracip 500"]
    again = ui.post("/stock/opening/import", data=fields)  # the browser's back and resubmit
    assert "already in the store" in again.text and count(app, StockMovement) == 1


def test_the_batch_card_names_an_opening_line(app: FastAPI, ui: TestClient) -> None:
    ui.post("/stock/opening/import", data=carried(check(app, ui).text))
    with app.state.session_factory() as session:
        batch_id = session.scalars(select(StockMovement.batch_id)).one()

    card = ui.get(f"/stock/batches/{batch_id}")

    assert card.status_code == 200 and "Opening stock" in card.text


def test_a_file_that_cannot_be_used_is_explained(app: FastAPI, ui: TestClient) -> None:
    page = check(app, ui, "name,batch_no,quantity\nParacip,B1,10\n")

    assert page.status_code == 422
    assert "missing: expiry" in page.text


def test_no_file_chosen_is_explained(app: FastAPI, ui: TestClient) -> None:
    page = ui.post("/stock/opening/check", data={"store": store_id(app)})

    assert page.status_code == 422 and "Choose the CSV file" in page.text


def test_a_damaged_carried_file_imports_nothing(app: FastAPI, ui: TestClient) -> None:
    fields = carried(check(app, ui).text) | {"carried": "not-a-file!"}

    page = ui.post("/stock/opening/import", data=fields)

    assert page.status_code == 422 and "choose it again" in page.text
    assert count(app, StockMovement) == 0


@pytest.mark.parametrize("held", [("stock.masters",), ("stock.adjust",)])
def test_the_import_needs_both_masters_and_adjust(
    app: FastAPI, ui: TestClient, held: tuple[str, ...]
) -> None:
    fields = carried(check(app, ui).text)
    restrict(app, "stock.view", *held)

    assert ui.get("/stock/opening").status_code == 403
    assert ui.get("/stock/opening/sample.csv").status_code == 403
    assert check(app, ui).status_code == 403
    assert ui.post("/stock/opening/import", data=fields).status_code == 403
    assert count(app, StockMovement) == 0


def test_the_link_is_hidden_from_someone_who_cannot_import(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "stock.view", "stock.masters")

    page = ui.get("/stock/masters")

    assert page.status_code == 200 and 'href="/stock/opening"' not in page.text


# ---------------------------------------------------------------- typing it in

BATCH = {"batch_no": "PC9", "expiry": "03/2028", "quantity": "120", "mrp": "20.50"}


def add_medicine(app: FastAPI) -> str:
    with app.state.session_factory() as session:
        item = services.create_item(session, code="PARA500", name="Paracip 500",
                                    store_kind=StoreKind.PHARMACY, unit="tablet", pack_size=10,
                                    generic_name="Paracetamol 500 mg")  # fmt: skip
        session.commit()
        return item.id


def test_the_sidebar_offers_opening_stock_to_those_who_may_enter_it(
    app: FastAPI, ui: TestClient
) -> None:
    allowed = ui.get("/stock").text
    restrict(app, "stock.view", "stock.masters")
    denied = ui.get("/stock").text

    assert 'href="/stock/opening/enter"' in allowed
    assert 'href="/stock/opening/enter"' not in denied


def test_finding_lists_medicines_in_vshms_then_the_catalogue(app: FastAPI, ui: TestClient) -> None:
    add_medicine(app)

    found = ui.get("/stock/opening/enter/find", params={"store": store_id(app), "q": "paracetamol"})

    assert found.status_code == 200
    assert found.text.index("Already in VSHMS") < found.text.index("From the medicine catalogue")
    assert 'name="item"' in found.text and 'name="pick"' in found.text
    assert "Not listed: add a new medicine by hand" in found.text


def test_a_catalogue_pick_adds_the_medicine_and_its_stock_together(
    app: FastAPI, ui: TestClient
) -> None:
    found = ui.get(
        "/stock/opening/enter/find", params={"store": store_id(app), "q": "paracetamol 500"}
    )
    pick = re.search(r'name="pick" value="(\d+)"', found.text).group(1)  # type: ignore[union-attr]
    form = ui.get("/stock/opening/enter", params={"store": store_id(app), "pick": pick}).text
    code = re.search(r'name="catalogue_code" value="([^"]+)"', form).group(1)  # type: ignore[union-attr]

    medicine = {"name": "Paracip 500", "composition": "Paracetamol 500 mg", "unit": "tablet",
                "pack_size": "10", "catalogue_code": code}  # fmt: skip
    saved = ui.post(
        "/stock/opening/enter", data={"store": store_id(app), "pick": pick, **medicine, **BATCH}
    )

    assert saved.status_code == 303 and "new%20medicine" in saved.headers["location"]
    with app.state.session_factory() as session:
        item = session.scalars(select(Item)).one()
        assert (item.name, item.catalogue_code) == ("Paracip 500", code)
        assert session.scalars(select(StockMovement.quantity)).all() == [120]
    page = ui.get(saved.headers["location"]).text
    assert "Paracip 500, batch PC9: 120 added" in page and "Opening stock in this store" in page


def test_a_medicine_already_in_vshms_needs_only_the_batch(app: FastAPI, ui: TestClient) -> None:
    item = add_medicine(app)
    form = ui.get("/stock/opening/enter", params={"store": store_id(app), "item": item}).text

    saved = ui.post("/stock/opening/enter", data={"store": store_id(app), "item": item, **BATCH})

    assert "Paracip 500" in form and 'name="composition"' not in form
    assert saved.status_code == 303
    assert count(app, Item) == 1 and count(app, StockMovement) == 1


def test_a_refused_entry_says_why_and_keeps_what_was_typed(app: FastAPI, ui: TestClient) -> None:
    item = add_medicine(app)

    typed = {"store": store_id(app), "item": item, **BATCH, "expiry": "13/2028"}

    page = ui.post("/stock/opening/enter", data=typed)

    assert page.status_code == 422
    assert "13/2028 is not a real date" in page.text
    assert 'value="PC9"' in page.text and 'value="120"' in page.text
    assert count(app, StockMovement) == 0


@pytest.mark.parametrize("held", [("stock.masters",), ("stock.adjust",)])
def test_entering_needs_both_masters_and_adjust(
    app: FastAPI, ui: TestClient, held: tuple[str, ...]
) -> None:
    item = add_medicine(app)
    restrict(app, "stock.view", *held)

    assert ui.get("/stock/opening/enter").status_code == 403
    assert ui.get("/stock/opening/enter/find", params={"q": "para"}).status_code == 403
    posted = ui.post("/stock/opening/enter", data={"store": store_id(app), "item": item, **BATCH})
    assert posted.status_code == 403 and count(app, StockMovement) == 0


def test_names_starting_with_the_search_come_first(app: FastAPI, ui: TestClient) -> None:
    with app.state.session_factory() as session:
        for code, name in (("A1", "Augmentin 625"), ("M1", "Mox 500")):
            services.create_item(session, code=code, name=name, store_kind=StoreKind.PHARMACY,
                                 generic_name="Amoxicillin 500 mg")  # fmt: skip
        session.commit()

    found = ui.get("/stock/opening/enter/find", params={"store": store_id(app), "q": "mox"}).text

    assert found.index("Mox 500") < found.index("Augmentin 625")


def test_entering_opening_stock_is_a_register_with_the_batch_in_a_box(
    app: FastAPI, ui: TestClient
) -> None:
    item = add_medicine(app)
    ui.post("/stock/opening/enter", data={"store": store_id(app), "item": item, **BATCH})

    listed = ui.get("/stock/opening/enter", params={"store": store_id(app)}).text
    picked = ui.get("/stock/opening/enter", params={"store": store_id(app), "item": item}).text

    assert 'data-key="F4"' in listed and 'data-key="Alt+I"' in listed
    assert 'data-href="/stock/batches/' in listed  # Enter on a line opens its stock card
    assert 'data-dialog="entry"' not in listed
    assert 'data-dialog="entry"' in picked and "openDialog('entry')" in picked


def test_importing_a_file_is_done_with_keys(app: FastAPI, ui: TestClient) -> None:
    start = ui.get("/stock/opening").text

    checked = check(app, ui).text

    assert 'data-key="F5"' in start and 'form="check-form"' in start
    assert 'data-key="Alt+D"' in start and 'data-key="Alt+E"' in start
    assert 'form="import-form"' in checked and 'data-ask="Import these rows?"' in checked
