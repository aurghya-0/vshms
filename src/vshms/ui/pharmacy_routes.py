"""Pharmacy counter screens: dispense a sale, show it, take part of it back.

Routes stay thin: read the form, call the pharmacy service, render. Lines live in the form
(hidden item ids and quantities) and are re-priced from the database on every change.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now, Today, require_module
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.opd import consult as consults
from vshms.opd.models import RxLine
from vshms.pharmacy import from_rx
from vshms.pharmacy import services as ph
from vshms.stock import queries
from vshms.stock.errors import StockError
from vshms.stock.models import DrugSchedule, Item, Store, StoreKind
from vshms.stock.services import search_items
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.routes import render

SHOWN = 10  # medicines listed under the counter's search box

router = APIRouter(dependencies=[Depends(require_module("pharmacy"))])

Dispenser = Annotated[Principal, Depends(require_ui("pharmacy.dispense"))]
Returner = Annotated[Principal, Depends(require_ui("pharmacy.return"))]
SCHEDULE_NOTE = {
    DrugSchedule.H: "Schedule H",
    DrugSchedule.H1: "Schedule H1",
    DrugSchedule.X: "Schedule X",
    DrugSchedule.NDPS: "Narcotic",
}


def pharmacy_stores(db: Session) -> list[Store]:
    return list(
        db.scalars(
            select(Store)
            .where(Store.kind == StoreKind.PHARMACY, Store.active.is_(True))
            .order_by(Store.code)
        )
    )


@dataclass
class Counter:
    """Everything the counter page shows. Built from the form on every change."""

    on: date
    stores: list[Store]
    store: Store | None
    lines: list[ph.QuoteLine]
    total_paise: int
    scheduled: list[Item]
    needs_second_signer: bool
    values: dict[str, str]
    errors: dict[str, str]
    page_error: str = ""
    rx: from_rx.Prescription | None = None  # the prescription being filled, if any
    picks: list[from_rx.Pick] = field(default_factory=list)


RX_FIELDS = (
    "patient_name", "patient_uhid", "patient_address", "prescriber_name", "prescriber_reg",
    "prescription_ref", "second_signer",
)  # fmt: skip


def build_counter(
    db: Session,
    form_ids: list[str],
    form_qty: list[str],
    values: dict[str, str],
    store_id: str,
    today: date,
    rx_id: str = "",
) -> Counter:
    stores = pharmacy_stores(db)
    store = next((s for s in stores if s.id == store_id), stores[0] if stores else None)
    pairs = formparse.merge_quantities(form_ids, form_qty)
    lines: list[ph.QuoteLine] = []
    if store is not None:
        lines = ph.quote_dispense(
            db, store_id=store.id,
            requests=[ph.DispenseRequest(i, q) for i, q in pairs], today=today,
        )  # fmt: skip
    scheduled = [x.item for x in lines if x.item.schedule != DrugSchedule.NONE]
    counter = Counter(
        on=today,
        stores=stores,
        store=store,
        lines=lines,
        total_paise=sum(x.amount_paise for x in lines if not x.short),
        scheduled=scheduled,
        needs_second_signer=any(i.schedule == DrugSchedule.NDPS for i in scheduled),
        values=values,
        errors={},
    )
    rx = from_rx.get(db, rx_id) if rx_id else None
    if rx is not None and store is not None:
        counter.rx, counter.picks = rx, from_rx.picks(db, rx, store_id=store.id, today=today)
        filled = {
            "patient_name": rx.patient.name, "patient_uhid": rx.patient.uhid,
            "patient_address": rx.patient.address,
            "prescriber_name": rx.doctor.full_name if rx.doctor else "",
            "prescriber_reg": rx.prescriber_reg, "prescription_ref": rx.reference,
        }  # fmt: skip
        for name, value in filled.items():
            values[name] = values.get(name) or value
    return counter


def _values(form: Any) -> dict[str, str]:
    return {name: formparse.text(form, name) for name in RX_FIELDS}


def _how(line: RxLine) -> str:
    """How to take a prescribed medicine, in English, for the pharmacist."""
    return " · ".join(consults.instructions(line, lambda text: text))


def _counter_response(request: Request, name: str, counter: Counter, status: int = 200) -> Response:
    ctx = {"c": counter, "schedule_note": SCHEDULE_NOTE, "nav": "pharmacy", "how": _how}
    return render(request, name, ctx, status)


@router.get("/pharmacy", response_class=HTMLResponse)
def counter_page(
    request: Request, db: DbSession, _: Dispenser, today: Today, rx: str = ""
) -> Response:
    """The counter; ``?rx=<consultation id>`` fills it from that signed prescription."""
    blank = {n: "" for n in RX_FIELDS}
    counter = build_counter(db, [], [], blank, "", today, rx)
    if rx and counter.rx is None and counter.store is not None:
        return Response("Prescription not found.", status_code=404)
    if counter.picks:
        chosen = [p for p in counter.picks if p.item is not None]
        counter = build_counter(
            db, [p.item.id for p in chosen if p.item], [str(p.quantity) for p in chosen], blank,
            "", today, rx,
        )  # fmt: skip
    return _counter_response(request, "pharmacy/counter.html", counter)


@router.get("/pharmacy/prescriptions", response_class=HTMLResponse)
def prescriptions_page(request: Request, db: DbSession, _: Dispenser, today: Today) -> Response:
    """Today's signed OPD prescriptions, to fill a sale from one (docs/OPD.md part 5)."""
    ctx = {"rows": from_rx.signed_on(db, today), "today": today, "nav": "prescriptions"}
    return render(request, "pharmacy/prescriptions.html", ctx)


@router.get("/pharmacy/items", response_class=HTMLResponse)
def item_suggestions(
    request: Request, db: DbSession, _: Dispenser, today: Today, q: str = "", store: str = ""
) -> Response:
    stores = pharmacy_stores(db)
    chosen = next((s for s in stores if s.id == store), stores[0] if stores else None)
    found = search_items(db, text=q, store_kind=StoreKind.PHARMACY, limit=60) if q.strip() else []
    usable = (
        queries.usable_by_item(db, chosen.id, [i.id for i in found], today=today) if chosen else {}
    )
    # Searching a composition lists its alternatives: those that can be sold now come first, then
    # names starting with what was typed.
    first = q.strip().lower()
    found.sort(
        key=lambda i: (usable.get(i.id, 0) <= 0, not i.name.lower().startswith(first), i.name)
    )
    items = found[:SHOWN]
    nexts = (
        queries.next_batch_by_item(db, chosen.id, [i.id for i in items], today=today)
        if chosen
        else {}
    )
    rows = [
        (
            i,
            usable.get(i.id, 0),
            # The price the sale will charge: the next batch's; with nothing in stock, a hint.
            nexts[i.id].mrp_paise
            if i.id in nexts
            else queries.latest_mrp_paise(db, i.id, today=today),
            nexts.get(i.id),
        )
        for i in items
    ]
    return render(
        request,
        "pharmacy/_suggest.html",
        {"rows": rows, "query": q, "schedule_note": SCHEDULE_NOTE},
    )


@router.post("/pharmacy/lines", response_class=HTMLResponse)
async def update_lines(
    request: Request, db: DbSession, _: Dispenser, today: Today, add: str = "", remove: str = ""
) -> Response:
    form = await request.form()
    ids = [i for i in formparse.column(form, "iid") if i != remove]
    qty = [
        q
        for i, q in zip(formparse.column(form, "iid"), formparse.column(form, "qty"), strict=False)
        if i != remove
    ]
    if add:
        ids.append(add)
        qty.append("1")
    counter = build_counter(db, ids, qty, _values(form), formparse.text(form, "store"), today,
                            formparse.text(form, "rx"))  # fmt: skip
    return _counter_response(request, "pharmacy/_body.html", counter)


@router.post("/pharmacy/dispense")
async def dispense(
    request: Request, db: DbSession, user: Dispenser, today: Today, now: Now
) -> Response:
    form = await request.form()
    values = _values(form)
    counter = build_counter(
        db, formparse.column(form, "iid"), formparse.column(form, "qty"), values,
        formparse.text(form, "store"), today, formparse.text(form, "rx"),
    )  # fmt: skip
    if counter.store is None or not counter.lines:
        counter.page_error = "Add at least one medicine before dispensing."
        return _counter_response(request, "pharmacy/counter.html", counter, 422)
    patient = (
        ph.PatientRef(values["patient_uhid"] or "walk-in", values["patient_name"],
                      values["patient_address"])
        if values["patient_name"] else None
    )  # fmt: skip
    prescriber = (
        ph.Prescriber(values["prescriber_name"], values["prescriber_reg"])
        if values["prescriber_name"] or values["prescriber_reg"] else None
    )  # fmt: skip
    try:
        sale = ph.dispense(
            db, store_id=counter.store.id,
            requests=[ph.DispenseRequest(x.item.id, x.quantity) for x in counter.lines],
            pharmacist_id=user.user_id, today=today, now=now, patient=patient,
            prescriber=prescriber, prescription_ref=values["prescription_ref"],
            second_signer_id=values["second_signer"],
            may_dispense_scheduled="pharmacy.dispense_scheduled" in user.permissions,
        )  # fmt: skip
        if counter.rx is not None:
            from_rx.mark_given(db, counter.rx, dispense_id=sale.dispense_id,
                               actor_id=user.user_id, now=now)  # fmt: skip
        db.commit()
    except StockError as error:
        db.rollback()
        counter = build_counter(
            db, formparse.column(form, "iid"), formparse.column(form, "qty"), values,
            formparse.text(form, "store"), today, formparse.text(form, "rx"),
        )  # fmt: skip
        counter.page_error = str(error)
        return _counter_response(request, "pharmacy/counter.html", counter, 422)
    return RedirectResponse(f"/pharmacy/sales/{sale.dispense_id}", status_code=303)


@router.get("/pharmacy/sales/{dispense_id}", response_class=HTMLResponse)
def sale_page(
    request: Request,
    db: DbSession,
    _: Dispenser,
    today: Today,
    dispense_id: str,
    returned: str = "",
    problem: str = "",
) -> Response:
    lines = ph.sale_lines(db, dispense_id)
    if not lines:
        return Response("Sale not found.", status_code=404)
    return render(
        request,
        "pharmacy/sale.html",
        {
            "lines": lines,
            "dispense_id": dispense_id,
            "total_paise": sum(x.amount_paise for x in lines),
            "returned": returned,
            "problem": problem,
            "when": lines[0].when.astimezone(INDIA),
            "rx": from_rx.for_sale(db, dispense_id),
            "nav": "pharmacy",
        },
    )


@router.post("/pharmacy/returns")
async def return_sale(
    request: Request, db: DbSession, user: Returner, today: Today, now: Now
) -> Response:
    form = await request.form()
    movement_id = formparse.text(form, "movement")
    dispense_id = formparse.text(form, "sale")
    try:
        quantity = int(formparse.text(form, "quantity") or "0")
        movement = ph.return_sale(
            db, sale_movement_id=movement_id, quantity=quantity,
            reason=formparse.text(form, "reason"), pharmacist_id=user.user_id, today=today,
            now=now,
        )  # fmt: skip
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        message = str(error) if isinstance(error, StockError) else "Enter how many to take back."
        return RedirectResponse(
            f"/pharmacy/sales/{dispense_id}?problem={quote(message)}", status_code=303
        )
    return RedirectResponse(
        f"/pharmacy/sales/{dispense_id}?returned={movement.quantity}", status_code=303
    )
