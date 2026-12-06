"""Optional MRP on the screens: receiving without one, the counter and sale page with no amount,
and Set MRP on the stock card (owner's decision, 06-12-2026). Synthetic data only."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from tests.integration.test_stock_ui import (
    NOW,
    TODAY,
    counter_form,
    item_id,
    one,
    receive_data,
    store_id,
)
from vshms.core.audit import AuditEvent
from vshms.db import Base
from vshms.stock import demo_seed, services
from vshms.stock.models import Batch, StoreKind


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        demo_seed.seed(session, TODAY, NOW, "1")
    with signed_in_client(app) as client:
        yield client


def unpriced_item(app: FastAPI, ui: TestClient) -> str:
    """A new medicine received with the MRP box left empty; returns its batch id."""
    with app.state.session_factory() as session:
        services.create_item(
            session, code="NOPR", name="Unpriced Syrup 100 ml", store_kind=StoreKind.PHARMACY,
            unit="bottle", generic_name="Test syrup", pack_size=1, gst_rate_bp=500,
        )  # fmt: skip
        session.commit()
    saved = ui.post("/stock/receive", data=receive_data(
        app, iid=[item_id(app, "NOPR")], batch=["UP1"], packs=["20"], free=["0"], mrp=[""],
        rate=[""]))  # fmt: skip
    assert saved.status_code == 303, saved.text[:300]
    return one(app, Batch, batch_no="UP1").id  # type: ignore[no-any-return]


def test_goods_can_be_received_without_an_mrp(app: FastAPI, ui: TestClient) -> None:
    batch = unpriced_item(app, ui)

    stock = ui.get(f"/stock?store={store_id(app, 'PH1')}&q=Unpriced").text

    assert one(app, Batch, id=batch).mrp_paise == 0
    assert 'aria-label="No MRP yet"' in stock


def test_the_counter_gives_an_unpriced_medicine_with_no_amount(
    app: FastAPI, ui: TestClient
) -> None:
    unpriced_item(app, ui)

    lines = ui.post("/pharmacy/lines", data=counter_form(app, "NOPR", "2")).text
    sold = ui.post("/pharmacy/dispense", data=counter_form(app, "NOPR", "2"))
    sale = ui.get(sold.headers["location"]).text

    assert 'aria-label="not priced"' in lines and "Set the MRP on the stock card" in lines
    assert sold.status_code == 303
    assert "Issued without prices" in sale and "₹" not in sale.split('class="summary"')[1]


def test_set_mrp_on_the_stock_card_prices_later_sales_only(app: FastAPI, ui: TestClient) -> None:
    batch = unpriced_item(app, ui)
    first = ui.post("/pharmacy/dispense", data=counter_form(app, "NOPR", "1"))
    card = f"/stock/batches/{batch}?store={store_id(app, 'PH1')}"

    saved = ui.post(f"/stock/batches/{batch}/mrp",
                    data={"store": store_id(app, "PH1"), "mrp": "55.50"})  # fmt: skip
    second = ui.post("/pharmacy/dispense", data=counter_form(app, "NOPR", "1"))

    assert first.status_code == second.status_code == 303
    assert "MRP saved" in ui.get(saved.headers["location"]).text
    assert "No MRP yet" not in ui.get(card).text
    assert "Issued without prices" in ui.get(first.headers["location"]).text
    assert "55.50" in ui.get(second.headers["location"]).text
    with app.state.session_factory() as session:
        events = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "stock.batch_mrp_set")
        ).all()
        assert [e.entity_id for e in events] == [batch]


def test_correcting_an_mrp_without_a_reason_says_why_it_was_refused(
    app: FastAPI, ui: TestClient
) -> None:
    batch = unpriced_item(app, ui)
    ui.post(f"/stock/batches/{batch}/mrp", data={"store": store_id(app, "PH1"), "mrp": "50"})

    refused = ui.post(f"/stock/batches/{batch}/mrp",
                      data={"store": store_id(app, "PH1"), "mrp": "60"})  # fmt: skip

    assert "Say why the MRP is being changed" in ui.get(refused.headers["location"]).text
    assert one(app, Batch, id=batch).mrp_paise == 5000


def test_setting_an_mrp_needs_the_medicines_permission(app: FastAPI, ui: TestClient) -> None:
    batch = unpriced_item(app, ui)
    restrict(app, "stock.view", "stock.quantities")

    response = ui.post(f"/stock/batches/{batch}/mrp",
                       data={"store": store_id(app, "PH1"), "mrp": "50"})  # fmt: skip
    card = ui.get(f"/stock/batches/{batch}?store={store_id(app, 'PH1')}").text

    assert response.status_code == 403 and one(app, Batch, id=batch).mrp_paise == 0
    assert 'action="/stock/batches/' + batch + '/mrp"' not in card
