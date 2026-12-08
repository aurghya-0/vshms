"""OPD triage from the queue (docs/OPD.md part 2): reception or a nurse records BP, pulse,
temperature, SpO2, weight and height for a patient in today's queue. Needs ``opd.triage``.

Every value is optional and none holds up the queue (owner's decision, 05-12-2026). Taking the
vitals again adds a new set that replaces the first on screen; both stay on record
(vshms.opd.consult.record_triage). The temperature is typed in the hospital's unit, the one set
for the wards (Settings → Nursing).
"""

from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData

from vshms.api.deps import DbSession, Now, require_module
from vshms.core.permissions import Principal
from vshms.nursing import vitals
from vshms.opd import consult
from vshms.opd.models import QueueToken, Status, Triage
from vshms.patients.models import Patient
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter(dependencies=[Depends(require_module("opd"))])
Triager = Annotated[Principal, Depends(require_ui("opd.triage"))]

FIELDS = ("systolic", "diastolic", "pulse", "temp", "spo2", "weight", "height")
OPEN = (Status.WAITING.value, Status.WITH_DOCTOR.value)  # vitals are taken before the doctor


def _whole(form: FormData, key: str, what: str) -> int | None:
    raw = formparse.text(form, key)
    if not raw:
        return None
    if not raw.isdigit():
        raise consult.ConsultError(f"Enter the {what} as a whole number")
    return int(raw)


def _decimal(form: FormData, key: str, what: str, example: str) -> Decimal | None:
    raw = formparse.text(form, key)
    if not raw:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation as error:
        raise consult.ConsultError(f"Enter the {what} as a number, like {example}") from error


def _reading(form: FormData, unit: str) -> consult.TriageReading:
    temp = _decimal(form, "temp", "temperature", "98.6" if unit == "F" else "37.0")
    weight = _decimal(form, "weight", "weight", "62.5")
    height = _decimal(form, "height", "height", "158")
    return consult.TriageReading(
        systolic=_whole(form, "systolic", "systolic pressure"),
        diastolic=_whole(form, "diastolic", "diastolic pressure"),
        pulse=_whole(form, "pulse", "pulse"),
        temp_c10=vitals.to_c10(temp, unit) if temp is not None else None,
        spo2=_whole(form, "spo2", "SpO2"),
        weight_g=int(weight * 1000) if weight is not None else None,
        height_mm=int(height * 10) if height is not None else None,
    )


def _number(value: object) -> str:
    return "" if value is None else str(value)


def _shown(reading: Triage | None, unit: str) -> dict[str, str]:
    """The newest set, as the form shows it."""
    if reading is None:
        return {}
    number = _number
    return {
        "systolic": number(reading.systolic), "diastolic": number(reading.diastolic),
        "pulse": number(reading.pulse), "spo2": number(reading.spo2),
        "temp": number(vitals.from_c10(reading.temp_c10, unit))
        if reading.temp_c10 is not None else "",
        "weight": f"{Decimal(reading.weight_g) / 1000:.1f}" if reading.weight_g else "",
        "height": f"{Decimal(reading.height_mm) / 10:.0f}" if reading.height_mm else "",
    }  # fmt: skip


def _page(
    request: Request, db: DbSession, token: QueueToken, *, values: dict[str, str] | None = None,
    problem: str = "", status_code: int = 200,
) -> Response:  # fmt: skip
    unit = vitals.temp_unit(db)
    patient = db.get(Patient, token.patient_id)
    latest = consult.latest_triage(db, token.id)
    return render(request, "opd/triage.html", {
        "token": token, "patient": patient, "unit": unit, "problem": problem,
        "values": values if values is not None else _shown(latest, unit), "taken": latest,
        "nav": "home",
    }, status_code=status_code)  # fmt: skip


def _token(db: DbSession, token_id: str) -> QueueToken | None:
    token = db.get(QueueToken, token_id)
    return token if token is not None and token.status in OPEN else None


@router.get("/queue/{token_id}/vitals", response_class=HTMLResponse)
def vitals_form(request: Request, db: DbSession, _: Triager, token_id: str) -> Response:
    token = _token(db, token_id)
    if token is None:
        return Response("This patient is not waiting in today's queue.", status_code=404)
    return _page(request, db, token)


@router.post("/queue/{token_id}/vitals", response_class=HTMLResponse)
async def vitals_save(
    request: Request, db: DbSession, user: Triager, now: Now, token_id: str
) -> Response:
    token = _token(db, token_id)
    if token is None:
        return Response("This patient is not waiting in today's queue.", status_code=404)
    form = await request.form()
    try:
        consult.record_triage(db, token_id=token.id, reading=_reading(form, vitals.temp_unit(db)),
                              actor_id=user.user_id, now=now)  # fmt: skip
    except consult.ConsultError as error:
        db.rollback()
        values = {key: formparse.text(form, key) for key in FIELDS}
        return _page(request, db, token, values=values, problem=str(error), status_code=422)
    db.commit()
    return RedirectResponse("/", status_code=303)
