"""Purchase order and indent screens: list, create, and act on one document.

Orders are typed in packs (as suppliers sell them); indents in loose units (as wards ask).
Both documents are append-only: approve, cancel, reject and close add events, nothing is edited.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from vshms.api.deps import AppSettings, DbSession, Now, Today, require_module
from vshms.core.permissions import Principal
from vshms.stock import indents, purchasing, services
from vshms.stock.errors import StockError
from vshms.stock.models import Indent, Item, PurchaseOrder, Store, StoreKind, Supplier
from vshms.ui import formparse, medicine_lookup, stockfmt
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter(dependencies=[Depends(require_module("stock"))])

View = Annotated[Principal, Depends(require_ui("stock.view"))]
Order = Annotated[Principal, Depends(require_ui("purchasing.order"))]
Approve = Annotated[Principal, Depends(require_ui("purchasing.approve"))]
Request_ = Annotated[Principal, Depends(require_ui("indent.request"))]
IndentApprove = Annotated[Principal, Depends(require_ui("indent.approve"))]
IndentIssue = Annotated[Principal, Depends(require_ui("indent.issue"))]

PO_TABS = ("open", "pending", "all")
PO_OPEN = {purchasing.PoStatus.APPROVED, purchasing.PoStatus.PART_RECEIVED}
INDENT_OPEN = {indents.IndentStatus.APPROVED, indents.IndentStatus.PART_ISSUED}


def _stores(
    db: Session, store_id: str, kind: StoreKind | None = None
) -> tuple[list[Store], Store | None]:
    stores = [
        s for s in services.list_stores(db, pharmacy_first=True) if kind is None or s.kind == kind
    ]
    return stores, next((s for s in stores if s.id == store_id), stores[0] if stores else None)


def _find(db: Session, store: Store | None, query: str) -> list[Item]:
    if store is None or not query.strip():
        return []
    return services.search_items(db, text=query, store_kind=store.kind, limit=8)


def _go(path: str, *, done: str = "", problem: str = "") -> Response:
    from urllib.parse import quote

    sep = "?"
    if done:
        path += f"{sep}done={quote(done)}"
        sep = "&"
    if problem:
        path += f"{sep}problem={quote(problem)}"
    return RedirectResponse(path, status_code=303)


# ---------------------------------------------------------------- shared line editing


@dataclass
class DocRow:
    item: Item
    quantity: str = ""
    rate: str = ""
    on_hand: int = 0
    error: str = ""

    @property
    def units(self) -> int:
        digits = self.quantity.replace(",", "")
        return int(digits) if digits.isdigit() else 0


def _rows(db: Session, form: object, *, with_rate: bool) -> list[DocRow]:
    ids = formparse.column(form, "iid")  # type: ignore[arg-type]
    qtys = formparse.column(form, "qty")  # type: ignore[arg-type]
    rates = formparse.column(form, "rate")  # type: ignore[arg-type]
    rows = []
    for i, item_id in enumerate(ids):
        item = db.get(Item, item_id)
        if item is None:
            continue
        rows.append(
            DocRow(
                item,
                qtys[i] if i < len(qtys) else "",
                rates[i] if with_rate and i < len(rates) else "",
            )
        )
    return rows


# ---------------------------------------------------------------- purchase orders


@dataclass
class PoForm:
    stores: list[Store]
    store: Store | None
    suppliers: list[Supplier]
    supplier_id: str = ""
    expected: str = ""
    notes: str = ""
    rows: list[DocRow] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    page_error: str = ""


def _read_po(db: Session, form: object) -> PoForm:
    stores, store = _stores(db, formparse.text(form, "store"))  # type: ignore[arg-type]
    return PoForm(
        stores, store, services.list_suppliers(db),
        formparse.text(form, "supplier"),  # type: ignore[arg-type]
        formparse.text(form, "expected"),  # type: ignore[arg-type]
        formparse.text(form, "notes"),  # type: ignore[arg-type]
        _rows(db, form, with_rate=True),
    )  # fmt: skip


@router.get("/stock/orders", response_class=HTMLResponse)
def orders_page(
    request: Request, db: DbSession, _: View, today: Today, tab: str = "open", done: str = "",
    problem: str = "",
) -> Response:  # fmt: skip
    tab = tab if tab in PO_TABS else "open"
    everything = purchasing.list_orders(db)
    counts = {
        "open": sum(1 for _o, s in everything if s in PO_OPEN),
        "pending": sum(1 for _o, s in everything if s is purchasing.PoStatus.PENDING_APPROVAL),
        "all": len(everything),
    }
    shown = {
        "open": [(o, s) for o, s in everything if s in PO_OPEN],
        "pending": [(o, s) for o, s in everything if s is purchasing.PoStatus.PENDING_APPROVAL],
        "all": everything,
    }[tab]
    names = {s.id: s.name for s in services.list_suppliers(db)}
    return render(
        request, "stock/orders.html",
        {"orders": shown, "tab": tab, "counts": counts, "suppliers": names, "done": done,
         "problem": problem, "nav": "orders", "on": today},
    )  # fmt: skip


@router.get("/stock/orders/new", response_class=HTMLResponse)
def order_new(
    request: Request, db: DbSession, _: Order, today: Today, store: str = "", suggest: str = ""
) -> Response:  # fmt: skip
    stores, chosen = _stores(db, store)
    form = PoForm(stores, chosen, services.list_suppliers(db))
    if suggest and chosen:
        for s in purchasing.reorder_suggestions(db, chosen.id, today=today):
            item = db.get(Item, s.item_id)
            if item is not None:
                packs = -(-s.suggested_quantity // item.pack_size)
                form.rows.append(DocRow(item, str(packs), on_hand=s.on_hand))
    return render(request, "stock/order_new.html", {"f": form, "on": today, "nav": "orders"})


@router.get("/stock/orders/items", response_class=HTMLResponse)
def order_items(
    request: Request, db: DbSession, user: Order, now: Now, store: str = "", q: str = ""
) -> Response:
    _s, chosen = _stores(db, store)
    context = medicine_lookup.suggestions(db, now, user, chosen, q)
    return render(request, "stock/_suggest.html", context | {"target": "/stock/orders/lines"})


@router.post("/stock/orders/lines", response_class=HTMLResponse)
async def order_lines(
    request: Request, db: DbSession, user: Order, today: Today, now: Now, add: str = "",
    remove: str = "", pick: str = "",
) -> Response:  # fmt: skip
    posted = await request.form()
    form = _read_po(db, posted)
    if pick:  # a catalogue entry or a medicine typed by hand: added to the Medicine list first
        added = medicine_lookup.from_form(db, user, form.store, posted, pick)
        if added.item is None:
            return medicine_lookup.refused(
                request, db, now, user, form.store, target="/stock/orders/lines",
                q=formparse.text(posted, "q"), added=added,
            )  # fmt: skip
        add = added.item.id
    if remove:
        form.rows = [r for r in form.rows if r.item.id != remove]
    if add and (item := db.get(Item, add)) is not None and all(r.item.id != add for r in form.rows):
        form.rows.append(DocRow(item))
    return render(request, "stock/_order_body.html", {"f": form, "on": today})


@router.post("/stock/orders")
async def order_save(
    request: Request, db: DbSession, user: Order, today: Today, settings: AppSettings
) -> Response:  # fmt: skip
    form = _read_po(db, await request.form())
    lines: list[purchasing.PoLineInput] = []
    expected: date | None = None
    if not form.supplier_id:
        form.errors["supplier"] = "Choose the supplier."
    if form.expected:
        try:
            expected = stockfmt.parse_expiry(form.expected)
        except ValueError:
            form.errors["expected"] = "Enter the date as DD-MM-YYYY."
    for row in form.rows:
        try:
            packs = stockfmt.parse_count(row.quantity)
            rate = stockfmt.parse_paise(row.rate, default=0)
        except ValueError as error:
            row.error = str(error)
            continue
        lines.append(purchasing.PoLineInput(row.item.id, packs * row.item.pack_size, rate))
    if not form.rows:
        form.page_error = "Add at least one item."
    if form.errors or form.page_error or any(r.error for r in form.rows) or form.store is None:
        form.page_error = form.page_error or "Fix the highlighted fields."
        return render(
            request, "stock/order_new.html", {"f": form, "on": today, "nav": "orders"}, 422
        )
    try:
        order = purchasing.create_purchase_order(
            db, store_id=form.store.id, supplier_id=form.supplier_id, lines=lines,
            device_code=settings.device_code, actor_id=user.user_id, today=today,
            expected_on=expected, notes=form.notes,
        )  # fmt: skip
        db.commit()
    except StockError as error:
        db.rollback()
        form.page_error = str(error)
        return render(
            request, "stock/order_new.html", {"f": form, "on": today, "nav": "orders"}, 422
        )
    return _go(f"/stock/orders/{order.id}", done=f"Order {order.number} created.")


@router.get("/stock/orders/{order_id}", response_class=HTMLResponse)
def order_detail(
    request: Request, db: DbSession, _: View, today: Today, order_id: str, done: str = "",
    problem: str = "",
) -> Response:  # fmt: skip
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        return Response("Order not found.", status_code=404)
    by_item = {s.item_id: s for s in purchasing.line_statuses(db, order_id)}
    lines = [(line, db.get(Item, line.item_id), by_item[line.item_id]) for line in order.lines]
    total = sum(
        line.quantity // item.pack_size * line.rate_paise for line, item, _s in lines if item
    )
    return render(
        request, "stock/order.html",
        {"order": order, "status": purchasing.po_status(db, order_id), "lines": lines,
         "supplier": db.get(Supplier, order.supplier_id), "store": db.get(Store, order.store_id),
         "total_paise": total, "done": done, "problem": problem, "nav": "orders", "on": today},
    )  # fmt: skip


@router.post("/stock/orders/{order_id}/{action}")
async def order_action(
    request: Request, db: DbSession, user: Approve, now: Now, order_id: str, action: str
) -> Response:  # fmt: skip
    form = await request.form()
    reason = formparse.text(form, "reason")
    path = f"/stock/orders/{order_id}"
    try:
        if action == "approve":
            purchasing.approve_purchase_order(db, order_id=order_id, actor_id=user.user_id, now=now)
        elif action == "cancel":
            purchasing.cancel_purchase_order(
                db, order_id=order_id, reason=reason, actor_id=user.user_id, now=now
            )
        elif action == "close":
            purchasing.close_purchase_order(
                db, order_id=order_id, reason=reason, actor_id=user.user_id, now=now
            )
        else:
            return Response("Unknown action.", status_code=404)
        db.commit()
    except StockError as error:
        db.rollback()
        return _go(path, problem=str(error))
    return _go(path, done={"approve": "Order approved.", "cancel": "Order cancelled.",
                           "close": "Order closed."}[action])  # fmt: skip


# ---------------------------------------------------------------- indents


@dataclass
class IndentForm:
    stores: list[Store]
    store: Store | None
    department: str = ""
    notes: str = ""
    rows: list[DocRow] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    page_error: str = ""


def _read_indent(db: Session, form: object) -> IndentForm:
    stores, store = _stores(db, formparse.text(form, "store"))  # type: ignore[arg-type]
    return IndentForm(
        stores, store,
        formparse.text(form, "department"),  # type: ignore[arg-type]
        formparse.text(form, "notes"),  # type: ignore[arg-type]
        _rows(db, form, with_rate=False),
    )  # fmt: skip


@router.get("/stock/indents", response_class=HTMLResponse)
def indents_page(
    request: Request, db: DbSession, _: View, today: Today, tab: str = "open", done: str = "",
    problem: str = "",
) -> Response:  # fmt: skip
    tab = tab if tab in PO_TABS else "open"
    everything = indents.list_indents(db)
    pending = indents.IndentStatus.PENDING_APPROVAL
    counts = {
        "open": sum(1 for _i, s in everything if s in INDENT_OPEN),
        "pending": sum(1 for _i, s in everything if s is pending),
        "all": len(everything),
    }
    shown = {
        "open": [(i, s) for i, s in everything if s in INDENT_OPEN],
        "pending": [(i, s) for i, s in everything if s is pending],
        "all": everything,
    }[tab]
    return render(
        request, "stock/indents.html",
        {"indents": shown, "tab": tab, "counts": counts, "done": done, "problem": problem,
         "nav": "indents", "on": today},
    )  # fmt: skip


@router.get("/stock/indents/new", response_class=HTMLResponse)
def indent_new(
    request: Request, db: DbSession, _: Request_, today: Today, store: str = ""
) -> Response:
    stores, chosen = _stores(db, store)
    return render(
        request, "stock/indent_new.html",
        {"f": IndentForm(stores, chosen), "on": today, "nav": "indents"},
    )  # fmt: skip


@router.get("/stock/indents/items", response_class=HTMLResponse)
def indent_items(
    request: Request, db: DbSession, _: Request_, store: str = "", q: str = ""
) -> Response:
    _s, chosen = _stores(db, store)
    items = (
        services.search_items(db, text=q, store_kind=chosen.kind, limit=8)
        if chosen and q.strip()
        else []
    )
    return render(
        request, "stock/_suggest.html",
        {"items": items, "query": q, "target": "/stock/indents/lines"},
    )  # fmt: skip


@router.post("/stock/indents/lines", response_class=HTMLResponse)
async def indent_lines(
    request: Request, db: DbSession, _: Request_, today: Today, add: str = "", remove: str = ""
) -> Response:  # fmt: skip
    form = _read_indent(db, await request.form())
    if remove:
        form.rows = [r for r in form.rows if r.item.id != remove]
    if add and (item := db.get(Item, add)) is not None and all(r.item.id != add for r in form.rows):
        form.rows.append(DocRow(item))
    return render(request, "stock/_indent_body.html", {"f": form, "on": today})


@router.post("/stock/indents")
async def indent_save(
    request: Request, db: DbSession, user: Request_, today: Today, settings: AppSettings
) -> Response:  # fmt: skip
    form = _read_indent(db, await request.form())
    lines: list[indents.IndentLineInput] = []
    if not form.department:
        form.errors["department"] = "Say which department is asking."
    for row in form.rows:
        try:
            lines.append(indents.IndentLineInput(row.item.id, stockfmt.parse_count(row.quantity)))
        except ValueError as error:
            row.error = str(error)
    if not form.rows:
        form.page_error = "Add at least one item."
    if form.errors or form.page_error or any(r.error for r in form.rows) or form.store is None:
        form.page_error = form.page_error or "Fix the highlighted fields."
        return render(
            request, "stock/indent_new.html", {"f": form, "on": today, "nav": "indents"}, 422
        )
    try:
        indent = indents.create_indent(
            db, store_id=form.store.id, department=form.department, lines=lines,
            device_code=settings.device_code, requested_by=user.user_id, today=today,
            notes=form.notes,
        )  # fmt: skip
        db.commit()
    except StockError as error:
        db.rollback()
        form.page_error = str(error)
        return render(
            request, "stock/indent_new.html", {"f": form, "on": today, "nav": "indents"}, 422
        )
    return _go(f"/stock/indents/{indent.id}", done=f"Indent {indent.number} sent to the store.")


@router.get("/stock/indents/{indent_id}", response_class=HTMLResponse)
def indent_detail(
    request: Request, db: DbSession, _: View, today: Today, indent_id: str, done: str = "",
    problem: str = "",
) -> Response:  # fmt: skip
    indent = db.get(Indent, indent_id)
    if indent is None:
        return Response("Indent not found.", status_code=404)
    by_item = {s.item_id: s for s in indents.line_statuses(db, indent_id)}
    lines = []
    from vshms.stock import queries

    for line in indent.lines:
        item = db.get(Item, line.item_id)
        if item is None:
            continue
        usable = queries.usable_on_hand(db, indent.store_id, item.id, today=today)
        lines.append((line, item, by_item[item.id], usable))
    return render(
        request, "stock/indent.html",
        {"indent": indent, "status": indents.indent_status(db, indent_id), "lines": lines,
         "store": db.get(Store, indent.store_id), "done": done, "problem": problem,
         "nav": "indents", "on": today},
    )  # fmt: skip


@router.post("/stock/indents/{indent_id}/issue")
async def indent_issue(
    request: Request, db: DbSession, user: IndentIssue, today: Today, now: Now, indent_id: str
) -> Response:  # fmt: skip
    form = await request.form()
    ids = formparse.column(form, "iid")
    qtys = formparse.column(form, "qty")
    path = f"/stock/indents/{indent_id}"
    try:
        wanted = {
            i: stockfmt.parse_count(qtys[n], minimum=0)
            for n, i in enumerate(ids)
            if n < len(qtys) and qtys[n]
        }
        wanted = {i: q for i, q in wanted.items() if q > 0}
        indents.issue_against_indent(
            db, indent_id=indent_id, quantities=wanted, issuer_id=user.user_id, today=today, now=now
        )
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _go(path, problem=str(error))
    return _go(path, done="Stock issued, earliest-expiring batches first.")


@router.post("/stock/indents/{indent_id}/{action}")
async def indent_action(
    request: Request, db: DbSession, user: IndentApprove, now: Now, indent_id: str, action: str
) -> Response:  # fmt: skip
    form = await request.form()
    reason = formparse.text(form, "reason")
    path = f"/stock/indents/{indent_id}"
    calls = {
        "approve": lambda: indents.approve_indent(
            db, indent_id=indent_id, actor_id=user.user_id, now=now
        ),
        "reject": lambda: indents.reject_indent(
            db, indent_id=indent_id, reason=reason, actor_id=user.user_id, now=now
        ),
        "cancel": lambda: indents.cancel_indent(
            db, indent_id=indent_id, reason=reason, actor_id=user.user_id, now=now
        ),
        "close": lambda: indents.close_indent(
            db, indent_id=indent_id, reason=reason, actor_id=user.user_id, now=now
        ),
    }
    if action not in calls:
        return Response("Unknown action.", status_code=404)
    try:
        calls[action]()
        db.commit()
    except StockError as error:
        db.rollback()
        return _go(path, problem=str(error))
    return _go(path, done=f"Indent {action}{'d' if action.endswith('e') else 'ed'}.")
