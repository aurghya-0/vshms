"""The drug chart and MAR screens, and the dose-time settings (docs/NURSING.md, part 5).
Thin: parse, call ``vshms.nursing.drugs``, render."""

from datetime import date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from markupsafe import escape
from sqlalchemy import func, select

from vshms.api.deps import DbSession, Now, require_module
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.ipd import admissions as adm
from vshms.ipd import overview
from vshms.masters import catalogue
from vshms.nursing import drugs, fluids
from vshms.nursing.drugs import Frequency, Outcome, Route
from vshms.nursing.vitals import VitalsError
from vshms.stock import services
from vshms.stock.models import Item, StoreKind
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.handover_routes import _carry_out, clock
from vshms.ui.ipd_routes import parse_moment, room_gst
from vshms.ui.routes import render

router = APIRouter(dependencies=[Depends(require_module("ipd"))])
Viewer = Annotated[Principal, Depends(require_ui("ipd.view"))]
Charter = Annotated[Principal, Depends(require_ui("nursing.chart"))]
Transcriber = Annotated[Principal, Depends(require_ui("nursing.transcribe"))]
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]

FREQUENCY_NAMES = {
    Frequency.OD: "OD (once a day)", Frequency.BD: "BD (twice a day)",
    Frequency.TDS: "TDS (three times a day)", Frequency.QID: "QID (four times a day)",
    Frequency.HS: "HS (at bedtime)", Frequency.EVERY: "Every N hours",
    Frequency.SOS: "SOS (when needed)", Frequency.STAT: "STAT (once, now)",
}  # fmt: skip
ROUTE_NAMES = {
    Route.ORAL: "Oral", Route.IV: "IV", Route.IM: "IM", Route.SC: "SC (under the skin)",
    Route.SL: "SL (under the tongue)", Route.PR: "PR (rectal)", Route.INHALED: "Inhaled",
    Route.TOPICAL: "On the skin", Route.EYE: "Eye", Route.EAR: "Ear", Route.NASAL: "Nasal",
    Route.OTHER: "Other (see instructions)",
}  # fmt: skip
OUTCOME_NAMES = {
    Outcome.GIVEN: "Given", Outcome.HELD: "Held", Outcome.REFUSED: "Refused",
    Outcome.MISSED: "Missed",
}  # fmt: skip


def _local(moment: datetime) -> datetime:
    return adm.utc(moment).astimezone(INDIA)


def _url(admission_id: str, day: str = "") -> str:
    return f"/ipd/admissions/{admission_id}/drugs" + (f"?day={day}" if day else "")


def _moment(form_on: str, form_at: str) -> datetime:
    try:
        return parse_moment(form_on, form_at)
    except adm.AdmissionError as error:
        raise VitalsError(str(error)) from error


@router.get("/ipd/admissions/{admission_id}/drugs", response_class=HTMLResponse)
def drug_chart(
    request: Request, db: DbSession, user: Viewer, now: Now, admission_id: str, day: str = ""
) -> Response:
    found = overview.overview(db, admission_id, as_of=now, room_gst=room_gst(request))
    if found is None:
        return Response("Admission not found.", status_code=404)
    start_hour = fluids.day_start(db)
    today = fluids.chart_day(now, start_hour)
    try:
        shown = date.fromisoformat(day) if day else today
    except ValueError:
        shown = today
    local = _local(now)
    rows = drugs.mar(db, admission_id, day=shown, start_hour=start_hour, now=now)
    every = drugs.orders(db, admission_id)
    return render(request, "ipd/drugs.html", {
        "o": found, "nav": "ipd", "can": user.permissions, "local": _local, "clock": clock,
        "ready": drugs.ready(db), "rows": rows, "day": shown, "today": today,
        "before": shown - timedelta(days=1), "after": shown + timedelta(days=1),
        "starts": datetime.combine(shown, time(start_hour)), "window": drugs.window(db),
        "others": [o for o in every if o.row.id not in {r.order.row.id for r in rows}],
        "struck_doses": drugs.struck_doses(db, admission_id),
        "frequencies": FREQUENCY_NAMES, "routes": ROUTE_NAMES, "outcomes": OUTCOME_NAMES,
        "on": local.date().isoformat(), "at": local.strftime("%H:%M"), "now_utc": now,
        "done": request.query_params.get("done", ""),
        "problem": request.query_params.get("problem", ""),
    })  # fmt: skip


@router.get("/ipd/drug-names", response_class=HTMLResponse)
def drug_names(db: DbSession, now: Now, _: Transcriber, drug: str = "") -> Response:
    """Options for the drug box: the hospital's medicines first, then the catalogue."""
    names: list[str] = []
    q = drug
    if len(q.strip()) >= 2:
        typed = q.strip().lower()
        items = services.search_items(db, text=q, store_kind=StoreKind.PHARMACY, limit=50)
        items.sort(key=lambda i: (not i.name.lower().startswith(typed), i.name))
        names = [i.name for i in items[:8]]
        catalogue.ensure_loaded(db, now)
        names += [e.composition for e in catalogue.search(db, q, limit=8)]
    options = "".join(f'<option value="{escape(n)}">' for n in dict.fromkeys(names))
    return HTMLResponse(options)


def _item_id(db: DbSession, drug: str) -> str:
    """The medicine the typed name is, if exactly one pharmacy medicine has that name."""
    found = list(
        db.scalars(
            select(Item.id)
            .where(func.lower(Item.name) == " ".join(drug.split()).lower())
            .where(Item.store_kind == StoreKind.PHARMACY, Item.active.is_(True))
        )
    )
    return found[0] if len(found) == 1 else ""


@router.post("/ipd/admissions/{admission_id}/drugs")
async def transcribe(
    request: Request, db: DbSession, user: Transcriber, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    text = {k: formparse.text(form, k) for k in (
        "drug", "dose", "route", "frequency", "every", "on", "at", "end_on", "prescriber",
        "instructions")}  # fmt: skip

    def act() -> None:
        every = text["every"]
        if every and not every.isdigit():
            raise VitalsError("Every how many hours? A whole number")
        end = _moment(text["end_on"], "23:59") if text["end_on"] else None
        drugs.transcribe(
            db, admission_id=admission_id, drug=text["drug"], dose=text["dose"],
            route=text["route"], frequency=text["frequency"],
            every_hours=int(every) if every else None, start_at=_moment(text["on"], text["at"]),
            end_at=end, prescriber=text["prescriber"], instructions=text["instructions"],
            entry=adm.Entry(user.user_id, now), item_id=_item_id(db, text["drug"]),
        )  # fmt: skip

    return _carry_out(db, _url(admission_id), "Order added to the drug chart", act, "orders")


@router.post("/ipd/admissions/{admission_id}/drugs/{order_id}/stop")
async def stop_order(
    request: Request, db: DbSession, user: Transcriber, now: Now, admission_id: str,
    order_id: str,
) -> Response:  # fmt: skip
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, _url(admission_id), "Order stopped", lambda: drugs.stop(
        db, order_id=order_id, reason=reason, entry=adm.Entry(user.user_id, now)),
        "orders")  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/drugs/{order_id}/strike")
async def strike_order(
    request: Request, db: DbSession, user: Transcriber, now: Now, admission_id: str,
    order_id: str,
) -> Response:  # fmt: skip
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, _url(admission_id), "Struck out", lambda: drugs.strike_order(
        db, order_id=order_id, reason=reason, entry=adm.Entry(user.user_id, now)),
        "orders")  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/drugs/{order_id}/doses")
async def chart_dose(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str, order_id: str
) -> Response:
    form = await request.form()
    due_text, day = formparse.text(form, "due"), formparse.text(form, "day")

    def act() -> None:
        due = None
        if due_text:
            try:
                due = datetime.fromisoformat(due_text)
            except ValueError as error:
                raise VitalsError("Choose which dose this is") from error
        drugs.chart_dose(
            db, order_id=order_id, outcome=formparse.text(form, "outcome"),
            at=_moment(formparse.text(form, "on"), formparse.text(form, "at")),
            reason=formparse.text(form, "reason"), due_at=due,
            entry=adm.Entry(user.user_id, now),
        )  # fmt: skip

    return _carry_out(db, _url(admission_id, day), "Dose charted", act, "mar")


@router.post("/ipd/admissions/{admission_id}/doses/{dose_id}/strike")
async def strike_dose(
    request: Request, db: DbSession, user: Charter, now: Now, admission_id: str, dose_id: str
) -> Response:
    form = await request.form()
    reason, day = formparse.text(form, "reason"), formparse.text(form, "day")
    return _carry_out(db, _url(admission_id, day), "Struck out", lambda: drugs.strike_dose(
        db, dose_id=dose_id, reason=reason, entry=adm.Entry(user.user_id, now)),
        "mar")  # fmt: skip


# ---- settings ------------------------------------------------------------------------------------


def _minutes(text: str) -> list[int]:
    """'08:00, 20:00' as minutes after midnight; anything unreadable makes the list wrong."""
    found = []
    for part in text.replace(";", ",").split(","):
        if not part.strip():
            continue
        try:
            moment = time.fromisoformat(part.strip().zfill(5))
        except ValueError:
            return [-1]
        found.append(moment.hour * 60 + moment.minute)
    return found


@router.post("/settings/nursing/doses")
async def save_dose_times(request: Request, db: DbSession, user: Admin, now: Now) -> Response:
    form = await request.form()
    times = {f: _minutes(formparse.text(form, f"times_{f.value}")) for f in drugs.TIMED}
    window = formparse.text(form, "window")
    return _carry_out(db, "/settings/nursing", "Dose times saved", lambda: drugs.set_dose_times(
        db, times=times, window_min=int(window) if window.isdigit() else -1,
        actor_id=user.user_id, now=now), "doses")  # fmt: skip
