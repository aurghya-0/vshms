"""Medicines, items, suppliers and stores: the screen for adding and viewing them.

Held by ``stock.masters`` (the administrator by default; the administrator can give it to a
pharmacist role). Routes stay thin: read the form, call the stock service, redirect.
"""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now, require_module
from vshms.core.permissions import Principal
from vshms.masters import catalogue
from vshms.stock import services
from vshms.stock.errors import StockError
from vshms.stock.models import DrugSchedule, Item, StoreKind
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter(dependencies=[Depends(require_module("stock"))])
Masters = Annotated[Principal, Depends(require_ui("stock.masters"))]

SHOWN = 200  # items listed at once; search narrows them


def _back(done: str = "", problem: str = "") -> RedirectResponse:
    target = "/stock/masters"
    if problem:
        target += f"?problem={quote(problem)}"
    elif done:
        target += f"?done={quote(done)}"
    return RedirectResponse(target, status_code=303)


def gst_basis_points(raw: str) -> int | None:
    """A GST percentage typed by a person ('12', '2.5') as basis points. Blank means not set."""
    cleaned = raw.replace("%", "").strip()
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise ValueError("Enter the GST rate as a percentage, like 12") from error
    if not value.is_finite() or not 0 <= value <= 100:
        raise ValueError("GST rate must be between 0% and 100%")
    return int(value * 100)


def next_item_code(db: Session) -> str:
    number = db.scalar(select(func.count()).select_from(Item)) or 0
    while True:
        number += 1
        code = f"ITM-{number:05d}"
        if db.scalar(select(Item.id).where(Item.code == code)) is None:
            return code


def same_medicines(db: Session, entry: catalogue.Entry) -> list[Item]:
    """Medicines already added from this catalogue entry or with the same composition, shown as
    a warning (a second brand of the same generic is allowed)."""
    composition = entry.composition.lower()
    return [
        i for i in db.scalars(select(Item).order_by(Item.name))
        if (entry.key and i.catalogue_code == entry.key) or i.generic_name.lower() == composition
    ]  # fmt: skip


@router.get("/stock/masters/catalogue", response_class=HTMLResponse)
def catalogue_suggestions(
    request: Request, db: DbSession, _: Masters, now: Now, cq: str = ""
) -> Response:
    return render(request, "stock/_catalogue.html", {**_matches(db, cq, now), "cq": cq})


def _matches(db: Session, cq: str, now: datetime) -> dict[str, object]:
    """For the add-medicine search: the hospital's own medicines first (so a second copy is not
    added by mistake), then catalogue entries it has not added yet."""
    if not cq.strip():
        return {"own": [], "entries": []}
    catalogue.ensure_loaded(db, now)
    entries = catalogue.search(db, cq, leave_out=services.catalogue_codes_in_use(db))
    return {"own": services.items_like(db, cq), "entries": entries,
            "loading": catalogue.loading()}  # fmt: skip


@router.get("/stock/masters", response_class=HTMLResponse)
def masters_page(
    request: Request,
    db: DbSession,
    user: Masters,
    now: Now,
    q: str = "",
    done: str = "",
    problem: str = "",
    cq: str = "",
    pick: int | None = None,
    add: str = "",
) -> Response:
    picked = None
    if cq.strip() or pick is not None:
        catalogue.ensure_loaded(db, now)
        picked = catalogue.get(db, pick) if pick is not None else None
    needle = q.strip().lower()
    items = list(db.scalars(select(Item).order_by(Item.name)))
    if needle:
        items = [
            i for i in items
            if needle in i.name.lower() or needle in i.generic_name.lower()
            or needle in i.code.lower()
        ]  # fmt: skip
    context = {
        "items": items[:SHOWN],
        "total": len(items),
        "shown_limit": SHOWN,
        "q": q,
        "stores": services.list_stores(db),
        "suppliers": services.list_suppliers(db),
        "schedules": list(DrugSchedule),
        "cq": cq,
        **(_matches(db, cq, now) if picked is None else {"own": [], "entries": []}),
        "picked": picked,
        "same": same_medicines(db, picked) if picked else [],
        "done": done,
        "problem": problem,
        # Arriving from an empty screen's "Add a store" button opens that box at once.
        "open_dialog": add if add in {"store"} else "",
        "nav": "masters",
        "can_import": "stock.adjust" in user.permissions,
    }
    return render(request, "stock/masters.html", context)


@router.post("/stock/masters/items")
async def add_item(request: Request, db: DbSession, _: Masters) -> Response:
    form = await request.form()
    try:
        try:
            kind = StoreKind(formparse.text(form, "store_kind") or StoreKind.PHARMACY)
            schedule = DrugSchedule(formparse.text(form, "schedule") or DrugSchedule.NONE)
        except ValueError as error:
            raise StockError("Choose a valid store type and schedule") from error
        pack_raw = formparse.text(form, "pack_size") or "1"
        reorder_raw = formparse.text(form, "reorder_level") or "0"
        if not pack_raw.isdigit() or not reorder_raw.isdigit():
            raise StockError("Pack size and reorder level must be whole numbers")
        item = services.create_item(
            db,
            code=formparse.text(form, "code") or next_item_code(db),
            name=formparse.text(form, "name"),
            generic_name=formparse.text(form, "generic_name"),
            catalogue_code=formparse.text(form, "catalogue_code"),
            store_kind=kind,
            unit=formparse.text(form, "unit") or "piece",
            pack_size=int(pack_raw),
            hsn_code=formparse.text(form, "hsn_code"),
            gst_rate_bp=gst_basis_points(formparse.text(form, "gst_rate")),
            schedule=schedule,
            reorder_level=int(reorder_raw),
        )
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _back(problem=str(error))
    except IntegrityError:
        db.rollback()
        return _back(problem="That item code is already in use")
    return _back(done=f"{item.name} added ({item.code}).")


@router.post("/stock/masters/items/{item_id}/tax")
async def change_item_tax(
    item_id: str, request: Request, db: DbSession, user: Masters, now: Now
) -> Response:
    form = await request.form()
    try:
        item = services.set_item_tax(
            db, item_id=item_id, gst_rate_bp=gst_basis_points(formparse.text(form, "gst_rate")),
            hsn_code=formparse.text(form, "hsn_code"), actor_id=user.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _back(problem=str(error))
    return _back(done=f"{item.name}: GST and HSN saved. New sales use them.")


@router.post("/stock/masters/suppliers")
async def add_supplier(request: Request, db: DbSession, _: Masters) -> Response:
    form = await request.form()
    try:
        supplier = services.create_supplier(
            db,
            name=formparse.text(form, "name"),
            gstin=formparse.text(form, "gstin"),
            drug_licence_no=formparse.text(form, "drug_licence_no"),
            phone=formparse.text(form, "phone"),
        )
        db.commit()
    except StockError as error:
        db.rollback()
        return _back(problem=str(error))
    return _back(done=f"Supplier {supplier.name} added.")


@router.post("/stock/masters/stores")
async def add_store(request: Request, db: DbSession, _: Masters) -> Response:
    form = await request.form()
    try:
        kind = StoreKind(formparse.text(form, "kind") or StoreKind.PHARMACY)
        store = services.create_store(
            db, code=formparse.text(form, "code"), name=formparse.text(form, "name"), kind=kind
        )
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return _back(problem=str(error))
    except IntegrityError:
        db.rollback()
        return _back(problem="That store code is already in use")
    return _back(done=f"Store {store.name} added.")
