"""Nursing notes, shift handover, the ward handover sheet and the shift settings
(docs/NURSING.md, part 4). Thin: parse, call ``vshms.nursing.handover``, render."""

from collections.abc import Callable
from datetime import date, datetime, time
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now, require_module
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.ipd import admissions as adm
from vshms.ipd import beds, overview
from vshms.nursing import handover
from vshms.nursing.models import NursingShift
from vshms.nursing.vitals import VitalsError
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.ipd_routes import parse_moment, room_gst
from vshms.ui.printing import context
from vshms.ui.routes import render

router = APIRouter(dependencies=[Depends(require_module("ipd"))])
Viewer = Annotated[Principal, Depends(require_ui("ipd.view"))]
Charter = Annotated[Principal, Depends(require_ui("nursing.chart"))]
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]


def _local(moment: datetime) -> datetime:
    return adm.utc(moment).astimezone(INDIA)


def clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _minute(text: str) -> int:
    try:
        moment = time.fromisoformat(text)
    except ValueError:
        return -1
    return moment.hour * 60 + moment.minute


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _redirect(url: str, done: str = "", problem: str = "", anchor: str = "") -> Response:
    query = f"problem={quote(problem)}" if problem else f"done={quote(done)}"
    joiner = "&" if "?" in url else "?"
    return RedirectResponse(
        f"{url}{joiner}{query}{'#' + anchor if anchor else ''}", status_code=303
    )


def _carry_out(
    db: Session, url: str, done: str, act: Callable[[], Any], anchor: str = ""
) -> Response:
    try:
        act()
        db.commit()
    except VitalsError as error:
        db.rollback()
        return _redirect(url, problem=str(error), anchor=anchor)
    return _redirect(url, done=done, anchor=anchor)


# ---- notes and handover for one patient ----------------------------------------------------------


@router.get("/ipd/admissions/{admission_id}/notes", response_class=HTMLResponse)
def notes_page(
    request: Request, db: DbSession, user: Viewer, now: Now, admission_id: str
) -> Response:
    found = overview.overview(db, admission_id, as_of=now, room_gst=room_gst(request))
    if found is None:
        return Response("Admission not found.", status_code=404)
    choices = _choices(handover.shifts(db), now)
    local = _local(now)
    return render(request, "ipd/notes.html", {
        "o": found, "nav": "ipd", "can": user.permissions, "local": _local, "clock": clock,
        "notes": handover.notes(db, admission_id),
        "handovers": handover.handovers(db, admission_id),
        "shift_names": _shift_names(db), "choices": choices,
        "on": local.date().isoformat(), "at": local.strftime("%H:%M"),
        "done": request.query_params.get("done", ""),
        "problem": request.query_params.get("problem", ""),
    })  # fmt: skip


def _choices(shifts: list[NursingShift], now: datetime) -> list[tuple[NursingShift, date]]:
    """The shifts a handover is likely for: the one working now, then the one before it (a
    handover is written at the end of a shift, or just after the next starts). In a gap between
    shifts, the last one that ended."""
    if not shifts:
        return []
    current = handover.shift_at(shifts, now)
    if current:
        return [current, handover.previous_shift(shifts, *current)]
    return [handover.previous_shift(shifts, shifts[0], _local(now).date())]


def _shift_names(db: Session) -> dict[str, str]:
    """Every shift's name, removed ones included, for handovers given in them."""
    return {s.id: s.name for s in db.scalars(select(NursingShift))}


def _notes_url(admission_id: str) -> str:
    return f"/ipd/admissions/{admission_id}/notes"


@router.post("/ipd/admissions/{admission_id}/notes")
async def write_note(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str
) -> Response:
    form = await request.form()

    def act() -> None:
        try:
            when = parse_moment(formparse.text(form, "on"), formparse.text(form, "at"))
        except adm.AdmissionError as error:
            raise VitalsError(str(error)) from error
        handover.write_note(db, admission_id=admission_id, text=str(form.get("text") or ""),
                            noted_at=when, entry=adm.Entry(user.user_id, now))  # fmt: skip

    return _carry_out(db, _notes_url(admission_id), "Note written", act, "notes")


@router.post("/ipd/admissions/{admission_id}/notes/{note_id}/strike")
async def strike_note(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str, note_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    entry = adm.Entry(user.user_id, now)
    return _carry_out(db, _notes_url(admission_id), "Struck out", lambda: handover.strike_note(
        db, note_id=note_id, reason=reason, entry=entry), "notes")  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/handover")
async def give_handover(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    shift_id, _, day = formparse.text(form, "shift").partition("|")
    sbar = {part: str(form.get(part) or "") for part in handover.SBAR}

    def act() -> None:
        handover.give(db, admission_id=admission_id, shift_id=shift_id,
                      shift_day=_day(day) or date.min, sbar=sbar,
                      entry=adm.Entry(user.user_id, now))  # fmt: skip

    return _carry_out(db, _notes_url(admission_id), "Handover given", act, "handover")


@router.post("/ipd/admissions/{admission_id}/handover/{handover_id}/strike")
async def strike_handover(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str, handover_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, _notes_url(admission_id), "Struck out", lambda: handover.strike_handover(
        db, handover_id=handover_id, reason=reason, entry=adm.Entry(user.user_id, now)),
        "handover")  # fmt: skip


# ---- the ward handover sheet ---------------------------------------------------------------------


@router.get("/ipd/wards/{ward_id}/handover", response_class=HTMLResponse)
def ward_handover(
    request: Request, db: DbSession, _user: Viewer, now: Now, ward_id: str, shift: str = ""
) -> Response:
    ward = next((w.ward for w in beds.wards(db) if w.ward.id == ward_id), None)
    if ward is None:
        return Response("Ward not found.", status_code=404)
    shifts = handover.shifts(db)
    if not shifts:
        return _redirect("/ipd", problem="Set the shifts in Settings → Nursing first")
    shift_id, _, day_text = shift.partition("|")
    chosen = next((s for s in shifts if s.id == shift_id), None)
    day = _day(day_text)
    if chosen is None or day is None:
        chosen, day = _choices(shifts, now)[0]
    rows = handover.ward_sheet(db, ward_id=ward_id, shift=chosen, day=day, now=now)
    before = handover.previous_shift(shifts, chosen, day)
    return render(request, "print/ward_handover.html", context(
        request, "/ipd", ward=ward, shift=chosen, day=day, rows=rows, clock=clock,
        before=before, local=_local,
    ))  # fmt: skip


# ---- shift settings ------------------------------------------------------------------------------

SETTINGS = "/settings/nursing"


@router.post("/settings/nursing/shifts")
async def add_shift(request: Request, db: DbSession, user: Admin, now: Now) -> Response:
    form = await request.form()
    name, start, end = (formparse.text(form, k) for k in ("name", "start", "end"))
    return _carry_out(db, SETTINGS, "Shift added", lambda: handover.add_shift(
        db, name=name, start=_minute(start), end=_minute(end), actor_id=user.user_id, now=now),
        "shifts")  # fmt: skip


@router.post("/settings/nursing/shifts/{shift_id}")
async def change_shift(
    request: Request, db: DbSession, user: Admin, now: Now, shift_id: str
) -> Response:
    form = await request.form()
    if formparse.text(form, "remove"):
        return _carry_out(db, SETTINGS, "Shift removed", lambda: handover.remove_shift(
            db, shift_id=shift_id, actor_id=user.user_id, now=now), "shifts")  # fmt: skip
    return _carry_out(db, SETTINGS, "Shift saved", lambda: handover.change_shift(
        db, shift_id=shift_id, name=formparse.text(form, "name"),
        start=_minute(formparse.text(form, "start")), end=_minute(formparse.text(form, "end")),
        actor_id=user.user_id, now=now), "shifts")  # fmt: skip
