"""Nursing screens (docs/NURSING.md). Thin: parse, call the nursing services, render.

Nursing works on admitted patients, so these screens are part of the IPD module.
"""

from datetime import date, datetime, timedelta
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
from vshms.nursing import drugs, fluids, handover, vitals
from vshms.nursing.news2 import Consciousness
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.handover_routes import clock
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


# ---- intake and output ---------------------------------------------------------------------------


def _fluids_url(
    admission_id: str, day: date | None = None, done: str = "", problem: str = ""
) -> str:
    query = [f"day={day.isoformat()}"] if day else []
    query += [f"problem={quote(problem)}"] if problem else ([f"done={quote(done)}"] if done else [])
    return f"/ipd/admissions/{admission_id}/fluids" + ("?" + "&".join(query) if query else "")


def _fluids_page(
    request: Request, db: Session, user: Principal, now: datetime, admission_id: str,
    day: date | None = None, values: dict[str, str] | None = None, problem: str = "",
    status: int = 200,
) -> Response:  # fmt: skip
    found = overview.overview(db, admission_id, as_of=now, room_gst=room_gst(request))
    if found is None:
        return Response("Admission not found.", status_code=404)
    start = fluids.day_start(db)
    today = fluids.chart_day(now, start)
    shown = day or today
    local = now.astimezone(INDIA)
    defaults = {"on": local.date().isoformat(), "at": local.strftime("%H:%M")}
    return render(request, "ipd/fluids.html", {
        "o": found, "nav": "ipd", "can": user.permissions, "b": fluids.balance(db, admission_id,
        shown, start), "today": today, "previous": shown - timedelta(days=1),
        "next": shown + timedelta(days=1) if shown < today else None,
        "intake": fluids.INTAKE, "output": fluids.OUTPUT, "unmeasured": fluids.MAY_BE_UNMEASURED,
        "values": {**defaults, **(values or {})},
        "local": lambda moment: adm.utc(moment).astimezone(INDIA),
        "done": request.query_params.get("done", ""),
        "problem": problem or request.query_params.get("problem", ""),
    }, status_code=status)  # fmt: skip


@router.get("/ipd/admissions/{admission_id}/fluids", response_class=HTMLResponse)
def fluids_page(
    request: Request, db: DbSession, user: Viewer, now: Now, admission_id: str, day: str = ""
) -> Response:
    try:
        shown = date.fromisoformat(day) if day else None
    except ValueError:
        shown = None
    return _fluids_page(request, db, user, now, admission_id, shown)


@router.post("/ipd/admissions/{admission_id}/fluids")
async def chart_fluid(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    values = {k: formparse.text(form, k) for k in ("kind", "ml", "note", "on", "at")}
    try:
        if values["kind"] not in set(fluids.Kind):
            raise vitals.VitalsError("Choose what it was")
        if values["ml"] and not values["ml"].isdigit():
            raise vitals.VitalsError("Enter the amount in ml as a whole number")
        when = parse_moment(values["on"], values["at"])
        fluids.record(db, admission_id=admission_id, kind=fluids.Kind(values["kind"]),
                      volume_ml=int(values["ml"]) if values["ml"] else None, at=when,
                      note=values["note"], entry=adm.Entry(user.user_id, now))  # fmt: skip
        db.commit()
    except (vitals.VitalsError, adm.AdmissionError) as error:
        db.rollback()
        return _fluids_page(request, db, user, now, admission_id, None, values, str(error), 422)
    day = fluids.chart_day(when, fluids.day_start(db))
    return RedirectResponse(_fluids_url(admission_id, day, done="Charted"), status_code=303)


@router.post("/ipd/admissions/{admission_id}/fluids/{fluid_id}/strike")
async def strike_fluid(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str, fluid_id: str
) -> Response:
    form = await request.form()
    try:
        day = date.fromisoformat(formparse.text(form, "day"))
    except ValueError:
        day = None
    try:
        fluids.strike(db, fluid_id=fluid_id, reason=formparse.text(form, "reason"),
                      entry=adm.Entry(user.user_id, now))  # fmt: skip
        db.commit()
    except vitals.VitalsError as error:
        db.rollback()
        return RedirectResponse(_fluids_url(admission_id, day, problem=str(error)), status_code=303)
    return RedirectResponse(_fluids_url(admission_id, day, done="Struck out"), status_code=303)


# ---- settings ------------------------------------------------------------------------------------


@router.get("/settings/nursing", response_class=HTMLResponse)
def nursing_settings(request: Request, db: DbSession, _: Admin) -> Response:
    return render(request, "settings/nursing.html", {
        "nav": "nursing-settings", "unit": vitals.temp_unit(db), "day_start": fluids.day_start(db),
        "shifts": handover.shifts(db), "clock": clock,
        "dose_times": {f: ", ".join(clock(m) for m in ms)
                       for f, ms in drugs.dose_times(db).items()},
        "dose_window": drugs.window(db), "timed": drugs.TIMED,
        "done": request.query_params.get("done", ""),
        "problem": request.query_params.get("problem", ""),
    })  # fmt: skip


@router.post("/settings/nursing")
async def save_nursing_settings(request: Request, db: DbSession, user: Admin, now: Now) -> Response:
    form = await request.form()
    hour = formparse.text(form, "day_start_hour")
    try:
        vitals.change_temp_unit(db, unit=formparse.text(form, "temp_unit"), actor_id=user.user_id,
                                now=now)  # fmt: skip
        if hour:
            fluids.change_day_start(db, hour=int(hour) if hour.isdigit() else -1,
                                    actor_id=user.user_id, now=now)  # fmt: skip
        db.commit()
    except vitals.VitalsError as error:
        db.rollback()
        return RedirectResponse(f"/settings/nursing?problem={quote(str(error))}", status_code=303)
    return RedirectResponse(f"/settings/nursing?done={quote('Saved')}", status_code=303)
