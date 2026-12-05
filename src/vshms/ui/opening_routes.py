"""Import opening stock from a CSV file: choose the file, see the check, then import.

Needs both ``stock.masters`` (a row may add a new medicine) and ``stock.adjust`` (it adds stock
without a supplier's invoice). The check runs the import and rolls it back, so it shows exactly
what the import will do; the checked file travels in the page, compressed, to the import step,
where it is checked again before anything is kept.
"""

import base64
import binascii
import zlib
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from starlette.datastructures import UploadFile

from vshms.api.deps import DbSession, Now, require_module
from vshms.core.permissions import Principal
from vshms.stock import opening, services
from vshms.stock.opening import OpeningStockError
from vshms.ui import formparse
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
    base = {"stores": stores, "nav": "masters", "result": None, "problem": "", "done": False,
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
