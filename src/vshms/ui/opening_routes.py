"""Opening stock: typed in one batch at a time, or imported from a CSV file.

Typing it in (``/stock/opening/enter``): find the medicine among those already in VSHMS or in the
medicine catalogue (vshms.masters.catalogue), then type the batch, expiry, loose units and MRP.
A catalogue pick adds the medicine and its stock in one step. Same rules as a file row
(vshms.stock.opening).

The file (``/stock/opening``): choose the file, see the check, then import.

Needs both ``stock.masters`` (a row may add a new medicine) and ``stock.adjust`` (it adds stock
without a supplier's invoice). The check runs the import and rolls it back, so it shows exactly
what the import will do; the checked file travels in the page, compressed, to the import step,
where it is checked again before anything is kept.
"""

import base64
import binascii
import zlib
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from vshms.api.deps import DbSession, Now, require_module
from vshms.core.permissions import Principal
from vshms.masters import catalogue
from vshms.stock import opening, services
from vshms.stock.errors import StockError
from vshms.stock.models import DrugSchedule, Item, Store
from vshms.stock.opening import OpeningStockError
from vshms.ui import filters, formparse
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter(dependencies=[Depends(require_module("stock"))])
Masters = Annotated[Principal, Depends(require_ui("stock.masters"))]
Adjust = Annotated[Principal, Depends(require_ui("stock.adjust"))]

PAGE = "stock/opening.html"
SHOWN = 300  # rows listed on the check; the counts cover all of them
MAX_CARRIED = 900_000  # the compressed file must fit in one form field (Starlette allows 1 MB)


def _page(
    request: Request, db: DbSession, *, status_code: int = 200, **context: object
) -> Response:
    stores = services.list_stores(db, pharmacy_first=True)
    base = {"stores": stores, "nav": "opening", "result": None, "problem": "", "done": False,
            "store_id": stores[0].id if stores else "", "carried": "", "file_name": "",
            "shown": SHOWN}  # fmt: skip
    return render(request, PAGE, base | context, status_code=status_code)


def _pack(data: bytes) -> str:
    return base64.b64encode(zlib.compress(data, 9)).decode("ascii")


def _unpack(carried: str) -> bytes:
    """The file the check carried, never more than the largest file accepted."""
    try:
        unpacker = zlib.decompressobj()
        data = unpacker.decompress(base64.b64decode(carried, validate=True), opening.MAX_BYTES + 1)
    except (binascii.Error, zlib.error, ValueError) as error:
        raise OpeningStockError("The checked file was lost; choose it again") from error
    if unpacker.unconsumed_tail or not unpacker.eof:
        raise OpeningStockError("The checked file was lost; choose it again")
    return data


@router.get("/stock/opening", response_class=HTMLResponse)
def opening_page(request: Request, db: DbSession, _m: Masters, _a: Adjust) -> Response:
    return _page(request, db)


@router.get("/stock/opening/sample.csv")
def sample_file(_m: Masters, _a: Adjust) -> Response:
    return Response(
        opening.SAMPLE.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="opening-stock-sample.csv"'},
    )


@router.post("/stock/opening/check", response_class=HTMLResponse)
async def check_file(
    request: Request, db: DbSession, now: Now, user: Masters, _a: Adjust
) -> Response:
    form = await request.form()
    store_id = formparse.text(form, "store")
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return _page(request, db, status_code=422, store_id=store_id,
                     problem="Choose the CSV file to import")  # fmt: skip
    data = await upload.read(opening.MAX_BYTES + 1)
    try:
        result = opening.load_opening_stock(
            db, store_id=store_id, data=data, file_name=upload.filename, actor_id=user.user_id,
            now=now,
        )  # fmt: skip
        carried = _pack(data)
        if len(carried) > MAX_CARRIED:
            raise OpeningStockError("The file is too large to import at once; split it")
    except OpeningStockError as error:
        db.rollback()
        return _page(request, db, status_code=422, store_id=store_id, problem=str(error))
    db.rollback()  # only a check: nothing is kept
    return _page(request, db, store_id=store_id, result=result, carried=carried,
                 file_name=upload.filename)  # fmt: skip


@router.post("/stock/opening/import", response_class=HTMLResponse)
async def import_file(
    request: Request, db: DbSession, now: Now, user: Masters, _a: Adjust
) -> Response:
    form = await request.form()
    store_id = formparse.text(form, "store")
    file_name = formparse.text(form, "file_name")
    try:
        result = opening.load_opening_stock(
            db, store_id=store_id, data=_unpack(formparse.text(form, "carried")),
            file_name=file_name, actor_id=user.user_id, now=now,
        )  # fmt: skip
    except OpeningStockError as error:
        db.rollback()
        return _page(request, db, status_code=422, store_id=store_id, problem=str(error))
    db.commit()
    return _page(request, db, store_id=store_id, result=result, done=True, file_name=file_name)


# ---------------------------------------------------------------- typing it in

ENTER = "stock/opening_enter.html"
# Fields of the entry form; the same names as the file's columns.
ENTERED = ("name", "composition", "unit", "pack_size", "batch_no", "expiry", "quantity", "mrp",
           "purchase_rate", "gst_percent", "hsn_code", "schedule", "catalogue_code")  # fmt: skip


def _store(db: DbSession, store_id: str) -> tuple[list[Store], Store | None]:
    stores = services.list_stores(db, pharmacy_first=True)
    chosen = next((s for s in stores if s.id == store_id), stores[0] if stores else None)
    return stores, chosen


def _enter_page(
    request: Request, db: DbSession, now: Now, *, store_id: str = "", item_id: str = "",
    pick: int | None = None, new: bool = False, q: str = "", values: dict[str, str] | None = None,
    done: str = "", problem: str = "", status_code: int = 200,
) -> Response:  # fmt: skip
    stores, store = _store(db, store_id)
    item = db.get(Item, item_id) if item_id else None
    picked = None
    if pick is not None:
        catalogue.ensure_loaded(db, now)
        picked = catalogue.get(db, pick)
    filled = dict(values or {})
    if picked is not None and not values:
        filled = {"name": picked.brand or picked.composition, "composition": picked.composition,
                  "unit": picked.unit, "pack_size": str(picked.pack_size),
                  "catalogue_code": picked.key}  # fmt: skip
    context = {
        "stores": stores, "store": store, "item": item, "picked": picked,
        "new": new or picked is not None, "q": q, "v": filled, "schedules": list(DrugSchedule),
        "lines": (lines := opening.register(db, store.id) if store else []),
        "total_paise": sum(line.value_paise for line in lines),
        "done": done, "problem": problem, "nav": "opening",
    }  # fmt: skip
    return render(request, ENTER, context, status_code=status_code)


@router.get("/stock/opening/enter", response_class=HTMLResponse)
def enter_page(
    request: Request, db: DbSession, now: Now, _m: Masters, _a: Adjust, store: str = "",
    item: str = "", pick: int | None = None, new: str = "", q: str = "", done: str = "",
) -> Response:  # fmt: skip
    return _enter_page(request, db, now, store_id=store, item_id=item, pick=pick,
                       new=new == "1", q=q, done=done)  # fmt: skip


@router.get("/stock/opening/enter/find", response_class=HTMLResponse)
def find_medicine(
    request: Request, db: DbSession, now: Now, _m: Masters, _a: Adjust, store: str = "",
    q: str = "",
) -> Response:  # fmt: skip
    """Matches under the search box: medicines already in VSHMS first, then the catalogue."""
    _, chosen = _store(db, store)
    items, entries = [], []
    if q.strip() and chosen is not None:
        # Names that start with what was typed come before matches on the composition; the
        # catalogue leaves out what is already a medicine here (it is listed above).
        items = services.items_like(db, q, store_kind=chosen.kind, limit=8)
        catalogue.ensure_loaded(db, now)
        entries = catalogue.search(db, q, limit=8, leave_out=services.catalogue_codes_in_use(db))
    context = {"items": items, "entries": entries, "q": q, "loading": catalogue.loading()}
    return render(request, "stock/_opening_find.html", context)


@router.post("/stock/opening/enter", response_class=HTMLResponse)
async def enter_line(
    request: Request, db: DbSession, now: Now, user: Masters, _a: Adjust
) -> Response:
    form = await request.form()
    store_id = formparse.text(form, "store")
    item_id = formparse.text(form, "item")
    values = {key: formparse.text(form, key) for key in ENTERED}
    try:
        row = opening.enter_line(
            db, store_id=store_id, values=values, item_id=item_id, actor_id=user.user_id,
            now=now,
        )  # fmt: skip
    except (ValueError, StockError) as error:
        db.rollback()
        pick = formparse.text(form, "pick")
        return _enter_page(
            request, db, now, store_id=store_id, item_id=item_id,
            pick=int(pick) if pick.isdigit() else None, new=not item_id, values=values,
            problem=_capital(str(error)), status_code=422,
        )  # fmt: skip
    db.commit()
    done = f"{row.name}, batch {row.batch_no}: {filters.inr(row.quantity, 0)} added" + (
        f" (new medicine {row.item_code})" if row.new_item else ""
    )
    return RedirectResponse(
        f"/stock/opening/enter?store={store_id}&done={quote(done)}", status_code=303
    )


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]
