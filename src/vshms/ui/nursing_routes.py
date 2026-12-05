"""Nursing screens (docs/NURSING.md). Thin: parse, call the nursing services, render.

Nursing works on admitted patients, so these screens are part of the IPD module.
"""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now, require_module
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.ipd import admissions as adm
from vshms.ipd import overview
from vshms.ipd.charges import RoomGst
from vshms.nursing import vitals
from vshms.nursing.news2 import Consciousness
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.ipd_routes import parse_moment, room_gst
from vshms.ui.routes import render
from vshms.ui.vitals_chart import trends

router = APIRouter(dependencies=[Depends(require_module("ipd"))])
Viewer = Annotated[Principal, Depends(require_ui("ipd.view"))]
Charter = Annotated[Principal, Depends(require_ui("nursing.chart"))]
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]
NUMBERS = ("pulse", "resp_rate", "systolic", "diastolic", "spo2", "pain", "sugar_mgdl")
FIELDS = ("on", "at", "temp", "on_oxygen", "consciousness", *NUMBERS)


def _vitals_url(admission_id: str, done: str = "", problem: str = "") -> str:
    query = f"?problem={quote(problem)}" if problem else (f"?done={quote(done)}" if done else "")
    return f"/ipd/admissions/{admission_id}/vitals{query}"


def _vitals_page(
    request: Request, db: Session, user: Principal, now: datetime, admission_id: str,
    gst: RoomGst, values: dict[str, str] | None = None, problem: str = "", status: int = 200,
) -> Response:  # fmt: skip
    found = overview.overview(db, admission_id, as_of=now, room_gst=gst)
    if found is None:
        return Response("Admission not found.", status_code=404)
    unit = vitals.temp_unit(db)
    charted = vitals.chart(db, admission_id)
    local = now.astimezone(INDIA)
    defaults = {"on": local.date().isoformat(), "at": local.strftime("%H:%M")}
    latest = next((c for c in reversed(charted) if c.struck is None), None)
    return render(request, "ipd/vitals.html", {
        "o": found, "nav": "ipd", "can": user.permissions, "unit": unit,
        "charted": list(reversed(charted)), "latest": latest,
        "trends": trends(charted, unit=unit), "shown_temp": vitals.from_c10,
        "local": lambda moment: adm.utc(moment).astimezone(INDIA),
        "scale": vitals.scale_at(vitals.scale_choices(db, admission_id), now),
        "values": {**defaults, **(values or {})}, "levels": list(Consciousness),
        "done": request.query_params.get("done", ""),
        "problem": problem or request.query_params.get("problem", ""),
    }, status_code=status)  # fmt: skip


@router.get("/ipd/admissions/{admission_id}/vitals", response_class=HTMLResponse)
def vitals_page(
    request: Request, db: DbSession, user: Viewer, now: Now, admission_id: str
) -> Response:
    return _vitals_page(request, db, user, now, admission_id, room_gst(request))


def _whole(form: FormData, key: str) -> int | None:
    raw = formparse.text(form, key)
    if not raw:
        return None
    if not raw.isdigit():
        raise vitals.VitalsError(f"Enter the {vitals.NAMES[key]} as a whole number")
    return int(raw)


def _reading(form: FormData, unit: str) -> vitals.Reading:
    temp_raw = formparse.text(form, "temp")
    try:
        temp = vitals.to_c10(Decimal(temp_raw), unit) if temp_raw else None
    except InvalidOperation as error:
        raise vitals.VitalsError("Enter the temperature as a number, like 98.6") from error
    oxygen = formparse.text(form, "on_oxygen")
    level = formparse.text(form, "consciousness")
    numbers: dict[str, Any] = {key: _whole(form, key) for key in NUMBERS}
    return vitals.Reading(
        temp_c10=temp, on_oxygen={"oxygen": True, "air": False}.get(oxygen),
        consciousness=Consciousness(level) if level in set(Consciousness) else None, **numbers,
    )  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/vitals")
async def chart_vitals(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    values = {k: formparse.text(form, k) for k in FIELDS}
    try:
        taken = parse_moment(values["on"], values["at"])
        vitals.record(db, admission_id=admission_id, reading=_reading(form, vitals.temp_unit(db)),
                      taken_at=taken, entry=adm.Entry(user.user_id, now))  # fmt: skip
        db.commit()
    except (vitals.VitalsError, adm.AdmissionError) as error:
        db.rollback()
        return _vitals_page(request, db, user, now, admission_id, room_gst(request), values,
                            str(error), 422)  # fmt: skip
    return RedirectResponse(_vitals_url(admission_id, done="Vitals charted"), status_code=303)


def _carry_out(db: Session, admission_id: str, done: str, act: Any) -> Response:
    try:
        act()
        db.commit()
    except vitals.VitalsError as error:
        db.rollback()
        return RedirectResponse(_vitals_url(admission_id, problem=str(error)), status_code=303)
    return RedirectResponse(_vitals_url(admission_id, done=done), status_code=303)


@router.post("/ipd/admissions/{admission_id}/vitals/{vitals_id}/strike")
async def strike_vitals(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str, vitals_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, admission_id, "Struck out", lambda: vitals.strike(
        db, vitals_id=vitals_id, reason=reason, entry=adm.Entry(user.user_id, now)))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/vitals/scale")
async def choose_scale(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    scale = 2 if formparse.text(form, "scale") == "2" else 1
    return _carry_out(db, admission_id, f"SpO2 scale {scale} from now", lambda: (
        vitals.choose_scale(db, admission_id=admission_id, scale=scale,
                            reason=formparse.text(form, "reason"),
                            entry=adm.Entry(user.user_id, now))
    ))  # fmt: skip


# ---- settings ------------------------------------------------------------------------------------


@router.get("/settings/nursing", response_class=HTMLResponse)
def nursing_settings(request: Request, db: DbSession, _: Admin) -> Response:
    return render(request, "settings/nursing.html", {
        "nav": "nursing-settings", "unit": vitals.temp_unit(db),
        "done": request.query_params.get("done", ""),
    })  # fmt: skip


@router.post("/settings/nursing")
async def save_nursing_settings(request: Request, db: DbSession, user: Admin, now: Now) -> Response:
    unit = formparse.text(await request.form(), "temp_unit")
    try:
        vitals.change_temp_unit(db, unit=unit, actor_id=user.user_id, now=now)
        db.commit()
    except vitals.VitalsError:
        db.rollback()
    return RedirectResponse(f"/settings/nursing?done={quote('Saved')}", status_code=303)
