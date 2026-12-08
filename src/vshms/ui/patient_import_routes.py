"""Import the hospital's existing patient list (vshms.patients.importer), and record consent for
an imported patient at the next visit.

The import screen (``/settings/patients/import``): choose the CSV or Excel file, see the check,
then import. Needs ``admin.masters`` (a whole list at once is an administrator's job) and
``patient.register``. As with opening stock, the check runs the import and rolls it back; the
checked file travels in the page, compressed, to the import step, where it is checked again
before anything is kept.
"""

import base64
import binascii
import zlib
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from vshms.core.permissions import Principal
from vshms.patients import importer
from vshms.patients import services as patients
from vshms.patients.importer import PatientImportError
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.routes import Desk, render

router = APIRouter()
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]
Registers = Annotated[Principal, Depends(require_ui("patient.register"))]

PAGE = "patients/import.html"
SHOWN = 300  # rows listed on the check; the counts cover all of them
MAX_CARRIED = 900_000  # the compressed file must fit in one form field (Starlette allows 1 MB)


def _page(request: Request, *, status_code: int = 200, **context: object) -> Response:
    base = {"nav": "patient-import", "result": None, "problem": "", "done": False,
            "carried": "", "file_name": "", "shown": SHOWN}  # fmt: skip
    return render(request, PAGE, base | context, status_code=status_code)


def _pack(data: bytes) -> str:
    return base64.b64encode(zlib.compress(data, 9)).decode("ascii")


def _unpack(carried: str) -> bytes:
    """The file the check carried, never more than the largest file accepted."""
    try:
        unpacker = zlib.decompressobj()
        data = unpacker.decompress(base64.b64decode(carried, validate=True),
                                   importer.MAX_BYTES + 1)  # fmt: skip
    except (binascii.Error, zlib.error, ValueError) as error:
        raise PatientImportError("The checked file was lost; choose it again") from error
    if unpacker.unconsumed_tail or not unpacker.eof:
        raise PatientImportError("The checked file was lost; choose it again")
    return data


def _load(store: Desk, data: bytes, file_name: str, actor_id: str) -> importer.ImportResult:
    return importer.load_patients(
        store.session, data=data, file_name=file_name, site_code=store.settings.site_code,
        device_code=store.settings.device_code, actor_id=actor_id, now=store.utc(),
        today=store.today,
    )  # fmt: skip


@router.get("/settings/patients/import", response_class=HTMLResponse)
def import_page(request: Request, _a: Admin, _r: Registers) -> Response:
    return _page(request)


@router.get("/settings/patients/import/sample.csv")
def sample_file(_a: Admin, _r: Registers) -> Response:
    return Response(
        importer.SAMPLE.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="patients-sample.csv"'},
    )


@router.post("/settings/patients/import/check", response_class=HTMLResponse)
async def check_file(request: Request, store: Desk, user: Admin, _r: Registers) -> Response:
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return _page(request, status_code=422, problem="Choose the CSV or Excel file to import")
    data = await upload.read(importer.MAX_BYTES + 1)
    try:
        result = _load(store, data, upload.filename, user.user_id)
        carried = _pack(data)
        if len(carried) > MAX_CARRIED:
            raise PatientImportError("The file is too large to import at once; split it")
    except PatientImportError as error:
        store.session.rollback()
        return _page(request, status_code=422, problem=str(error))
    store.session.rollback()  # only a check: nothing is kept
    return _page(request, result=result, carried=carried, file_name=upload.filename)


@router.post("/settings/patients/import/import", response_class=HTMLResponse)
async def import_file(request: Request, store: Desk, user: Admin, _r: Registers) -> Response:
    form = await request.form()
    file_name = formparse.text(form, "file_name")
    try:
        data = _unpack(formparse.text(form, "carried"))
        result = _load(store, data, file_name, user.user_id)
    except PatientImportError as error:
        store.session.rollback()
        return _page(request, status_code=422, problem=str(error))
    store.session.commit()
    return _page(request, result=result, done=True, file_name=file_name)


@router.post("/patients/{uhid}/consent")
def record_consent(store: Desk, user: Registers, uhid: str) -> Response:
    """The patient (imported from a list) agreed to the consent notice at this visit."""
    patient = patients.get_by_uhid(store.session, uhid)
    if patient is None:
        return Response("Patient not found.", status_code=404)
    if patient.consent_at is None:
        patients.record_consent(store.session, patient, actor_id=user.user_id, now=store.utc())
        store.session.commit()
    return RedirectResponse(f"/patients/{quote(uhid)}?done={quote('Consent recorded')}", 303)
