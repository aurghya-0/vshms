"""The stock and pharmacy JSON API: sign-in, permissions, and the main flows end to end."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from vshms.core.permissions import Principal
from vshms.db import Base

# 4 Dec 2026, 16:00 IST (10:30 UTC): financial year 26-27.
FIXED_NOW = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)

ALL_PERMISSIONS = {
    "stock.view", "stock.masters", "stock.receive", "stock.issue", "stock.adjust", "stock.void",
    "purchasing.order", "purchasing.approve", "indent.request", "indent.approve", "indent.issue",
    "pharmacy.dispense", "pharmacy.return", "pharmacy.dispense_scheduled",
}  # fmt: skip


def _authenticate(request: Request) -> Principal | None:
    """Test sign-in: ``X-Test-User`` names the user, ``X-Test-Perms`` lists permission codes."""
    user = request.headers.get("x-test-user")
    if not user:
        return None
    perms = request.headers.get("x-test-perms", "")
    return Principal(user, frozenset(p for p in perms.split(",") if p))


@pytest.fixture
def api(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.authenticate = _authenticate
    app.state.clock = lambda: FIXED_NOW
    with TestClient(app) as client:
        yield client


def as_user(*permissions: str, user: str = "user-1") -> dict[str, str]:
    return {"x-test-user": user, "x-test-perms": ",".join(permissions)}


ADMIN = as_user(*sorted(ALL_PERMISSIONS))


def _post(api: TestClient, path: str, body: dict, headers: dict | None = None):  # type: ignore[no-untyped-def,type-arg]
    return api.post(path, json=body, headers=headers or ADMIN)


@pytest.fixture
def world(api: TestClient) -> dict[str, str]:
    """A pharmacy, a general store, a supplier and a few items, all made through the API."""
    ids: dict[str, str] = {}
    ids["ph"] = _post(
        api, "/api/stock/stores", {"code": "PH1", "name": "Pharmacy", "kind": "pharmacy"}
    ).json()["id"]
    ids["hs"] = _post(
        api, "/api/stock/stores", {"code": "HS1", "name": "General", "kind": "hospital"}
    ).json()["id"]
    ids["sup"] = _post(api, "/api/stock/suppliers", {"name": "Test Distributors"}).json()["id"]
    medicine = {"code": "PARA500", "name": "Paracetamol 500", "store_kind": "pharmacy",
                "generic_name": "Paracetamol 500 mg", "unit": "tablet", "pack_size": 10,
                "gst_rate_bp": 1200}  # fmt: skip
    ids["para"] = _post(api, "/api/stock/items", medicine).json()["id"]
    h1 = {
        **medicine,
        "code": "H1DRUG",
        "name": "Test H1 drug",
        "schedule": "H1",
        "generic_name": "Test H1 generic",
    }
    ids["h1"] = _post(api, "/api/stock/items", h1).json()["id"]
    glove = {"code": "GLOVE", "name": "Gloves", "store_kind": "hospital", "unit": "pair"}
    ids["glove"] = _post(api, "/api/stock/items", glove).json()["id"]
    return ids


def _receive(api: TestClient, world: dict[str, str], item: str, store: str, qty: int, **extra):  # type: ignore[no-untyped-def]
    body = {
        "store_id": world[store], "supplier_id": world["sup"], "supplier_invoice_no": "INV-1",
        "supplier_invoice_date": "2026-12-03",
        "lines": [{"item_id": world[item], "batch_no": "B1", "expiry": "2028-01-31",
                   "quantity": qty, "mrp_paise": 3000, "purchase_rate_paise": 2000}],
        **extra,
    }  # fmt: skip
    return _post(api, "/api/stock/grns", body)


# ---------------------------------------------------------------- sign-in and permissions

ROUTES = [  # (method, path, permission it needs)
    ("get", "/api/stock/stores", "stock.view"),
    ("post", "/api/stock/stores", "stock.masters"),
    ("get", "/api/stock/suppliers", "stock.view"),
    ("post", "/api/stock/suppliers", "stock.masters"),
    ("get", "/api/stock/items", "stock.view"),
    ("post", "/api/stock/items", "stock.masters"),
    ("get", "/api/stock/stores/x/stock", "stock.view"),
    ("get", "/api/stock/stores/x/near-expiry", "stock.view"),
    ("get", "/api/stock/stores/x/expired", "stock.view"),
    ("get", "/api/stock/stores/x/reorder", "stock.view"),
    ("get", "/api/stock/stores/x/reorder-suggestions", "stock.view"),
    ("get", "/api/stock/stores/x/valuation", "stock.view"),
    ("get", "/api/stock/stores/x/movements", "stock.view"),
    ("post", "/api/stock/grns", "stock.receive"),
    ("post", "/api/stock/issues", "stock.issue"),
    ("post", "/api/stock/returns/supplier", "stock.issue"),
    ("post", "/api/stock/returns/ward", "stock.issue"),
    ("post", "/api/stock/transfers", "stock.issue"),
    ("post", "/api/stock/adjustments", "stock.adjust"),
    ("post", "/api/stock/write-offs", "stock.adjust"),
    ("post", "/api/stock/movements/x/void", "stock.void"),
    ("post", "/api/stock/purchase-orders", "purchasing.order"),
    ("get", "/api/stock/purchase-orders/x", "stock.view"),
    ("post", "/api/stock/purchase-orders/x/approve", "purchasing.approve"),
    ("post", "/api/stock/purchase-orders/x/cancel", "purchasing.order"),
    ("post", "/api/stock/purchase-orders/x/close", "purchasing.order"),
    ("post", "/api/stock/indents", "indent.request"),
    ("get", "/api/stock/indents/x", "stock.view"),
    ("post", "/api/stock/indents/x/approve", "indent.approve"),
    ("post", "/api/stock/indents/x/reject", "indent.approve"),
    ("post", "/api/stock/indents/x/cancel", "indent.request"),
    ("post", "/api/stock/indents/x/close", "indent.approve"),
    ("post", "/api/stock/indents/x/issue", "indent.issue"),
    ("post", "/api/pharmacy/dispense", "pharmacy.dispense"),
    ("post", "/api/pharmacy/returns", "pharmacy.return"),
]


@pytest.mark.parametrize(("method", "path", "permission"), ROUTES)
def test_every_route_needs_sign_in(
    api: TestClient, method: str, path: str, permission: str
) -> None:
    response = api.request(method, path)

    assert response.status_code == 401


@pytest.mark.parametrize(("method", "path", "permission"), ROUTES)
def test_every_route_is_denied_to_a_user_without_its_permission(
    api: TestClient, method: str, path: str, permission: str
) -> None:
    others = sorted(ALL_PERMISSIONS - {permission})

    response = api.request(method, path, headers=as_user(*others), json={})

    assert response.status_code == 403


@pytest.mark.parametrize(("method", "path", "permission"), ROUTES)
def test_every_route_lets_in_a_user_with_its_permission(
    api: TestClient, method: str, path: str, permission: str
) -> None:
    response = api.request(method, path, headers=as_user(permission), json={})

    assert response.status_code not in {401, 403}


def test_the_default_app_has_no_authenticator_so_everything_is_closed(app: FastAPI) -> None:
    with TestClient(app) as client:
        assert client.get("/api/stock/stores").status_code == 401


# ---------------------------------------------------------------- masters and reads


def test_masters_can_be_created_and_listed(api: TestClient, world: dict[str, str]) -> None:
    stores = api.get("/api/stock/stores", headers=ADMIN).json()
    items = api.get("/api/stock/items", params={"q": "paracet"}, headers=ADMIN).json()
    medicines = api.get("/api/stock/items", params={"store_kind": "pharmacy"}, headers=ADMIN).json()

    assert [s["code"] for s in stores] == ["HS1", "PH1"]
    assert [i["code"] for i in items] == ["PARA500"]
    assert {i["code"] for i in medicines} == {"PARA500", "H1DRUG"}
    assert api.get("/api/stock/suppliers", headers=ADMIN).json()[0]["name"] == "Test Distributors"


def test_a_bad_master_is_refused_with_a_clear_message(api: TestClient) -> None:
    response = _post(
        api, "/api/stock/items",
        {"code": "X", "name": "Morphine", "store_kind": "hospital", "schedule": "NDPS"},
    )  # fmt: skip

    assert response.status_code == 422
    assert "pharmacy" in str(response.json())


def test_goods_receipt_numbers_use_the_device_code_and_financial_year(
    api: TestClient, world: dict[str, str]
) -> None:
    response = _receive(api, world, "para", "ph", 100)

    assert response.status_code == 201
    assert response.json()["number"] == "G1/26-27/00001"
    stock = api.get(f"/api/stock/stores/{world['ph']}/stock", headers=ADMIN).json()
    assert [(b["batch_no"], b["on_hand"]) for b in stock] == [("B1", 100)]


def test_stock_reports_near_expiry_reorder_valuation_and_history(
    api: TestClient, world: dict[str, str]
) -> None:
    _receive(api, world, "para", "ph", 100)
    store = world["ph"]

    near = api.get(f"/api/stock/stores/{store}/near-expiry", params={"days": 730}, headers=ADMIN)
    expired = api.get(f"/api/stock/stores/{store}/expired", headers=ADMIN)
    value = api.get(f"/api/stock/stores/{store}/valuation", headers=ADMIN)
    history = api.get(f"/api/stock/stores/{store}/movements", headers=ADMIN)

    assert len(near.json()) == 1
    assert expired.json() == []
    assert value.json() == {"value_paise": 20000}  # 10 strips at 20.00
    assert [m["kind"] for m in history.json()] == ["receipt"]


# ---------------------------------------------------------------- ledger actions and errors


def test_issue_then_void_and_error_mapping(api: TestClient, world: dict[str, str]) -> None:
    _receive(api, world, "glove", "hs", 10)

    issued = _post(api, "/api/stock/issues",
                   {"store_id": world["hs"], "item_id": world["glove"], "quantity": 4,
                    "department": "Ward 2"})  # fmt: skip
    too_many = _post(api, "/api/stock/issues",
                     {"store_id": world["hs"], "item_id": world["glove"], "quantity": 7,
                      "department": "Ward 2"})  # fmt: skip
    voided = _post(api, f"/api/stock/movements/{issued.json()[0]['movement_id']}/void",
                   {"reason": "wrong ward"})  # fmt: skip

    assert issued.status_code == 200
    assert too_many.status_code == 409  # not enough stock
    assert voided.status_code == 201 and voided.json()["kind"] == "void"
    stock = api.get(f"/api/stock/stores/{world['hs']}/stock", headers=ADMIN).json()
    assert stock[0]["on_hand"] == 10


def test_a_refused_request_leaves_no_trace(api: TestClient, world: dict[str, str]) -> None:
    _receive(api, world, "glove", "hs", 3)

    refused = _post(api, "/api/stock/issues",
                    {"store_id": world["hs"], "item_id": world["glove"], "quantity": 5,
                     "department": "Ward 2"})  # fmt: skip

    assert refused.status_code == 409
    history = api.get(f"/api/stock/stores/{world['hs']}/movements", headers=ADMIN).json()
    assert [m["kind"] for m in history] == ["receipt"]


def test_validation_errors_are_422_before_anything_runs(
    api: TestClient, world: dict[str, str]
) -> None:
    response = _post(api, "/api/stock/issues",
                     {"store_id": world["hs"], "item_id": world["glove"], "quantity": 0,
                      "department": "Ward 2"})  # fmt: skip

    assert response.status_code == 422


def test_stocktake_write_off_transfer_and_returns(api: TestClient, world: dict[str, str]) -> None:
    _receive(api, world, "para", "ph", 50)
    batch = api.get(f"/api/stock/stores/{world['ph']}/stock", headers=ADMIN).json()[0]["batch_id"]
    second = _post(
        api, "/api/stock/stores", {"code": "PH2", "name": "Ward", "kind": "pharmacy"}
    ).json()["id"]

    same = _post(
        api,
        "/api/stock/adjustments",
        {"store_id": world["ph"], "batch_id": batch, "counted": 50, "reason": "count"},
    )
    short = _post(
        api,
        "/api/stock/adjustments",
        {"store_id": world["ph"], "batch_id": batch, "counted": 48, "reason": "count"},
    )
    written = _post(
        api,
        "/api/stock/write-offs",
        {"store_id": world["ph"], "batch_id": batch, "quantity": 3, "reason": "broken"},
    )
    moved = _post(
        api,
        "/api/stock/transfers",
        {"from_store_id": world["ph"], "to_store_id": second, "batch_id": batch, "quantity": 5},
    )
    back = _post(
        api,
        "/api/stock/returns/ward",
        {"store_id": second, "batch_id": batch, "quantity": 1, "reason": "unused"},
    )
    to_supplier = _post(
        api,
        "/api/stock/returns/supplier",
        {
            "store_id": world["ph"],
            "item_id": world["para"],
            "supplier_id": world["sup"],
            "quantity": 2,
            "reason": "damaged",
        },
    )

    assert same.json() is None
    assert short.json()["quantity"] == -2
    assert written.status_code == 201
    assert moved.status_code == 201 and set(moved.json()) == {"out_movement_id", "in_movement_id"}
    assert back.status_code == 201
    assert to_supplier.status_code == 200
    ph = api.get(f"/api/stock/stores/{world['ph']}/stock", headers=ADMIN).json()
    assert ph[0]["on_hand"] == 50 - 2 - 3 - 5 - 2


# ---------------------------------------------------------------- purchase orders and indents


def test_purchase_order_flow_from_raising_to_receiving_and_closing(
    api: TestClient, world: dict[str, str]
) -> None:
    raised = _post(api, "/api/stock/purchase-orders",
                   {"store_id": world["ph"], "supplier_id": world["sup"],
                    "lines": [
                        {"item_id": world["para"], "quantity": 100, "rate_paise": 2000}
                    ]})  # fmt: skip
    order = raised.json()
    assert (raised.status_code, order["number"], order["status"]) == (
        201,
        "P1/26-27/00001",
        "pending_approval",
    )

    early = _receive(api, world, "para", "ph", 10, purchase_order_id=order["id"])
    approved = _post(api, f"/api/stock/purchase-orders/{order['id']}/approve", {})
    part = _receive(api, world, "para", "ph", 60, purchase_order_id=order["id"])
    detail = api.get(f"/api/stock/purchase-orders/{order['id']}", headers=ADMIN).json()
    over = _receive(api, world, "para", "ph", 50, purchase_order_id=order["id"])
    closed = _post(
        api, f"/api/stock/purchase-orders/{order['id']}/close", {"reason": "supplier cannot supply"}
    )

    assert early.status_code == 422
    assert approved.json()["status"] == "approved"
    assert part.status_code == 201 and part.json()["purchase_order_id"] == order["id"]
    assert (detail["status"], detail["lines"][0]["done"], detail["lines"][0]["pending"]) == (
        "part_received",
        60,
        40,
    )
    assert over.status_code == 422
    assert closed.json()["status"] == "closed"


def test_cancelling_an_order_and_an_unknown_order(api: TestClient, world: dict[str, str]) -> None:
    order = _post(api, "/api/stock/purchase-orders",
                  {"store_id": world["ph"], "supplier_id": world["sup"],
                   "lines": [{"item_id": world["para"], "quantity": 5}]}).json()  # fmt: skip

    cancelled = _post(
        api, f"/api/stock/purchase-orders/{order['id']}/cancel", {"reason": "not needed"}
    )

    assert cancelled.json()["status"] == "cancelled"
    assert api.get("/api/stock/purchase-orders/nope", headers=ADMIN).status_code == 404
    assert _post(api, "/api/stock/purchase-orders/nope/approve", {}).status_code == 404


def test_reorder_suggestions_account_for_open_orders(
    api: TestClient, world: dict[str, str]
) -> None:
    low = _post(
        api,
        "/api/stock/items",
        {
            "code": "LOW",
            "name": "Low item",
            "store_kind": "pharmacy",
            "reorder_level": 100,
            "generic_name": "Low generic",
        },
    ).json()
    order = _post(
        api,
        "/api/stock/purchase-orders",
        {
            "store_id": world["ph"],
            "supplier_id": world["sup"],
            "lines": [{"item_id": low["id"], "quantity": 30}],
        },
    ).json()
    _post(api, f"/api/stock/purchase-orders/{order['id']}/approve", {})

    rows = api.get(f"/api/stock/stores/{world['ph']}/reorder-suggestions", headers=ADMIN).json()

    assert [(r["item_name"], r["on_order"], r["suggested_quantity"]) for r in rows] == [
        ("Low item", 30, 70)
    ]


def test_indent_flow_request_approve_issue(api: TestClient, world: dict[str, str]) -> None:
    _receive(api, world, "glove", "hs", 100)
    request_body = {"store_id": world["hs"], "department": "Ward 2",
                    "lines": [{"item_id": world["glove"], "quantity": 40}]}  # fmt: skip
    raised = _post(api, "/api/stock/indents", request_body).json()
    early = _post(
        api, f"/api/stock/indents/{raised['id']}/issue", {"quantities": {world["glove"]: 5}}
    )

    approved = _post(api, f"/api/stock/indents/{raised['id']}/approve", {})
    part = _post(
        api, f"/api/stock/indents/{raised['id']}/issue", {"quantities": {world["glove"]: 15}}
    )
    too_much = _post(
        api, f"/api/stock/indents/{raised['id']}/issue", {"quantities": {world["glove"]: 30}}
    )
    detail = api.get(f"/api/stock/indents/{raised['id']}", headers=ADMIN).json()
    closed = _post(api, f"/api/stock/indents/{raised['id']}/close", {"reason": "ward discharged"})

    assert raised["number"] == "I1/26-27/00001"
    assert early.status_code == 422
    assert approved.json()["status"] == "approved"
    assert part.json()["issued"][world["glove"]][0]["quantity"] == 15
    assert too_much.status_code == 422
    assert (detail["status"], detail["lines"][0]["pending"]) == ("part_issued", 25)
    assert closed.json()["status"] == "closed"


def test_indent_can_be_rejected_or_cancelled_and_unknown_is_404(
    api: TestClient, world: dict[str, str]
) -> None:
    body = {
        "store_id": world["hs"],
        "department": "OT",
        "lines": [{"item_id": world["glove"], "quantity": 4}],
    }
    one = _post(api, "/api/stock/indents", body).json()
    two = _post(api, "/api/stock/indents", body).json()

    rejected = _post(api, f"/api/stock/indents/{one['id']}/reject", {"reason": "over budget"})
    cancelled = _post(api, f"/api/stock/indents/{two['id']}/cancel", {"reason": "not needed"})

    assert rejected.json()["status"] == "rejected"
    assert cancelled.json()["status"] == "cancelled"
    assert api.get("/api/stock/indents/nope", headers=ADMIN).status_code == 404
    assert _post(api, "/api/stock/indents/nope/approve", {}).status_code == 404


# ---------------------------------------------------------------- pharmacy


def test_over_the_counter_sale_and_return(api: TestClient, world: dict[str, str]) -> None:
    _receive(api, world, "para", "ph", 100)

    sale = _post(api, "/api/pharmacy/dispense",
                 {"store_id": world["ph"],
                  "lines": [{"item_id": world["para"], "quantity": 5}]})  # fmt: skip
    back = _post(api, "/api/pharmacy/returns",
                 {"sale_movement_id": sale.json()["lines"][0]["movement_id"], "quantity": 2,
                  "reason": "bought too many"})  # fmt: skip

    assert sale.status_code == 201
    assert sale.json()["total_paise"] == 1500  # 5 of a 10-tablet strip at 30.00
    assert sale.json()["lines"][0]["gst_rate_bp"] == 1200
    assert back.status_code == 201 and back.json()["kind"] == "return_in"


def test_scheduled_drug_needs_prescription_details_over_the_api(
    api: TestClient, world: dict[str, str]
) -> None:
    _receive(api, world, "h1", "ph", 100)
    line = {"item_id": world["h1"], "quantity": 2}

    without = _post(api, "/api/pharmacy/dispense", {"store_id": world["ph"], "lines": [line]})
    with_rx = _post(api, "/api/pharmacy/dispense", {
        "store_id": world["ph"], "lines": [line],
        "patient": {"patient_id": "pt-1", "name": "Test Patient"},
        "prescriber": {"name": "Dr Test", "registration_no": "REG/1"},
        "prescription_ref": "RX-1",
    })  # fmt: skip

    assert without.status_code == 422
    assert with_rx.status_code == 201


def test_selling_more_than_in_stock_is_a_409(api: TestClient, world: dict[str, str]) -> None:
    _receive(api, world, "para", "ph", 3)

    response = _post(api, "/api/pharmacy/dispense",
                     {"store_id": world["ph"],
                      "lines": [{"item_id": world["para"], "quantity": 4}]})  # fmt: skip

    assert response.status_code == 409
