"""Without "stock.quantities" the stock list shows status and expiry only (synthetic data)."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.integration.test_stock_ui import NOW, TODAY
from vshms.core.permissions import DEFAULT_ROLES
from vshms.db import Base
from vshms.stock import demo_seed
from vshms.stock.models import Batch, Item


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """The demo stock, and a user who may see stock but not its quantities (a nurse)."""
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        demo_seed.seed(session, TODAY, NOW, "1")
    with signed_in_client(app, "stock.view") as signed_in:
        yield signed_in


def row_of(page: str, name: str) -> str:
    return page.split(name, 1)[1].split("</tr>", 1)[0]


def test_a_nurse_sees_status_and_expiry_but_no_numbers(client: TestClient) -> None:
    page = client.get("/stock").text

    assert "Paracetamol 500 mg tablet" in page and "In stock" in row_of(page, "Paracetamol 500")
    assert "Low stock" in row_of(page, "Pantoprazole 40 mg")
    assert "Value at cost" not in page and "On hand" not in page and "MRP" not in page
    assert "Stock value at cost" not in page
    assert "/stock/batches/" not in page  # the stock card is not linked


def test_the_low_stock_view_says_low_or_out(client: TestClient) -> None:
    page = client.get("/stock?view=low").text

    assert "Low stock" in row_of(page, "Pantoprazole 40 mg")
    assert "Out of stock" in row_of(page, "Ibuprofen 400 mg")  # its only batch has expired
    assert "Usable now" not in page and "Short by" not in page


def test_the_table_fragment_hides_numbers_too(client: TestClient) -> None:
    fragment = client.get("/stock/table?view=all").text

    assert "In stock" in fragment and "Value at cost" not in fragment


def test_the_stock_card_needs_the_quantities(app: FastAPI, client: TestClient) -> None:
    with app.state.session_factory() as session:
        item = session.scalars(select(Item).where(Item.code == "PARA500")).one()
        batch = session.scalars(select(Batch).where(Batch.item_id == item.id)).first()
    assert batch is not None

    refused = client.get(f"/stock/batches/{batch.id}").status_code
    restrict(app, "stock.view", "stock.quantities")
    allowed = client.get(f"/stock/batches/{batch.id}").status_code

    assert (refused, allowed) == (403, 200)


def test_pharmacists_still_see_the_numbers(app: FastAPI, client: TestClient) -> None:
    restrict(app, "stock.view", "stock.quantities")

    page = client.get("/stock").text

    assert "On hand" in page and "Stock value at cost" in page and "/stock/batches/" in page
    assert "In stock" not in page


def test_only_the_pharmacy_and_the_manager_get_quantities_by_default() -> None:

    holders = {code for code, (_, perms) in DEFAULT_ROLES.items() if "stock.quantities" in perms}

    assert holders == {"pharmacist", "manager", "admin"}
