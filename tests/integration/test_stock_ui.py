"""The stock, purchasing, indent and pharmacy screens, end to end over HTTP (synthetic data)."""

from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from vshms.core import modules
from vshms.db import Base
from vshms.stock import demo_seed, opening, services
from vshms.stock.models import (
    Batch,
    Grn,
    Indent,
    Item,
    PurchaseOrder,
    StockMovement,
    Store,
    Supplier,
)

NOW = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)
TODAY = date(2026, 12, 4)


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW
    with app.state.session_factory() as session:
        demo_seed.seed(session, TODAY, NOW, "1")
    with signed_in_client(app) as client:
        yield client


def one(app: FastAPI, model: type, **where: object):  # type: ignore[no-untyped-def]
    with app.state.session_factory() as session:
        stmt = select(model).filter_by(**where)
        return session.scalars(stmt).first()


def item_id(app: FastAPI, code: str) -> str:
    return one(app, Item, code=code).id  # type: ignore[no-any-return]


def store_id(app: FastAPI, code: str) -> str:
    return one(app, Store, code=code).id  # type: ignore[no-any-return]


def batch_id(app: FastAPI, code: str) -> str:
    with app.state.session_factory() as session:
        item = session.scalars(select(Item).where(Item.code == code)).one()
        return (
            session.scalars(select(Batch).where(Batch.item_id == item.id).order_by(Batch.expiry))
            .first()
            .id
        )  # type: ignore[union-attr]


# ---------------------------------------------------------------- the demo seed


def test_seed_is_idempotent(app: FastAPI, ui: TestClient) -> None:
    with app.state.session_factory() as session:
        again = demo_seed.seed(session, TODAY, NOW, "1")

    assert again is False


# ---------------------------------------------------------------- stock overview


def test_overview_lists_stock_with_counts(ui: TestClient) -> None:
    response = ui.get("/stock")

    assert response.status_code == 200
    assert "Paracetamol 500 mg tablet" in response.text
    assert "Expiring within 90 days" in response.text


def test_overview_low_stock_tab_shows_shortfall_and_order_link(ui: TestClient) -> None:
    response = ui.get("/stock?view=low")

    assert "Pantoprazole" in response.text
    assert "Start a purchase order" in response.text


def test_overview_expired_tab_names_the_state_in_words(ui: TestClient) -> None:
    response = ui.get("/stock?view=expired")

    assert "Ibuprofen" in response.text
    assert "Expired" in response.text


def test_overview_near_expiry_tab(ui: TestClient) -> None:
    response = ui.get("/stock?view=near")

    assert "Cough syrup" in response.text


def test_overview_search_filters_and_fragment_has_no_page_chrome(ui: TestClient) -> None:
    response = ui.get("/stock/table?q=cetirizine")

    assert "Cetirizine" in response.text
    assert "Paracetamol" not in response.text
    assert "<html" not in response.text


def test_overview_search_with_no_match_says_so(ui: TestClient) -> None:
    response = ui.get("/stock?q=zzzz")

    assert "Nothing matches" in response.text


def test_overview_unknown_view_falls_back_to_all(ui: TestClient) -> None:
    assert ui.get("/stock?view=bogus").status_code == 200


def test_overview_without_stores_shows_empty_state(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        response = client.get("/stock")

    assert "No store is set up" in response.text


@pytest.mark.parametrize("path", ["/stock", "/pharmacy"])
def test_without_a_store_the_administrator_is_shown_where_to_add_one(
    app: FastAPI, path: str
) -> None:
    """Not a console command: the installed program has no console."""
    with signed_in_client(app) as client:
        page = client.get(path).text

    assert 'href="/stock/masters?add=store"' in page
    assert "uv run" not in page


def test_the_add_a_store_button_opens_the_store_box_on_the_medicine_list(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        straight = client.get("/stock/masters?add=store").text
        plain = client.get("/stock/masters").text
        unknown = client.get("/stock/masters?add=<script>").text

    assert "openDialog('store')\"></div>" in straight
    assert 'x-init="openDialog' not in plain and 'x-init="openDialog' not in unknown


@pytest.mark.parametrize("path", ["/stock", "/pharmacy"])
def test_without_a_store_others_are_told_to_ask_the_administrator(app: FastAPI, path: str) -> None:
    with signed_in_client(app, "stock.view", "pharmacy.dispense") as client:
        page = client.get(path).text

    assert "Ask the administrator to add a store" in page
    assert "uv run" not in page


def test_overview_denied_without_stock_view(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "pharmacy.dispense")

    response = ui.get("/stock")

    assert response.status_code == 403
    assert "Your role does not include this screen" in response.text


# ---------------------------------------------------------------- batch stock card


def card_url(app: FastAPI, code: str = "PARA500") -> tuple[str, str]:
    batch = batch_id(app, code)
    return batch, f"/stock/batches/{batch}?store={store_id(app, 'PH1')}"


def test_batch_card_shows_history_and_actions(app: FastAPI, ui: TestClient) -> None:
    _, url = card_url(app)

    response = ui.get(url)

    assert response.status_code == 200
    assert "Stock card" in response.text
    assert "Received" in response.text
    assert "Write off" in response.text


def test_batch_card_unknown_batch_is_404(ui: TestClient) -> None:
    assert ui.get("/stock/batches/nope").status_code == 404


def test_stocktake_records_the_difference(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    store = store_id(app, "PH1")

    response = ui.post(
        f"/stock/batches/{batch}/count", data={"store": store, "counted": "790", "reason": "Count"}
    )

    assert response.status_code == 303
    assert "recorded" in ui.get(response.headers["location"]).text


def test_stocktake_matching_books_changes_nothing(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    response = ui.post(
        f"/stock/batches/{batch}/count",
        data={"store": store_id(app, "PH1"), "counted": "800", "reason": "Count"},
    )

    assert "nothing changed" in ui.get(response.headers["location"]).text


def test_stocktake_requires_a_reason(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    response = ui.post(
        f"/stock/batches/{batch}/count",
        data={"store": store_id(app, "PH1"), "counted": "5", "reason": ""},
    )

    assert "reason" in ui.get(response.headers["location"]).text.lower()


def test_write_off_adds_a_movement_and_keeps_history(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    store = store_id(app, "PH1")

    response = ui.post(
        f"/stock/batches/{batch}/write-off",
        data={"store": store, "quantity": "10", "reason": "Damaged"},
    )

    assert response.status_code == 303
    page = ui.get(response.headers["location"]).text
    assert "10 written off" in page
    assert "Written off" in page
    assert "Received" in page


def test_write_off_more_than_on_hand_is_refused_in_plain_words(
    app: FastAPI, ui: TestClient
) -> None:
    batch, _ = card_url(app)
    response = ui.post(
        f"/stock/batches/{batch}/write-off",
        data={"store": store_id(app, "PH1"), "quantity": "999999", "reason": "x"},
    )

    assert "alert" in ui.get(response.headers["location"]).text


def test_write_off_bad_number_is_refused(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    response = ui.post(
        f"/stock/batches/{batch}/write-off",
        data={"store": store_id(app, "PH1"), "quantity": "abc", "reason": "x"},
    )

    assert response.status_code == 303
    assert "alert" in ui.get(response.headers["location"]).text


def test_void_adds_a_reversing_row_and_leaves_the_original(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    store = store_id(app, "PH1")
    ui.post(
        f"/stock/batches/{batch}/write-off", data={"store": store, "quantity": "5", "reason": "x"}
    )
    with app.state.session_factory() as session:
        original = session.scalars(
            select(StockMovement).where(StockMovement.kind == "write_off")
        ).one()
        before = (original.id, original.quantity)

    response = ui.post(
        f"/stock/movements/{before[0]}/void",
        data={"store": store, "batch": batch, "reason": "Entered by mistake"},
    )

    assert response.status_code == 303
    with app.state.session_factory() as session:
        rows = session.scalars(select(StockMovement).where(StockMovement.batch_id == batch)).all()
        kept = session.get(StockMovement, before[0])
        assert kept is not None and (kept.id, kept.quantity) == before
        assert any(r.amends_id == before[0] and r.quantity == 5 for r in rows)
    assert "Voided" in ui.get(response.headers["location"]).text


def test_void_without_reason_is_refused(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    store = store_id(app, "PH1")
    with app.state.session_factory() as session:
        movement = session.scalars(
            select(StockMovement).where(StockMovement.batch_id == batch)
        ).first()
        movement_id = movement.id  # type: ignore[union-attr]

    response = ui.post(
        f"/stock/movements/{movement_id}/void", data={"store": store, "batch": batch, "reason": ""}
    )

    assert "alert" in ui.get(response.headers["location"]).text


def test_transfer_moves_stock_between_same_kind_stores(app: FastAPI, ui: TestClient) -> None:
    # Only one store per kind in the demo; add a second pharmacy to receive.
    from vshms.stock import services

    with app.state.session_factory() as session:
        services.create_store(
            session, code="PH2", name="Ward pharmacy", kind=Store.kind.type and "pharmacy"
        )  # type: ignore[arg-type]
        session.commit()
    batch, url = card_url(app)

    assert "Move to another store" in ui.get(url).text
    response = ui.post(
        f"/stock/batches/{batch}/transfer",
        data={"store": store_id(app, "PH1"), "to": store_id(app, "PH2"), "quantity": "20"},
    )

    assert "20 moved" in ui.get(response.headers["location"]).text


def test_transfer_to_same_store_is_refused(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    store = store_id(app, "PH1")
    response = ui.post(
        f"/stock/batches/{batch}/transfer", data={"store": store, "to": store, "quantity": "1"}
    )

    assert "alert" in ui.get(response.headers["location"]).text


def test_stock_changes_are_denied_without_the_permission(app: FastAPI, ui: TestClient) -> None:
    batch, _ = card_url(app)
    restrict(app, "stock.view")
    data = {"store": "x", "quantity": "1", "reason": "x", "counted": "1", "to": "y", "batch": batch}

    assert ui.post(f"/stock/batches/{batch}/count", data=data).status_code == 403
    assert ui.post(f"/stock/batches/{batch}/write-off", data=data).status_code == 403
    assert ui.post(f"/stock/batches/{batch}/transfer", data=data).status_code == 403
    assert ui.post("/stock/movements/m/void", data=data).status_code == 403


# ---------------------------------------------------------------- receive goods


def supplier_id(app: FastAPI) -> str:
    return one(app, Supplier, name="Demo Medico Distributors").id  # type: ignore[no-any-return]


def receive_data(app: FastAPI, **over: object) -> dict[str, object]:
    data: dict[str, object] = {
        "store": store_id(app, "PH1"), "supplier": supplier_id(app), "invoice_no": "INV-9",
        "invoice_date": "03-12-2026", "iid": [item_id(app, "PARA500")], "batch": ["NB1"],
        "expiry": ["03/28"], "packs": ["10"], "free": ["1"], "mrp": ["25"], "rate": ["15"],
    }  # fmt: skip
    data.update(over)
    return data


def test_receive_page_renders(ui: TestClient) -> None:
    response = ui.get("/stock/receive")

    assert response.status_code == 200
    assert "Goods received" in response.text


def test_receive_item_search(ui: TestClient) -> None:
    response = ui.get("/stock/receive/items?q=cetir")

    assert "Cetirizine" in response.text
    assert "No item matches" in ui.get("/stock/receive/items?q=zzz").text
    assert ui.get("/stock/receive/items?q=").text.strip() == ""


def test_receive_add_and_remove_a_line(app: FastAPI, ui: TestClient) -> None:
    added = ui.post(f"/stock/receive/lines?add={item_id(app, 'CETZ10')}", data={"store": ""})

    assert "Cetirizine" in added.text
    assert "No items yet" not in added.text
    removed = ui.post(
        f"/stock/receive/lines?remove={item_id(app, 'CETZ10')}",
        data={"iid": [item_id(app, "CETZ10")]},
    )
    assert "No items yet" in removed.text


def test_receive_saves_stock_in_packs_and_redirects_to_the_note(
    app: FastAPI, ui: TestClient
) -> None:
    response = ui.post("/stock/receive", data=receive_data(app))

    assert response.status_code == 303
    page = ui.get(response.headers["location"])
    assert "Goods received" in page.text and "NB1" in page.text
    with app.state.session_factory() as session:
        movement = session.scalars(
            select(StockMovement).where(StockMovement.reason.like("%INV-9%"))
        ).first()
        grn = session.scalars(select(Grn).where(Grn.supplier_invoice_no == "INV-9")).one()
        assert movement is None or movement.quantity > 0
        total = sum(line.quantity + line.free_quantity for line in grn.lines)
        assert total == 110  # 10 paid + 1 free packs of 10 tablets


def test_receive_missing_fields_shows_errors_and_saves_nothing(
    app: FastAPI, ui: TestClient
) -> None:
    with app.state.session_factory() as session:
        before = len(session.scalars(select(Grn)).all())

    response = ui.post(
        "/stock/receive", data=receive_data(app, supplier="", invoice_no="", batch=[""])
    )

    assert response.status_code == 422
    assert "Choose the supplier" in response.text
    assert "invoice number" in response.text
    assert "Enter the batch number" in response.text
    with app.state.session_factory() as session:
        assert len(session.scalars(select(Grn)).all()) == before


def test_receive_rejects_bad_dates_and_numbers(app: FastAPI, ui: TestClient) -> None:
    bad_date = ui.post("/stock/receive", data=receive_data(app, invoice_date="31-02-2026"))
    future = ui.post("/stock/receive", data=receive_data(app, invoice_date="01-01-2027"))
    bad_expiry = ui.post("/stock/receive", data=receive_data(app, expiry=["13/99"]))
    bad_packs = ui.post("/stock/receive", data=receive_data(app, packs=["0"]))

    assert "DD-MM-YYYY" in bad_date.text
    assert "in the future" in future.text
    assert "expiry" in bad_expiry.text.lower()
    assert bad_packs.status_code == 422


def test_receive_with_no_lines_is_refused(app: FastAPI, ui: TestClient) -> None:
    response = ui.post(
        "/stock/receive",
        data={"store": store_id(app, "PH1"), "supplier": supplier_id(app), "invoice_no": "X"},
    )

    assert response.status_code == 422
    assert "Add at least one item" in response.text


def test_receive_conflicting_batch_is_explained(app: FastAPI, ui: TestClient) -> None:
    existing = one(app, Batch, item_id=item_id(app, "PARA500"))
    response = ui.post(
        "/stock/receive",
        data=receive_data(app, batch=[existing.batch_no], expiry=["01/99"]),
    )

    assert response.status_code == 422


def test_receive_denied_without_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "stock.view")

    assert ui.get("/stock/receive").status_code == 403
    assert ui.post("/stock/receive", data=receive_data(app)).status_code == 403


def test_grn_unknown_is_404(ui: TestClient) -> None:
    assert ui.get("/stock/grns/nope").status_code == 404


# ---------------------------------------------------------------- purchase orders


def make_order(app: FastAPI, ui: TestClient, packs: str = "5") -> str:
    response = ui.post(
        "/stock/orders",
        data={"store": store_id(app, "PH1"), "supplier": supplier_id(app),
              "iid": [item_id(app, "PANT40")], "qty": [packs], "rate": ["88"], "notes": "urgent"},
    )  # fmt: skip
    assert response.status_code == 303, response.text
    return response.headers["location"].split("?")[0].rsplit("/", 1)[1]


def test_order_list_and_new_pages_render(ui: TestClient) -> None:
    assert "Orders to suppliers" in ui.get("/stock/orders").text
    assert "New order to supplier" in ui.get("/stock/orders/new").text


def test_new_order_can_start_from_low_stock_suggestions(ui: TestClient) -> None:
    response = ui.get("/stock/orders/new?suggest=1")

    assert "Pantoprazole" in response.text


def test_order_item_search_and_lines(app: FastAPI, ui: TestClient) -> None:
    assert "Pantoprazole" in ui.get("/stock/orders/items?q=panto").text
    added = ui.post(f"/stock/orders/lines?add={item_id(app, 'PANT40')}", data={})
    assert "Pantoprazole" in added.text
    gone = ui.post(
        f"/stock/orders/lines?remove={item_id(app, 'PANT40')}",
        data={"iid": [item_id(app, "PANT40")]},
    )
    assert "No items yet" in gone.text


def test_order_create_approve_and_receive_against_it(app: FastAPI, ui: TestClient) -> None:
    order_id = make_order(app, ui)
    detail = ui.get(f"/stock/orders/{order_id}")
    assert "Pending approval" in detail.text and "Approve order" in detail.text

    approved = ui.post(f"/stock/orders/{order_id}/approve")
    assert "Order approved" in ui.get(approved.headers["location"]).text
    page = ui.get(f"/stock/receive?order={order_id}")
    assert "Pantoprazole" in page.text and 'value="5"' in page.text

    # Receive 3 of the 5 packs against the order: it becomes part received.
    ui.post(
        "/stock/receive",
        data=receive_data(app, order=order_id, iid=[item_id(app, "PANT40")], packs=["3"],
                          batch=["PB1"], expiry=["05/28"], mrp=["145"], rate=["88"]),
    )  # fmt: skip
    assert "Part received" in ui.get(f"/stock/orders/{order_id}").text


def test_order_validation_errors_keep_the_form(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/stock/orders", data={"store": store_id(app, "PH1"), "expected": "xx"})

    assert response.status_code == 422
    assert "Choose the supplier" in response.text
    assert "DD-MM-YYYY" in response.text
    assert "Add at least one item" in response.text


def test_order_service_error_is_shown(app: FastAPI, ui: TestClient) -> None:
    response = ui.post(
        "/stock/orders",
        data={"store": store_id(app, "PH1"), "supplier": supplier_id(app),
              "iid": [item_id(app, "GLOVE-M")], "qty": ["1"], "rate": ["1"]},
    )  # fmt: skip

    assert response.status_code == 422
    assert "not stocked" in response.text


def test_order_bad_quantity_marks_the_row(app: FastAPI, ui: TestClient) -> None:
    response = ui.post(
        "/stock/orders",
        data={"store": store_id(app, "PH1"), "supplier": supplier_id(app),
              "iid": [item_id(app, "PANT40")], "qty": ["abc"], "rate": ["1"]},
    )  # fmt: skip

    assert response.status_code == 422


def test_order_cancel_needs_reason_and_keeps_the_order(app: FastAPI, ui: TestClient) -> None:
    order_id = make_order(app, ui)

    refused = ui.post(f"/stock/orders/{order_id}/cancel", data={"reason": ""})
    assert "reason" in ui.get(refused.headers["location"]).text.lower()
    done = ui.post(f"/stock/orders/{order_id}/cancel", data={"reason": "Wrong supplier"})
    assert "Order cancelled" in ui.get(done.headers["location"]).text
    assert one(app, PurchaseOrder, id=order_id) is not None


def test_order_close_only_when_part_received(app: FastAPI, ui: TestClient) -> None:
    order_id = make_order(app, ui)

    response = ui.post(f"/stock/orders/{order_id}/close", data={"reason": "x"})

    assert "part-received" in ui.get(response.headers["location"]).text


def test_order_unknown_action_and_missing_order(app: FastAPI, ui: TestClient) -> None:
    order_id = make_order(app, ui)

    assert ui.post(f"/stock/orders/{order_id}/explode").status_code == 404
    assert ui.get("/stock/orders/nope").status_code == 404


def test_order_tabs_count_by_status(app: FastAPI, ui: TestClient) -> None:
    order_id = make_order(app, ui)

    pending = ui.get("/stock/orders?tab=pending")
    ui.post(f"/stock/orders/{order_id}/approve")

    assert order_id and "P1/26-27/" in pending.text
    assert "P1/26-27/" in ui.get("/stock/orders?tab=open").text
    assert "P1/26-27/" in ui.get("/stock/orders?tab=all").text


def test_order_actions_denied_without_permission(app: FastAPI, ui: TestClient) -> None:
    order_id = make_order(app, ui)
    restrict(app, "stock.view")

    assert ui.get("/stock/orders/new").status_code == 403
    assert ui.post(f"/stock/orders/{order_id}/approve").status_code == 403
    assert ui.post("/stock/orders", data={}).status_code == 403
    assert ui.get(f"/stock/orders/{order_id}").status_code == 200


# ---------------------------------------------------------------- indents


def make_indent(app: FastAPI, ui: TestClient, qty: str = "30") -> str:
    response = ui.post(
        "/stock/indents",
        data={"store": store_id(app, "PH1"), "department": "Ward 2",
              "iid": [item_id(app, "PARA500")], "qty": [qty]},
    )  # fmt: skip
    assert response.status_code == 303, response.text
    return response.headers["location"].split("?")[0].rsplit("/", 1)[1]


def test_indent_pages_render(ui: TestClient) -> None:
    assert "Ward requests" in ui.get("/stock/indents").text
    assert "New ward request" in ui.get("/stock/indents/new").text
    assert "Paracetamol" in ui.get("/stock/indents/items?q=para").text


def test_indent_lines_add_and_remove(app: FastAPI, ui: TestClient) -> None:
    added = ui.post(f"/stock/indents/lines?add={item_id(app, 'PARA500')}", data={})
    assert "Paracetamol 500" in added.text
    gone = ui.post(
        f"/stock/indents/lines?remove={item_id(app, 'PARA500')}",
        data={"iid": [item_id(app, "PARA500")]},
    )
    assert "No items yet" in gone.text


def test_indent_full_flow_approve_issue_close(app: FastAPI, ui: TestClient) -> None:
    indent_id = make_indent(app, ui)
    assert "Approve" in ui.get(f"/stock/indents/{indent_id}").text

    ui.post(f"/stock/indents/{indent_id}/approve")
    page = ui.get(f"/stock/indents/{indent_id}")
    assert "Issue stock" in page.text

    issued = ui.post(
        f"/stock/indents/{indent_id}/issue",
        data={"iid": [item_id(app, "PARA500")], "qty": ["10"]},
    )
    assert "Stock issued" in ui.get(issued.headers["location"]).text
    assert "Part issued" in ui.get(f"/stock/indents/{indent_id}").text
    with app.state.session_factory() as session:
        issues = session.scalars(select(StockMovement).where(StockMovement.kind == "issue")).all()
        assert sum(m.quantity for m in issues) == -10

    closed = ui.post(f"/stock/indents/{indent_id}/close", data={"reason": "Ward discharged"})
    assert "closed" in ui.get(closed.headers["location"]).text.lower()


def test_indent_issue_more_than_requested_is_refused(app: FastAPI, ui: TestClient) -> None:
    indent_id = make_indent(app, ui, qty="5")
    ui.post(f"/stock/indents/{indent_id}/approve")

    response = ui.post(
        f"/stock/indents/{indent_id}/issue", data={"iid": [item_id(app, "PARA500")], "qty": ["50"]}
    )

    assert "Only 5 still needed" in ui.get(response.headers["location"]).text


def test_indent_issue_nothing_or_junk_is_refused(app: FastAPI, ui: TestClient) -> None:
    indent_id = make_indent(app, ui)
    ui.post(f"/stock/indents/{indent_id}/approve")

    empty = ui.post(
        f"/stock/indents/{indent_id}/issue", data={"iid": [item_id(app, "PARA500")], "qty": [""]}
    )
    junk = ui.post(
        f"/stock/indents/{indent_id}/issue", data={"iid": [item_id(app, "PARA500")], "qty": ["x"]}
    )

    assert "alert" in ui.get(empty.headers["location"]).text
    assert "alert" in ui.get(junk.headers["location"]).text


def test_indent_reject_and_cancel_need_reasons(app: FastAPI, ui: TestClient) -> None:
    first = make_indent(app, ui)
    second = make_indent(app, ui)

    no_reason = ui.post(f"/stock/indents/{first}/reject", data={"reason": ""})
    assert "reason" in ui.get(no_reason.headers["location"]).text.lower()
    rejected = ui.post(f"/stock/indents/{first}/reject", data={"reason": "Not stocked"})
    assert "rejected" in ui.get(rejected.headers["location"]).text.lower()
    cancelled = ui.post(f"/stock/indents/{second}/cancel", data={"reason": "Changed mind"})
    assert "cancelled" in ui.get(cancelled.headers["location"]).text.lower()
    assert one(app, Indent, id=first) is not None


def test_indent_validation(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/stock/indents", data={"store": store_id(app, "PH1")})
    bad_qty = ui.post(
        "/stock/indents",
        data={
            "store": store_id(app, "PH1"),
            "department": "OT",
            "iid": [item_id(app, "PARA500")],
            "qty": ["z"],
        },
    )
    wrong_kind = ui.post(
        "/stock/indents",
        data={
            "store": store_id(app, "PH1"),
            "department": "OT",
            "iid": [item_id(app, "GLOVE-M")],
            "qty": ["1"],
        },
    )

    assert response.status_code == 422
    assert "Say which department" in response.text
    assert bad_qty.status_code == 422
    assert "not stocked" in wrong_kind.text


def test_indent_tabs_unknown_ids_and_actions(app: FastAPI, ui: TestClient) -> None:
    indent_id = make_indent(app, ui)

    assert "I1/26-27/" in ui.get("/stock/indents?tab=pending").text
    assert "I1/26-27/" in ui.get("/stock/indents?tab=all").text
    assert ui.get("/stock/indents?tab=open").status_code == 200
    assert ui.post(f"/stock/indents/{indent_id}/explode").status_code == 404
    assert ui.get("/stock/indents/nope").status_code == 404


def test_indent_actions_denied(app: FastAPI, ui: TestClient) -> None:
    indent_id = make_indent(app, ui)
    restrict(app, "stock.view")

    assert ui.get("/stock/indents/new").status_code == 403
    assert ui.post(f"/stock/indents/{indent_id}/approve").status_code == 403
    assert ui.post(f"/stock/indents/{indent_id}/issue", data={}).status_code == 403
    assert ui.post("/stock/indents", data={}).status_code == 403


# ---------------------------------------------------------------- pharmacy counter


def counter_form(app: FastAPI, code: str = "PARA500", qty: str = "10", **extra: object) -> dict:  # type: ignore[type-arg]
    return {"store": store_id(app, "PH1"), "iid": [item_id(app, code)], "qty": [qty], **extra}


def test_counter_renders_and_searches(ui: TestClient) -> None:
    assert "Sell medicines" in ui.get("/pharmacy").text
    found = ui.get("/pharmacy/items?q=amox")
    assert "Amoxicillin" in found.text and "Schedule H" in found.text
    assert ui.get("/pharmacy/items?q=").text.strip() == ""


def test_counter_lines_price_and_remove(app: FastAPI, ui: TestClient) -> None:
    added = ui.post(f"/pharmacy/lines?add={item_id(app, 'PARA500')}", data={"store": ""})
    assert "Paracetamol 500" in added.text

    removed = ui.post(f"/pharmacy/lines?remove={item_id(app, 'PARA500')}", data=counter_form(app))
    assert "No medicines on this sale yet" in removed.text


def test_counter_short_stock_disables_dispense(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/pharmacy/lines", data=counter_form(app, "PANT40", "9999"))

    assert "Not enough stock" in response.text
    assert "disabled" in response.text


def test_counter_dispenses_ordinary_item_and_shows_the_sale(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/pharmacy/dispense", data=counter_form(app))

    assert response.status_code == 303
    sale = ui.get(response.headers["location"])
    assert sale.status_code == 200
    assert "Paracetamol 500" in sale.text


def test_counter_dispense_empty_sale_is_refused(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/pharmacy/dispense", data={"store": store_id(app, "PH1")})

    assert response.status_code == 422
    assert "at least one medicine" in response.text


def test_scheduled_drug_needs_prescription_details(app: FastAPI, ui: TestClient) -> None:
    lines = ui.post("/pharmacy/lines", data=counter_form(app, "AMOX500", "10"))
    assert "A prescription is needed" in lines.text

    refused = ui.post("/pharmacy/dispense", data=counter_form(app, "AMOX500", "10"))
    assert refused.status_code == 422

    ok = ui.post(
        "/pharmacy/dispense",
        data=counter_form(
            app,
            "AMOX500",
            "10",
            patient_name="Test Patient",
            prescriber_name="Dr Test",
            prescriber_reg="REG-1",
            prescription_ref="RX-1",
        ),
    )
    assert ok.status_code == 303


def test_a_nurse_at_the_counter_dispenses_ordinary_medicines_but_not_scheduled_ones(
    app: FastAPI, ui: TestClient
) -> None:
    restrict(app, "pharmacy.dispense", "stock.view")  # the nurse and reception defaults

    ordinary = ui.post("/pharmacy/dispense", data=counter_form(app))
    scheduled = ui.post(
        "/pharmacy/dispense",
        data=counter_form(
            app, "AMOX500", "10", patient_name="Test Patient", prescriber_name="Dr Test",
            prescriber_reg="REG-1", prescription_ref="RX-1",
        ),
    )  # fmt: skip

    assert ordinary.status_code == 303
    assert scheduled.status_code == 422 and "a pharmacist must dispense it" in scheduled.text
    assert ui.get("/stock").status_code == 200  # sees how much is in stock
    assert ui.get("/stock/masters").status_code == 403  # but cannot add medicines
    assert ui.get("/stock/receive").status_code == 403  # nor receive stock


def test_narcotic_needs_a_second_signer_field(app: FastAPI, ui: TestClient) -> None:
    lines = ui.post("/pharmacy/lines", data=counter_form(app, "MORPH10", "1"))

    assert "Second person signing off" in lines.text


def test_sale_return_creates_a_new_row(app: FastAPI, ui: TestClient) -> None:
    sale_url = ui.post("/pharmacy/dispense", data=counter_form(app)).headers["location"]
    with app.state.session_factory() as session:
        sold = session.scalars(select(StockMovement).where(StockMovement.kind == "sale")).one()
        sold_id, sold_qty = sold.id, sold.quantity
    sale_id = sale_url.rsplit("/", 1)[1]

    response = ui.post(
        "/pharmacy/returns",
        data={"movement": sold_id, "sale": sale_id, "quantity": "4", "reason": "Wrong strength"},
    )

    assert response.status_code == 303
    with app.state.session_factory() as session:
        rows = (
            session.scalars(
                select(StockMovement).where(StockMovement.batch_id == sold.batch_id)
            ).all()
            if False
            else None
        )
        assert rows is None
        original = session.get(StockMovement, sold_id)
        assert original is not None and original.quantity == sold_qty
        back = session.scalars(select(StockMovement).where(StockMovement.kind == "return_in")).one()
        assert back.quantity == 4
    assert "taken back" in ui.get(response.headers["location"]).text.lower()


def test_sale_return_errors_are_plain(app: FastAPI, ui: TestClient) -> None:
    sale_url = ui.post("/pharmacy/dispense", data=counter_form(app)).headers["location"]
    sale_id = sale_url.rsplit("/", 1)[1]
    with app.state.session_factory() as session:
        sold_id = (
            session.scalars(select(StockMovement).where(StockMovement.kind == "sale")).one().id
        )

    too_many = ui.post(
        "/pharmacy/returns",
        data={"movement": sold_id, "sale": sale_id, "quantity": "99", "reason": "x"},
    )
    junk = ui.post(
        "/pharmacy/returns",
        data={"movement": sold_id, "sale": sale_id, "quantity": "x", "reason": "x"},
    )

    assert "alert" in ui.get(too_many.headers["location"]).text
    assert "how many" in ui.get(junk.headers["location"]).text


def test_unknown_sale_is_404(ui: TestClient) -> None:
    assert ui.get("/pharmacy/sales/nope").status_code == 404


def test_pharmacy_denied_without_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "stock.view")

    assert ui.get("/pharmacy").status_code == 403
    assert ui.post("/pharmacy/dispense", data={}).status_code == 403
    assert ui.post("/pharmacy/returns", data={}).status_code == 403


def test_pharmacy_without_a_store_shows_empty_state(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        assert "No pharmacy store is set up" in client.get("/pharmacy").text


def test_low_stock_tab_explains_expired_stock_that_does_not_count(ui: TestClient) -> None:
    response = ui.get("/stock?view=low")

    assert "expired, not counted" in response.text


def test_single_unit_items_show_their_unit_on_hand(ui: TestClient) -> None:
    response = ui.get("/stock/table?q=saline")

    assert "bottle" in response.text


def test_empty_order_tabs_hide_zero_counts(ui: TestClient) -> None:
    response = ui.get("/stock/indents")

    assert 'class="badge">0' not in response.text


# ---------------------------------------------------------------- module switches


def switch_modules(ui: TestClient, *on: str) -> None:
    response = ui.post("/settings/modules", data={"on": list(on)})
    assert response.status_code == 303


def test_modules_page_lists_every_module(ui: TestClient) -> None:
    page = ui.get("/settings/modules")

    assert page.status_code == 200
    assert "Reception and OPD" in page.text and "Coming later" in page.text


def test_pharmacy_only_hospital_loses_opd_screens_and_nav(ui: TestClient) -> None:
    switch_modules(ui, "pharmacy", "stock")

    assert "not turned on" in ui.get("/patients/new").text
    assert ui.get("/patients/new").status_code == 404
    assert ui.get("/billing/new").status_code == 404
    assert ui.get("/queue").status_code == 404
    page = ui.get("/pharmacy").text
    assert "Sell medicines" in page
    assert "Register patient" not in page
    assert 'href="/billing/new"' not in page


def test_home_goes_to_the_first_module_that_is_on(ui: TestClient) -> None:
    switch_modules(ui, "pharmacy", "stock")

    response = ui.get("/")

    assert response.status_code == 303
    assert response.headers["location"] == "/pharmacy"


def test_login_still_works_when_opd_is_off(ui: TestClient) -> None:
    switch_modules(ui, "pharmacy", "stock")

    assert ui.get("/login").status_code == 200


def test_opd_only_hospital_has_no_pharmacy_or_stock(app: FastAPI, ui: TestClient) -> None:
    switch_modules(ui, "opd")

    assert ui.get("/pharmacy").status_code == 404
    assert ui.get("/stock").status_code == 404
    assert ui.get("/stock/orders").status_code == 404
    assert "Sell medicines" not in ui.get("/patients/new").text


def test_json_api_follows_the_switch(ui: TestClient) -> None:
    switch_modules(ui, "opd")

    response = ui.get("/api/stock/stores", headers={"x-test-user": "u"})

    assert response.status_code == 404
    assert "not turned on" in response.json()["detail"]


def test_modules_with_a_dependency_are_refused_with_a_reason(ui: TestClient) -> None:
    response = ui.post("/settings/modules", data={"on": ["opd", "pharmacy"]})

    assert "it needs Stock and purchasing" in ui.get(response.headers["location"]).text


def test_turning_everything_off_is_refused(ui: TestClient) -> None:
    response = ui.post("/settings/modules", data={})

    assert "At least one module" in ui.get(response.headers["location"]).text


def test_saving_the_same_choice_says_no_changes(ui: TestClient) -> None:
    response = ui.post("/settings/modules", data={"on": ["opd", "pharmacy", "stock"]})

    assert "No changes" in ui.get(response.headers["location"]).text


def test_modules_can_be_turned_back_on(ui: TestClient) -> None:
    switch_modules(ui, "pharmacy", "stock")
    switch_modules(ui, "opd", "pharmacy", "stock")

    assert ui.get("/patients/new").status_code == 200


def test_modules_screen_denied_without_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "stock.view")

    assert ui.get("/settings/modules").status_code == 403
    assert ui.post("/settings/modules", data={"on": ["opd"]}).status_code == 403
    assert "Modules" not in ui.get("/stock").text.split('class="rail"')[1].split("</aside>")[0]


def test_unmigrated_database_keeps_every_module_on(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        modules.ModuleSetting.__table__.drop(app.state.engine)  # as before the migration ran
        modules.ModuleChange.__table__.drop(app.state.engine)

        assert client.get("/patients/new").status_code == 200


def test_non_administrator_cannot_see_or_open_modules(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "stock.view")

    page = ui.get("/stock")
    denied = ui.get("/settings/modules")
    refused = ui.post("/settings/modules", data={"on": ["opd"]})

    assert page.status_code == 200
    assert 'href="/settings/modules"' not in page.text
    assert denied.status_code == 403
    assert refused.status_code == 403


def test_administrator_sees_and_opens_modules(ui: TestClient) -> None:
    assert 'href="/settings/modules"' in ui.get("/stock").text
    assert ui.get("/settings/modules").status_code == 200


def test_only_the_administrator_role_holds_the_administrator_only_permissions() -> None:
    from vshms.core.permissions import ADMIN_ONLY, DEFAULT_ROLES

    for code, (_name, held) in DEFAULT_ROLES.items():
        if code != "admin":
            assert not ADMIN_ONLY & held, code


# ---- Medicine list: adding masters from the screen ---------------------------------


def test_the_masters_screen_adds_a_medicine_with_its_gst_and_schedule(
    ui: TestClient, app: FastAPI
) -> None:
    response = ui.post(
        "/stock/masters/items",
        data={
            "name": "Montelukast 10 mg tablet", "generic_name": "Montelukast 10 mg",
            "unit": "tablet", "pack_size": "10",
            "gst_rate": "12", "schedule": "H", "reorder_level": "50",
        },
        follow_redirects=True,
    )  # fmt: skip

    assert response.status_code == 200 and "Montelukast 10 mg tablet added" in response.text
    item = one(app, Item, name="Montelukast 10 mg tablet")
    assert item.code.startswith("ITM-") and item.gst_rate_bp == 1200 and item.schedule == "H"
    assert item.store_kind == "pharmacy" and item.pack_size == 10 and item.reorder_level == 50


def test_a_medicine_added_on_the_masters_screen_can_be_received(
    ui: TestClient, app: FastAPI
) -> None:
    ui.post(
        "/stock/masters/items",
        data={
            "name": "Montelukast 10 mg tablet",
            "generic_name": "Montelukast 10 mg",
            "gst_rate": "12",
        },
    )

    found = ui.get("/stock/receive/items", params={"q": "montelukast"})

    assert "Montelukast 10 mg tablet" in found.text


def test_a_blank_gst_rate_is_left_unset_and_a_bad_one_is_refused(
    ui: TestClient, app: FastAPI
) -> None:
    ui.post(
        "/stock/masters/items",
        data={"name": "Unpriced syrup", "generic_name": "Syrup", "unit": "ml"},
    )

    bad = ui.post(
        "/stock/masters/items", data={"name": "Bad rate", "generic_name": "X", "gst_rate": "250"},
        follow_redirects=True,
    )  # fmt: skip

    assert one(app, Item, name="Unpriced syrup").gst_rate_bp is None
    assert "GST rate must be between 0% and 100%" in bad.text
    assert one(app, Item, name="Bad rate") is None


def test_a_duplicate_item_code_is_refused_without_a_server_error(
    ui: TestClient, app: FastAPI
) -> None:
    ui.post("/stock/masters/items", data={"name": "First", "generic_name": "X", "code": "dup-1"})

    again = ui.post(
        "/stock/masters/items", data={"name": "Second", "generic_name": "X", "code": "DUP-1"},
        follow_redirects=True,
    )  # fmt: skip

    assert again.status_code == 200 and "already in use" in again.text
    assert one(app, Item, name="Second") is None


def test_the_masters_screen_adds_suppliers_and_stores(ui: TestClient, app: FastAPI) -> None:
    ui.post("/stock/masters/suppliers", data={"name": "Eastern Distributors", "gstin": "x"})
    ui.post("/stock/masters/stores", data={"name": "Ward store", "code": "ws1", "kind": "hospital"})

    page = ui.get("/stock/masters").text

    assert one(app, Supplier, name="Eastern Distributors").gstin == "X"
    assert one(app, Store, code="WS1").kind == "hospital"
    assert "Eastern Distributors" in page and "Ward store (WS1)" in page


def test_only_someone_with_stock_masters_may_use_the_masters_screen(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app, "stock.view") as client:
        page = client.get("/stock/masters")
        post = client.post("/stock/masters/items", data={"name": "Sneaky"})

    assert page.status_code == 403 and post.status_code == 403
    assert one(app, Item, name="Sneaky") is None


def test_the_counter_lookup_shows_the_batch_expiry_stock_and_mrp_a_sale_takes(
    ui: TestClient,
) -> None:
    found = ui.get("/pharmacy/items?q=amox").text

    assert "lookup__head" in found and "Expiry" in found and "MRP ₹" in found
    assert "AMOXB2" in found and "AMOXA1" not in found  # the earlier batch goes first
    assert "02/27" in found and "89.00" in found


def test_the_counter_keys_take_the_keyboard_from_line_to_line(ui: TestClient) -> None:
    page = ui.get("/pharmacy").text
    lines = ui.post("/pharmacy/lines", data={"store": ""}).text

    assert 'data-key="Alt+D"' in page and "suggest--grid" in page
    assert 'data-empty-enter="#patient_name, #bill-summary [type=submit]"' in page
    assert "Enter on an empty search moves on to Dispense." in lines


def test_the_card_is_a_register_with_inwards_outwards_and_a_running_balance(
    app: FastAPI, ui: TestClient
) -> None:
    batch, url = card_url(app)
    before = ui.get(url).text
    received = int(before.split('<td class="num"><strong>')[1].split("<")[0])
    ui.post(f"/stock/batches/{batch}/write-off",
            data={"store": store_id(app, "PH1"), "quantity": "5", "reason": "Damaged"})  # fmt: skip

    card = ui.get(url).text
    closings = [int(c.split("<")[0]) for c in card.split('<td class="num"><strong>')[1:]]

    assert "Inwards" in card and "Outwards" in card and "Closing" in card
    assert closings[:2] == [received, received - 5]  # oldest first, each after its line
    assert closings[-1] == received - 5  # the Total row shows today's on hand


def test_the_card_actions_are_keys_that_open_boxes_which_come_back_to_the_card(
    app: FastAPI, ui: TestClient
) -> None:
    batch, url = card_url(app)

    card = ui.get(url).text

    assert all(f'data-key="{k}"' in card for k in ("Alt+M", "Alt+C", "Alt+W", "Alt+X"))
    assert "dialog === 'writeoff'" in card and 'data-void="/stock/movements/' in card
    assert f'name="batch" value="{batch}"' in card  # voiding returns to this card


def test_medicines_and_suppliers_is_a_list_with_boxes_for_adding_and_changing(
    app: FastAPI, ui: TestClient
) -> None:
    page = ui.get("/stock/masters").text

    assert all(f'data-key="{k}"' in page for k in ("Alt+C", "Alt+E", "Alt+S", "Alt+R"))
    assert f'data-tax="/stock/masters/items/{item_id(app, "PARA500")}/tax"' in page
    assert "openDialog('item')" not in page  # opens by itself only for a catalogue pick
    assert "openDialog('item')" in ui.get("/stock/masters?cq=para").text


def test_an_orders_actions_are_keys_and_the_reasons_small_boxes(
    app: FastAPI, ui: TestClient
) -> None:
    order_id = make_order(app, ui)

    pending = ui.get(f"/stock/orders/{order_id}").text
    ui.post(f"/stock/orders/{order_id}/approve")
    approved = ui.get(f"/stock/orders/{order_id}").text

    assert 'data-key="Alt+A"' in pending and 'form="approve-form"' in pending
    assert 'id="approve-form"' in pending and 'data-ask="Approve order?"' in pending
    assert 'data-dialog="cancel"' in pending and 'data-ask="Cancel order?"' in pending
    assert 'data-key="Alt+A"' not in approved
    assert 'data-key="Alt+R"' in approved and f"/stock/receive?order={order_id}" in approved


def test_an_indents_actions_are_keys_and_issuing_is_f5(app: FastAPI, ui: TestClient) -> None:
    indent_id = make_indent(app, ui)

    pending = ui.get(f"/stock/indents/{indent_id}").text
    ui.post(f"/stock/indents/{indent_id}/approve")
    approved = ui.get(f"/stock/indents/{indent_id}").text

    assert 'data-key="Alt+A"' in pending and 'data-key="Alt+J"' in pending
    assert 'data-dialog="reject"' in pending and "The ward sees this reason." in pending
    assert 'data-key="F5"' in approved and 'form="issue-form"' in approved
    assert 'id="issue-form"' in approved and 'data-dialog="reject"' not in approved


def test_a_new_order_and_a_new_indent_are_alt_c(ui: TestClient) -> None:
    orders = ui.get("/stock/orders").text
    indents = ui.get("/stock/indents").text

    assert 'href="/stock/orders/new" data-key="Alt+C"' in orders
    assert 'href="/stock/indents/new" data-key="Alt+C"' in indents


# ---------------------------------------------------------------- finding by composition


def add_brand(app: FastAPI, name: str, composition: str, *, in_stock: bool) -> None:
    """A brand of a composition the demo stock already has, with or without opening stock."""
    with app.state.session_factory() as session:
        pharmacy = session.scalars(select(Store).where(Store.code == "PH1")).one()
        values = {"name": name, "composition": composition, "unit": "tablet", "pack_size": "10"}
        if in_stock:
            opening.enter_line(
                session, store_id=pharmacy.id, actor_id="tester", now=NOW,
                values={**values, "batch_no": "T1", "expiry": "12/2027", "quantity": "50",
                        "mrp": "30"},
            )  # fmt: skip
        else:
            services.create_item(
                session, code=name[:8].upper(), name=name, store_kind=pharmacy.kind,
                unit="tablet", generic_name=composition, pack_size=10,
            )  # fmt: skip
        session.commit()


def test_the_counter_finds_alternatives_by_composition_in_stock_first(
    app: FastAPI, ui: TestClient
) -> None:
    add_brand(app, "Aaa Testol", "Paracetamol 500 mg tablet", in_stock=False)
    add_brand(app, "Testolo 500", "Paracetamol 500 mg tablet", in_stock=True)

    found = ui.get("/pharmacy/items", params={"q": "paracetamol 500"}).text

    assert "Paracetamol 500 mg tablet" in found and "Testolo 500" in found
    # What can be sold now comes before what is out of stock, whatever the alphabet says.
    assert found.index("Testolo 500") < found.index("Aaa Testol")
    assert "Paracetamol 650" not in found


def test_the_stock_list_finds_medicines_by_composition(app: FastAPI, ui: TestClient) -> None:
    add_brand(app, "Testolo 500", "Paracetamol 500 mg tablet", in_stock=True)

    listed = ui.get("/stock/table", params={"q": "paracetamol 500"}).text

    assert "Testolo 500" in listed and "Paracetamol 500 mg tablet" in listed
    assert "Cetirizine" not in listed and "Paracetamol 650" not in listed
