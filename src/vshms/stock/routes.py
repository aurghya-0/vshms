"""JSON API for stock: masters, goods receipt, the movement ledger, purchase orders, indents.

Routes stay thin: validate, call a service, commit, return. Every route needs a permission; with
no authenticator installed (until task B3) every one answers 401.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from vshms.api.deps import AppSettings, DbSession, Now, Today, require_module
from vshms.core.permissions import Principal, require
from vshms.stock import indents, purchasing, queries, services
from vshms.stock import schemas as s
from vshms.stock.models import Indent, PurchaseOrder, StoreKind

router = APIRouter(
    prefix="/api/stock", tags=["stock"], dependencies=[Depends(require_module("stock"))]
)

View = Annotated[Principal, Depends(require("stock.view"))]
Masters = Annotated[Principal, Depends(require("stock.masters"))]
Receive = Annotated[Principal, Depends(require("stock.receive"))]
IssueP = Annotated[Principal, Depends(require("stock.issue"))]
Adjust = Annotated[Principal, Depends(require("stock.adjust"))]
Void = Annotated[Principal, Depends(require("stock.void"))]
Order = Annotated[Principal, Depends(require("purchasing.order"))]
Approve = Annotated[Principal, Depends(require("purchasing.approve"))]
IndentRequest = Annotated[Principal, Depends(require("indent.request"))]
IndentApprove = Annotated[Principal, Depends(require("indent.approve"))]
IndentIssue = Annotated[Principal, Depends(require("indent.issue"))]


# ---------------------------------------------------------------- masters


@router.get("/stores", response_model=list[s.StoreOut])
def list_stores(_: View, db: DbSession) -> list[s.StoreOut]:
    return [s.StoreOut.model_validate(x) for x in services.list_stores(db)]


@router.post("/stores", response_model=s.StoreOut, status_code=status.HTTP_201_CREATED)
def create_store(body: s.StoreIn, _: Masters, db: DbSession) -> s.StoreOut:
    store = services.create_store(db, code=body.code, name=body.name, kind=body.kind)
    db.commit()
    return s.StoreOut.model_validate(store)


@router.get("/suppliers", response_model=list[s.SupplierOut])
def list_suppliers(_: View, db: DbSession) -> list[s.SupplierOut]:
    return [s.SupplierOut.model_validate(x) for x in services.list_suppliers(db)]


@router.post("/suppliers", response_model=s.SupplierOut, status_code=status.HTTP_201_CREATED)
def create_supplier(body: s.SupplierIn, _: Masters, db: DbSession) -> s.SupplierOut:
    supplier = services.create_supplier(db, **body.model_dump())
    db.commit()
    return s.SupplierOut.model_validate(supplier)


@router.get("/items", response_model=list[s.ItemOut])
def search_items(
    _: View,
    db: DbSession,
    q: str = "",
    store_kind: StoreKind | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[s.ItemOut]:
    found = services.search_items(db, text=q, store_kind=store_kind, limit=limit)
    return [s.ItemOut.model_validate(x) for x in found]


@router.post("/items", response_model=s.ItemOut, status_code=status.HTTP_201_CREATED)
def create_item(body: s.ItemIn, _: Masters, db: DbSession) -> s.ItemOut:
    item = services.create_item(db, **body.model_dump())
    db.commit()
    return s.ItemOut.model_validate(item)


# ---------------------------------------------------------------- reads


@router.get("/stores/{store_id}/stock", response_model=list[s.BatchStockOut])
def stock_by_batch(
    store_id: str, _: View, db: DbSession, item_id: str | None = None
) -> list[s.BatchStockOut]:
    rows = queries.stock_by_batch(db, store_id, item_id)
    return [s.BatchStockOut.model_validate(r, from_attributes=True) for r in rows]


@router.get("/stores/{store_id}/near-expiry", response_model=list[s.BatchStockOut])
def near_expiry(
    store_id: str,
    _: View,
    db: DbSession,
    today: Today,
    days: Annotated[int, Query(ge=1, le=730)] = 90,
) -> list[s.BatchStockOut]:
    rows = queries.near_expiry(db, store_id, today=today, within_days=days)
    return [s.BatchStockOut.model_validate(r, from_attributes=True) for r in rows]


@router.get("/stores/{store_id}/expired", response_model=list[s.BatchStockOut])
def expired(store_id: str, _: View, db: DbSession, today: Today) -> list[s.BatchStockOut]:
    rows = queries.expired(db, store_id, today=today)
    return [s.BatchStockOut.model_validate(r, from_attributes=True) for r in rows]


@router.get("/stores/{store_id}/reorder", response_model=list[s.ReorderOut])
def reorder(store_id: str, _: View, db: DbSession, today: Today) -> list[s.ReorderOut]:
    rows = queries.reorder_report(db, store_id, today=today)
    return [s.ReorderOut.model_validate(r, from_attributes=True) for r in rows]


@router.get("/stores/{store_id}/reorder-suggestions", response_model=list[s.SuggestionOut])
def reorder_suggestions(
    store_id: str, _: View, db: DbSession, today: Today
) -> list[s.SuggestionOut]:
    rows = purchasing.reorder_suggestions(db, store_id, today=today)
    return [s.SuggestionOut.model_validate(r, from_attributes=True) for r in rows]


@router.get("/stores/{store_id}/valuation", response_model=s.ValuationOut)
def valuation(store_id: str, _: View, db: DbSession, today: Today) -> s.ValuationOut:
    return s.ValuationOut(value_paise=queries.stock_value_paise(db, store_id, today=today))


@router.get("/stores/{store_id}/movements", response_model=list[s.MovementOut])
def movements(
    store_id: str,
    _: View,
    db: DbSession,
    item_id: str | None = None,
    batch_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[s.MovementOut]:
    rows = queries.movement_history(db, store_id, item_id=item_id, batch_id=batch_id, limit=limit)
    return [s.MovementOut.model_validate(r) for r in rows]


# ---------------------------------------------------------------- receiving and the ledger


@router.post("/grns", response_model=s.GrnOut, status_code=status.HTTP_201_CREATED)
def receive_goods(
    body: s.GrnIn, user: Receive, db: DbSession, settings: AppSettings, today: Today, now: Now
) -> s.GrnOut:
    grn = services.receive_goods(
        db,
        store_id=body.store_id,
        supplier_id=body.supplier_id,
        supplier_invoice_no=body.supplier_invoice_no,
        supplier_invoice_date=body.supplier_invoice_date,
        lines=[services.GrnLineInput(**line.model_dump()) for line in body.lines],
        device_code=settings.device_code,
        actor_id=user.user_id,
        today=today,
        now=now,
        purchase_order_id=body.purchase_order_id,
    )
    db.commit()
    return s.GrnOut(
        id=grn.id,
        number=grn.number,
        store_id=grn.store_id,
        supplier_id=grn.supplier_id,
        purchase_order_id=grn.purchase_order_id,
        lines=len(grn.lines),
    )


def _allocations(allocations: list[services.Allocation]) -> list[s.AllocationOut]:
    return [s.AllocationOut.model_validate(a, from_attributes=True) for a in allocations]


@router.post("/issues", response_model=list[s.AllocationOut])
def issue_to_department(
    body: s.IssueIn, user: IssueP, db: DbSession, today: Today, now: Now
) -> list[s.AllocationOut]:
    done = services.issue_to_department(
        db,
        store_id=body.store_id,
        item_id=body.item_id,
        quantity=body.quantity,
        department=body.department,
        actor_id=user.user_id,
        today=today,
        now=now,
    )
    db.commit()
    return _allocations(done)


@router.post("/returns/supplier", response_model=list[s.AllocationOut])
def return_to_supplier(
    body: s.SupplierReturnIn, user: IssueP, db: DbSession, today: Today, now: Now
) -> list[s.AllocationOut]:
    done = services.return_to_supplier(
        db,
        store_id=body.store_id,
        item_id=body.item_id,
        quantity=body.quantity,
        supplier_id=body.supplier_id,
        reason=body.reason,
        actor_id=user.user_id,
        today=today,
        now=now,
    )
    db.commit()
    return _allocations(done)


@router.post("/returns/ward", response_model=s.MovementOut, status_code=status.HTTP_201_CREATED)
def return_from_ward(body: s.WardReturnIn, user: IssueP, db: DbSession, now: Now) -> s.MovementOut:
    movement = services.return_from_ward(
        db,
        store_id=body.store_id,
        batch_id=body.batch_id,
        quantity=body.quantity,
        reason=body.reason,
        actor_id=user.user_id,
        now=now,
    )
    db.commit()
    return s.MovementOut.model_validate(movement)


@router.post("/transfers", response_model=s.TransferOut, status_code=status.HTTP_201_CREATED)
def transfer(body: s.TransferIn, user: IssueP, db: DbSession, now: Now) -> s.TransferOut:
    out, into = services.transfer(
        db,
        from_store_id=body.from_store_id,
        to_store_id=body.to_store_id,
        batch_id=body.batch_id,
        quantity=body.quantity,
        actor_id=user.user_id,
        now=now,
    )
    db.commit()
    return s.TransferOut(out_movement_id=out.id, in_movement_id=into.id)


@router.post("/adjustments", response_model=s.MovementOut | None)
def adjust_to_count(
    body: s.AdjustmentIn, user: Adjust, db: DbSession, now: Now
) -> s.MovementOut | None:
    """Stocktake. Returns the adjustment row, or null when the count matched the books."""
    movement = services.adjust_to_count(
        db,
        store_id=body.store_id,
        batch_id=body.batch_id,
        counted=body.counted,
        reason=body.reason,
        actor_id=user.user_id,
        now=now,
    )
    db.commit()
    return s.MovementOut.model_validate(movement) if movement else None


@router.post("/write-offs", response_model=s.MovementOut, status_code=status.HTTP_201_CREATED)
def write_off(body: s.WriteOffIn, user: Adjust, db: DbSession, now: Now) -> s.MovementOut:
    movement = services.write_off(
        db,
        store_id=body.store_id,
        batch_id=body.batch_id,
        quantity=body.quantity,
        reason=body.reason,
        actor_id=user.user_id,
        now=now,
    )
    db.commit()
    return s.MovementOut.model_validate(movement)


@router.post(
    "/movements/{movement_id}/void",
    response_model=s.MovementOut,
    status_code=status.HTTP_201_CREATED,
)
def void_movement(
    movement_id: str, body: s.VoidIn, user: Void, db: DbSession, now: Now
) -> s.MovementOut:
    movement = services.void_movement(
        db, movement_id=movement_id, reason=body.reason, actor_id=user.user_id, now=now
    )
    db.commit()
    return s.MovementOut.model_validate(movement)


# ---------------------------------------------------------------- purchase orders


def _po_out(db: Session, order: PurchaseOrder) -> s.PoOut:
    lines = [
        s.OrderLineOut(
            line_id=x.line_id, item_id=x.item_id, ordered=x.ordered, done=x.received,
            pending=x.pending,
        )
        for x in purchasing.line_statuses(db, order.id)
    ]  # fmt: skip
    return s.PoOut(
        id=order.id,
        number=order.number,
        store_id=order.store_id,
        supplier_id=order.supplier_id,
        ordered_on=order.ordered_on,
        expected_on=order.expected_on,
        status=purchasing.po_status(db, order.id).value,
        lines=lines,
    )


def _get_po(db: Session, order_id: str) -> PurchaseOrder:
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown purchase order")
    return order


@router.post("/purchase-orders", response_model=s.PoOut, status_code=status.HTTP_201_CREATED)
def create_purchase_order(
    body: s.PoIn, user: Order, db: DbSession, settings: AppSettings, today: Today
) -> s.PoOut:
    order = purchasing.create_purchase_order(
        db,
        store_id=body.store_id,
        supplier_id=body.supplier_id,
        lines=[purchasing.PoLineInput(**line.model_dump()) for line in body.lines],
        device_code=settings.device_code,
        actor_id=user.user_id,
        today=today,
        expected_on=body.expected_on,
        notes=body.notes,
    )
    db.commit()
    return _po_out(db, order)


@router.get("/purchase-orders/{order_id}", response_model=s.PoOut)
def get_purchase_order(order_id: str, _: View, db: DbSession) -> s.PoOut:
    return _po_out(db, _get_po(db, order_id))


@router.post("/purchase-orders/{order_id}/approve", response_model=s.PoOut)
def approve_purchase_order(order_id: str, user: Approve, db: DbSession, now: Now) -> s.PoOut:
    order = _get_po(db, order_id)
    purchasing.approve_purchase_order(db, order_id=order.id, actor_id=user.user_id, now=now)
    db.commit()
    return _po_out(db, order)


@router.post("/purchase-orders/{order_id}/cancel", response_model=s.PoOut)
def cancel_purchase_order(
    order_id: str, body: s.ReasonIn, user: Order, db: DbSession, now: Now
) -> s.PoOut:
    order = _get_po(db, order_id)
    purchasing.cancel_purchase_order(
        db, order_id=order.id, reason=body.reason, actor_id=user.user_id, now=now
    )
    db.commit()
    return _po_out(db, order)


@router.post("/purchase-orders/{order_id}/close", response_model=s.PoOut)
def close_purchase_order(
    order_id: str, body: s.ReasonIn, user: Order, db: DbSession, now: Now
) -> s.PoOut:
    order = _get_po(db, order_id)
    purchasing.close_purchase_order(
        db, order_id=order.id, reason=body.reason, actor_id=user.user_id, now=now
    )
    db.commit()
    return _po_out(db, order)


# ---------------------------------------------------------------- indents


def _indent_out(db: Session, indent: Indent) -> s.IndentOut:
    lines = [
        s.OrderLineOut(
            line_id=x.line_id, item_id=x.item_id, ordered=x.requested, done=x.issued,
            pending=x.pending,
        )
        for x in indents.line_statuses(db, indent.id)
    ]  # fmt: skip
    return s.IndentOut(
        id=indent.id,
        number=indent.number,
        store_id=indent.store_id,
        department=indent.department,
        requested_on=indent.requested_on,
        status=indents.indent_status(db, indent.id).value,
        lines=lines,
    )


def _get_indent(db: Session, indent_id: str) -> Indent:
    indent = db.get(Indent, indent_id)
    if indent is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown indent")
    return indent


@router.post("/indents", response_model=s.IndentOut, status_code=status.HTTP_201_CREATED)
def create_indent(
    body: s.IndentIn, user: IndentRequest, db: DbSession, settings: AppSettings, today: Today
) -> s.IndentOut:
    indent = indents.create_indent(
        db,
        store_id=body.store_id,
        department=body.department,
        lines=[indents.IndentLineInput(**line.model_dump()) for line in body.lines],
        device_code=settings.device_code,
        requested_by=user.user_id,
        today=today,
        notes=body.notes,
    )
    db.commit()
    return _indent_out(db, indent)


@router.get("/indents/{indent_id}", response_model=s.IndentOut)
def get_indent(indent_id: str, _: View, db: DbSession) -> s.IndentOut:
    return _indent_out(db, _get_indent(db, indent_id))


@router.post("/indents/{indent_id}/approve", response_model=s.IndentOut)
def approve_indent(indent_id: str, user: IndentApprove, db: DbSession, now: Now) -> s.IndentOut:
    indent = _get_indent(db, indent_id)
    indents.approve_indent(db, indent_id=indent.id, actor_id=user.user_id, now=now)
    db.commit()
    return _indent_out(db, indent)


@router.post("/indents/{indent_id}/reject", response_model=s.IndentOut)
def reject_indent(
    indent_id: str, body: s.ReasonIn, user: IndentApprove, db: DbSession, now: Now
) -> s.IndentOut:
    indent = _get_indent(db, indent_id)
    indents.reject_indent(
        db, indent_id=indent.id, reason=body.reason, actor_id=user.user_id, now=now
    )
    db.commit()
    return _indent_out(db, indent)


@router.post("/indents/{indent_id}/cancel", response_model=s.IndentOut)
def cancel_indent(
    indent_id: str, body: s.ReasonIn, user: IndentRequest, db: DbSession, now: Now
) -> s.IndentOut:
    indent = _get_indent(db, indent_id)
    indents.cancel_indent(
        db, indent_id=indent.id, reason=body.reason, actor_id=user.user_id, now=now
    )
    db.commit()
    return _indent_out(db, indent)


@router.post("/indents/{indent_id}/close", response_model=s.IndentOut)
def close_indent(
    indent_id: str, body: s.ReasonIn, user: IndentApprove, db: DbSession, now: Now
) -> s.IndentOut:
    indent = _get_indent(db, indent_id)
    indents.close_indent(
        db, indent_id=indent.id, reason=body.reason, actor_id=user.user_id, now=now
    )
    db.commit()
    return _indent_out(db, indent)


@router.post("/indents/{indent_id}/issue", response_model=s.IndentIssueOut)
def issue_against_indent(
    indent_id: str,
    body: s.IndentIssueIn,
    user: IndentIssue,
    db: DbSession,
    today: Today,
    now: Now,
) -> s.IndentIssueOut:
    indent = _get_indent(db, indent_id)
    done = indents.issue_against_indent(
        db,
        indent_id=indent.id,
        quantities=body.quantities,
        issuer_id=user.user_id,
        today=today,
        now=now,
    )
    db.commit()
    return s.IndentIssueOut(issued={item: _allocations(a) for item, a in done.items()})
