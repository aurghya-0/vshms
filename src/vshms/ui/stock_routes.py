"""Stock screens: overview with alerts, batch stock card (count, write off, move, void), and
receiving goods against an invoice or a purchase order.

Routes stay thin: read the request, call a stock service or query, render. Quantities are
shown in loose units with packs beside them; deliveries are typed in packs, as invoices read.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.api.deps import AppSettings, DbSession, Now, Today, require_module
from vshms.core.permissions import Principal
from vshms.stock import purchasing, queries, services
from vshms.stock.errors import StockError
from vshms.stock.models import (
    Batch,
    Grn,
    Item,
    MovementKind,
    PurchaseOrder,
    StockMovement,
    Store,
    Supplier,
)
from vshms.ui import formparse, medicine_lookup, stockfmt
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter(dependencies=[Depends(require_module("stock"))])

View = Annotated[Principal, Depends(require_ui("stock.view"))]
# The batch stock card is every movement with its quantity, so it needs the quantities too.
Quantities = Annotated[Principal, Depends(require_ui("stock.quantities"))]
Adjust = Annotated[Principal, Depends(require_ui("stock.adjust"))]
IssueP = Annotated[Principal, Depends(require_ui("stock.issue"))]
Void = Annotated[Principal, Depends(require_ui("stock.void"))]
Receive = Annotated[Principal, Depends(require_ui("stock.receive"))]
Masters = Annotated[Principal, Depends(require_ui("stock.masters"))]

VIEWS = ("all", "low", "near", "expired")
KIND_LABELS = {
    MovementKind.RECEIPT: "Received",
    MovementKind.ISSUE: "Issued to department",
    MovementKind.SALE: "Sold",
    MovementKind.RETURN_IN: "Taken back",
    MovementKind.RETURN_OUT: "Returned to supplier",
    MovementKind.TRANSFER_IN: "Moved in",
    MovementKind.TRANSFER_OUT: "Moved out",
    MovementKind.ADJUSTMENT: "Stock count",
    MovementKind.WRITE_OFF: "Written off",
    MovementKind.VOID: "Voided",
    MovementKind.OPENING: "Opening stock",
}


def pick_store(db: Session, store_id: str) -> tuple[list[Store], Store | None]:
    stores = services.list_stores(db, pharmacy_first=True)
    chosen = next((s for s in stores if s.id == store_id), stores[0] if stores else None)
    return stores, chosen


# ---------------------------------------------------------------- overview


@dataclass
class Overview:
    stores: list[Store]
    store: Store | None
    view: str
    query: str
    counts: dict[str, int]
    value_paise: int
    batches: list[queries.BatchStock] = field(default_factory=list)
    low: list[tuple[queries.ReorderRow, Item]] = field(default_factory=list)
    expired_by_item: dict[str, queries.BatchStock] = field(default_factory=dict)
    low_item_ids: set[str] = field(default_factory=set)  # at or below the reorder level


def build_overview(db: Session, store_id: str, view: str, query: str, today: date) -> Overview:
    stores, store = pick_store(db, store_id)
    view = view if view in VIEWS else "all"
    overview = Overview(stores, store, view, query.strip(), {}, 0)
    if store is None:
        return overview
    everything = queries.stock_by_batch(db, store.id)
    low = queries.reorder_report(db, store.id, today=today)
    near = queries.near_expiry(db, store.id, today=today, within_days=stockfmt.NEAR_DAYS)
    expired = queries.expired(db, store.id, today=today)
    overview.counts = {
        "all": len(everything),
        "low": len(low),
        "near": len(near),
        "expired": len(expired),
    }
    overview.value_paise = queries.stock_value_paise(db, store.id, today=today)
    overview.low_item_ids = {row.item_id for row in low}
    typed = overview.query
    chosen = {"all": everything, "near": near, "expired": expired}.get(view, [])
    # The name or the composition, so searching "paracetamol" lists every brand of it in stock.
    overview.batches = [
        b for b in chosen if services.matches_words(typed, b.item_name, b.generic_name)
    ]
    for batch in expired:
        overview.expired_by_item.setdefault(batch.item_id, batch)
    if view == "low":
        for row in low:
            item = db.get(Item, row.item_id)
            if item is not None and services.matches_words(
                typed, item.name, item.generic_name, item.code
            ):
                overview.low.append((row, item))
    return overview


def _overview_response(
    request: Request, name: str, overview: Overview, today: date, user: Principal, **extra: Any
) -> Response:
    return render(request, name, {"o": overview, "on": today, "nav": "stock",
                                  "numbers": "stock.quantities" in user.permissions,
                                  **extra})  # fmt: skip


@router.get("/stock", response_class=HTMLResponse)
def stock_page(
    request: Request, db: DbSession, user: View, today: Today, store: str = "", view: str = "all",
    q: str = "",
) -> Response:  # fmt: skip
    overview = build_overview(db, store, view, q, today)
    return _overview_response(request, "stock/overview.html", overview, today, user)


@router.get("/stock/table", response_class=HTMLResponse)
def stock_table(
    request: Request, db: DbSession, user: View, today: Today, store: str = "", view: str = "all",
    q: str = "",
) -> Response:  # fmt: skip
    overview = build_overview(db, store, view, q, today)
    return _overview_response(request, "stock/_table.html", overview, today, user)


# ---------------------------------------------------------------- batch stock card


@dataclass
class CardRow:
    movement: StockMovement
    voided: bool
    closing: int = 0  # on hand after this line, as Tally's stock register shows it


def ledger(history: list[StockMovement], voided: set[str], on_hand: int) -> list[CardRow]:
    """The card's lines oldest first, each with the balance after it. Worked back from today's
    on hand, so it is right even when the oldest lines are not shown."""
    rows: list[CardRow] = []
    closing = on_hand
    for m in history:  # newest first
        rows.append(CardRow(m, m.id in voided, closing))
        closing -= m.quantity
    return rows[::-1]


@router.get("/stock/batches/{batch_id}", response_class=HTMLResponse)
def batch_card(
    request: Request, db: DbSession, _: Quantities, today: Today, batch_id: str, store: str = "",
    done: str = "", problem: str = "",
) -> Response:  # fmt: skip
    batch = db.get(Batch, batch_id)
    stores, chosen = pick_store(db, store)
    if batch is None or chosen is None:
        return Response("Batch not found.", status_code=404)
    item = batch.item
    history = queries.movement_history(db, chosen.id, batch_id=batch_id, limit=200)
    voided = {m.amends_id for m in history if m.amends_id}
    others = [s for s in stores if s.id != chosen.id and s.kind == chosen.kind]
    on_hand = queries.batch_on_hand_total(db, chosen.id, batch_id)
    rows = ledger(history, voided, on_hand)
    return render(
        request,
        "stock/card.html",
        {
            "batch": batch,
            "item": item,
            "store": chosen,
            "others": others,
            "on_hand": on_hand,
            "rows": rows,
            # Before the first line shown: 0 unless older lines were cut off.
            "opening": rows[0].closing - rows[0].movement.quantity if rows else on_hand,
            "kinds": KIND_LABELS,
            "VOID": MovementKind.VOID,
            "on": today,
            "done": done,
            "problem": problem,
            "nav": "stock",
        },
    )


def _back(batch_id: str, store_id: str, *, done: str = "", problem: str = "") -> Response:
    target = f"/stock/batches/{batch_id}?store={store_id}"
    if done:
        target += f"&done={quote(done)}"
    if problem:
        target += f"&problem={quote(problem)}"
    return RedirectResponse(target, status_code=303)


@router.post("/stock/batches/{batch_id}/count")
async def count_batch(
    request: Request, db: DbSession, user: Adjust, now: Now, batch_id: str
) -> Response:
    form = await request.form()
    store_id = formparse.text(form, "store")
    try:
        counted = stockfmt.parse_count(formparse.text(form, "counted"), minimum=0)
        movement = services.adjust_to_count(
            db, store_id=store_id, batch_id=batch_id, counted=counted,
            reason=formparse.text(form, "reason"), actor_id=user.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _back(batch_id, store_id, problem=str(error))
    message = (
        "The count matches the books; nothing changed."
        if movement is None
        else (f"Stock count recorded ({movement.quantity:+d}).")
    )
    return _back(batch_id, store_id, done=message)


@router.post("/stock/batches/{batch_id}/mrp")
async def set_batch_mrp(
    request: Request, db: DbSession, user: Masters, now: Now, batch_id: str
) -> Response:
    """Give a batch its MRP, or correct one; past sales keep the MRP they were sold at."""
    form = await request.form()
    store_id = formparse.text(form, "store")
    try:
        mrp = stockfmt.parse_paise(formparse.text(form, "mrp"))
        changed = services.set_batch_mrp(
            db, batch_id=batch_id, mrp_paise=mrp, reason=formparse.text(form, "reason"),
            actor_id=user.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _back(batch_id, store_id, problem=str(error))
    return _back(batch_id, store_id, done="MRP saved." if changed else "No changes.")


@router.post("/stock/batches/{batch_id}/write-off")
async def write_off_batch(
    request: Request, db: DbSession, user: Adjust, now: Now, batch_id: str
) -> Response:
    form = await request.form()
    store_id = formparse.text(form, "store")
    try:
        quantity = stockfmt.parse_count(formparse.text(form, "quantity"))
        services.write_off(
            db, store_id=store_id, batch_id=batch_id, quantity=quantity,
            reason=formparse.text(form, "reason"), actor_id=user.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _back(batch_id, store_id, problem=str(error))
    return _back(batch_id, store_id, done=f"{quantity} written off.")


@router.post("/stock/batches/{batch_id}/transfer")
async def transfer_batch(
    request: Request, db: DbSession, user: IssueP, now: Now, batch_id: str
) -> Response:
    form = await request.form()
    store_id = formparse.text(form, "store")
    try:
        quantity = stockfmt.parse_count(formparse.text(form, "quantity"))
        services.transfer(
            db, from_store_id=store_id, to_store_id=formparse.text(form, "to"),
            batch_id=batch_id, quantity=quantity, actor_id=user.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _back(batch_id, store_id, problem=str(error))
    return _back(batch_id, store_id, done=f"{quantity} moved.")


@router.post("/stock/movements/{movement_id}/void")
async def void_movement(
    request: Request, db: DbSession, user: Void, now: Now, movement_id: str
) -> Response:
    form = await request.form()
    store_id = formparse.text(form, "store")
    batch_id = formparse.text(form, "batch")
    try:
        services.void_movement(
            db, movement_id=movement_id, reason=formparse.text(form, "reason"),
            actor_id=user.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except StockError as error:
        db.rollback()
        return _back(batch_id, store_id, problem=str(error))
    return _back(batch_id, store_id, done="Voided. The original line stays on record.")


# ---------------------------------------------------------------- receive goods


@dataclass
class ReceiveRow:
    item: Item
    batch_no: str = ""
    expiry: str = ""
    packs: str = ""
    free: str = ""
    mrp: str = ""
    rate: str = ""
    error: str = ""
    amount_paise: int = 0

    @property
    def units(self) -> int:
        digits = self.packs.replace(",", "")
        return int(digits) * self.item.pack_size if digits.isdigit() else 0


@dataclass
class ReceiveForm:
    stores: list[Store]
    store: Store | None
    suppliers: list[Supplier]
    supplier_id: str
    invoice_no: str
    invoice_date: str
    order_id: str
    open_orders: list[tuple[PurchaseOrder, str]]
    rows: list[ReceiveRow]
    errors: dict[str, str] = field(default_factory=dict)
    page_error: str = ""

    @property
    def total_paise(self) -> int:
        return sum(r.amount_paise for r in self.rows)


def _open_orders(db: Session, store_id: str) -> list[tuple[PurchaseOrder, str]]:
    keep = {purchasing.PoStatus.APPROVED, purchasing.PoStatus.PART_RECEIVED}
    return [
        (o, st.value)
        for o, st in purchasing.list_orders(db, store_id=store_id, limit=100)
        if st in keep
    ]


def _row_amount(row: ReceiveRow) -> int:
    try:
        return stockfmt.parse_count(row.packs) * stockfmt.parse_paise(row.rate, default=0)
    except ValueError:
        return 0


def read_receive_form(db: Session, form: Any, today: date) -> ReceiveForm:
    stores = services.list_stores(db, pharmacy_first=True)
    store_id = formparse.text(form, "store")
    store = next((s for s in stores if s.id == store_id), stores[0] if stores else None)
    rows: list[ReceiveRow] = []
    names = ("batch", "expiry", "packs", "free", "mrp", "rate")
    columns = {n: formparse.column(form, n) for n in names}
    for index, item_id in enumerate(formparse.column(form, "iid")):
        item = db.get(Item, item_id)
        if item is None:
            continue
        values = {n: (columns[n][index] if index < len(columns[n]) else "") for n in names}
        row = ReceiveRow(item, values["batch"], values["expiry"], values["packs"], values["free"],
                         values["mrp"], values["rate"])  # fmt: skip
        row.amount_paise = _row_amount(row)
        rows.append(row)
    return ReceiveForm(
        stores=stores,
        store=store,
        suppliers=services.list_suppliers(db),
        supplier_id=formparse.text(form, "supplier"),
        invoice_no=formparse.text(form, "invoice_no"),
        invoice_date=formparse.text(form, "invoice_date") or stockfmt_dmy(today),
        order_id=formparse.text(form, "order"),
        open_orders=_open_orders(db, store.id) if store else [],
        rows=rows,
    )


def stockfmt_dmy(day: date) -> str:
    return day.strftime("%d-%m-%Y")


def _default_row(db: Session, item: Item, today: date) -> ReceiveRow:
    latest = db.scalar(
        select(Batch).where(Batch.item_id == item.id).order_by(Batch.created_at.desc()).limit(1)
    )
    row = ReceiveRow(item)
    if latest is not None:
        # An unpriced batch leaves the box empty rather than suggesting "0.00".
        row.mrp = f"{stockfmt.paise_to_rupees(latest.mrp_paise)}" if latest.mrp_paise else ""
        if latest.purchase_rate_paise:
            row.rate = f"{stockfmt.paise_to_rupees(latest.purchase_rate_paise)}"
    return row


def _receive_response(
    request: Request, name: str, receive_form: ReceiveForm, today: date, status: int = 200
) -> Response:
    return render(request, name, {"f": receive_form, "on": today, "nav": "receive"}, status)


@router.get("/stock/receive", response_class=HTMLResponse)
def receive_page(
    request: Request, db: DbSession, _: Receive, today: Today, order: str = "", store: str = ""
) -> Response:
    form = ReceiveForm(*_blank_receive(db, store, today))
    if order:
        _fill_from_order(db, form, order, today)
    return _receive_response(request, "stock/receive.html", form, today)


def _blank_receive(db: Session, store_id: str, today: date) -> tuple[Any, ...]:
    stores = services.list_stores(db, pharmacy_first=True)
    store = next((s for s in stores if s.id == store_id), stores[0] if stores else None)
    return (
        stores, store, services.list_suppliers(db), "", "", stockfmt_dmy(today), "",
        _open_orders(db, store.id) if store else [], [],
    )  # fmt: skip


def _fill_from_order(db: Session, form: ReceiveForm, order_id: str, today: date) -> None:
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        form.page_error = "That purchase order was not found."
        return
    status = purchasing.po_status(db, order_id)
    if status not in {purchasing.PoStatus.APPROVED, purchasing.PoStatus.PART_RECEIVED}:
        form.page_error = f"Order {order.number} is {status.value.replace('_', ' ')}."
        return
    form.order_id = order.id
    form.supplier_id = order.supplier_id
    form.store = db.get(Store, order.store_id) or form.store
    form.open_orders = _open_orders(db, order.store_id)
    by_line = {x.item_id: x for x in purchasing.line_statuses(db, order.id)}
    form.rows = []
    for po_line in order.lines:
        status_line = by_line[po_line.item_id]
        item = db.get(Item, po_line.item_id)
        if item is None or status_line.pending <= 0:
            continue
        row = _default_row(db, item, today)
        row.packs = str(-(-status_line.pending // item.pack_size))
        if po_line.rate_paise:
            row.rate = f"{stockfmt.paise_to_rupees(po_line.rate_paise)}"
        row.amount_paise = _row_amount(row)
        form.rows.append(row)


@router.get("/stock/receive/items", response_class=HTMLResponse)
def receive_item_suggestions(
    request: Request, db: DbSession, user: Receive, now: Now, store: str = "", q: str = ""
) -> Response:
    _stores, chosen = pick_store(db, store)
    context = medicine_lookup.suggestions(db, now, user, chosen, q)
    return render(request, "stock/_suggest.html", context | {"target": "/stock/receive/lines"})


@router.post("/stock/receive/lines", response_class=HTMLResponse)
async def receive_lines(
    request: Request, db: DbSession, user: Receive, today: Today, now: Now, add: str = "",
    remove: str = "", fill: str = "", pick: str = "",
) -> Response:  # fmt: skip
    form = await request.form()
    receive_form = read_receive_form(db, form, today)
    if pick:  # a catalogue entry or a medicine typed by hand: added to the Medicine list first
        added = medicine_lookup.from_form(db, user, receive_form.store, form, pick)
        if added.item is None:
            return medicine_lookup.refused(
                request, db, now, user, receive_form.store, target="/stock/receive/lines",
                q=formparse.text(form, "q"), added=added,
            )  # fmt: skip
        add = added.item.id
    if fill:
        _fill_from_order(db, receive_form, fill, today)
    if remove:
        receive_form.rows = [r for r in receive_form.rows if r.item.id != remove]
    if add:
        item = db.get(Item, add)
        if item is not None:
            receive_form.rows.append(_default_row(db, item, today))
    return _receive_response(request, "stock/_receive_body.html", receive_form, today)


def validate_receive(db: Session, form: ReceiveForm, today: date) -> list[services.GrnLineInput]:
    """Check the typed values; fills ``form.errors`` and per-row errors. Returns the lines."""
    if form.store is None:
        form.errors["store"] = "Choose a store."
    if not form.supplier_id:
        form.errors["supplier"] = "Choose the supplier."
    if not form.invoice_no:
        form.errors["invoice_no"] = "Enter the supplier's invoice number."
    try:
        invoice_date = stockfmt.parse_expiry(form.invoice_date)
        if invoice_date > today:
            form.errors["invoice_date"] = "The invoice date is in the future."
    except ValueError:
        invoice_date = today
        form.errors["invoice_date"] = "Enter the date as DD-MM-YYYY."
    if not form.rows:
        form.page_error = "Add at least one item from the delivery."
    lines: list[services.GrnLineInput] = []
    for row in form.rows:
        try:
            if not row.batch_no:
                raise ValueError("Enter the batch number.")
            expiry = stockfmt.parse_expiry(row.expiry)
            packs = stockfmt.parse_count(row.packs)
            free = stockfmt.parse_count(row.free or "0", minimum=0)
            mrp = stockfmt.parse_paise(row.mrp, default=0)  # optional: blank is "no MRP yet"
            rate = stockfmt.parse_paise(row.rate, default=0)
        except ValueError as error:
            row.error = str(error)
            continue
        lines.append(
            services.GrnLineInput(
                row.item.id,
                row.batch_no,
                expiry,
                packs * row.item.pack_size,
                mrp,
                rate,
                free_quantity=free * row.item.pack_size,
            )
        )
    del invoice_date
    return lines


@router.post("/stock/receive")
async def receive_save(
    request: Request, db: DbSession, user: Receive, today: Today, now: Now,
    settings: AppSettings,
) -> Response:  # fmt: skip
    form = await request.form()
    receive_form = read_receive_form(db, form, today)
    lines = validate_receive(db, receive_form, today)
    has_row_error = any(r.error for r in receive_form.rows)
    if (
        receive_form.errors
        or receive_form.page_error
        or has_row_error
        or receive_form.store is None
    ):
        receive_form.page_error = receive_form.page_error or "Fix the highlighted fields."
        return _receive_response(request, "stock/receive.html", receive_form, today, 422)
    assert receive_form.store is not None  # noqa: S101 - checked just above
    try:
        grn = services.receive_goods(
            db, store_id=receive_form.store.id, supplier_id=receive_form.supplier_id,
            supplier_invoice_no=receive_form.invoice_no,
            supplier_invoice_date=stockfmt.parse_expiry(receive_form.invoice_date),
            lines=lines, device_code=settings.device_code, actor_id=user.user_id, today=today,
            now=now, purchase_order_id=receive_form.order_id or None,
        )  # fmt: skip
        db.commit()
    except StockError as error:
        db.rollback()
        receive_form.page_error = str(error)
        return _receive_response(request, "stock/receive.html", receive_form, today, 422)
    return RedirectResponse(f"/stock/grns/{grn.id}", status_code=303)


@router.get("/stock/grns/{grn_id}", response_class=HTMLResponse)
def grn_page(request: Request, db: DbSession, _: View, today: Today, grn_id: str) -> Response:
    grn = db.get(Grn, grn_id)
    if grn is None:
        return Response("Goods received note not found.", status_code=404)
    supplier = db.get(Supplier, grn.supplier_id)
    store = db.get(Store, grn.store_id)
    order = db.get(PurchaseOrder, grn.purchase_order_id) if grn.purchase_order_id else None
    lines = [(line, db.get(Item, line.item_id), db.get(Batch, line.batch_id)) for line in grn.lines]
    total = sum(
        line.quantity // item.pack_size * line.purchase_rate_paise
        for line, item, _batch in lines
        if item is not None
    )
    return render(
        request,
        "stock/grn.html",
        {"grn": grn, "supplier": supplier, "store": store, "order": order, "lines": lines,
         "total_paise": total, "nav": "receive"},
    )  # fmt: skip
