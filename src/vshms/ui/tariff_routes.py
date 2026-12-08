"""IPD billing from the tariff card (docs/adr/0009): Settings → Tariff card (``admin.masters``)
and the IPD bill screen (``billing.create``). Thin: parse, call ``vshms.tariff``, render."""

import json
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from vshms.api.deps import DbSession, Now, Today, require_module
from vshms.billing import services as billing
from vshms.billing.models import PAYMENT_MODES
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.ipd import admissions as adm
from vshms.ipd import beds
from vshms.opd import services as opd
from vshms.patients import services as patients
from vshms.tariff import bills
from vshms.tariff import card as tariff
from vshms.tariff.models import TariffCharge, TariffRoom, Unit
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.ipd_routes import parse_moment, room_gst
from vshms.ui.printing import SEX_WORDS, context
from vshms.ui.routes import Desk, render
from vshms.ui.stockfmt import paise_to_rupees
from vshms.ui.words import rupees_in_words

router = APIRouter(dependencies=[Depends(require_module("ipdbill"))])
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]
Biller = Annotated[Principal, Depends(require_ui("billing.create"))]
Viewer = Annotated[Principal, Depends(require_ui("billing.view"))]
Refunder = Annotated[Principal, Depends(require_ui("billing.refund"))]
CARD = "/settings/tariff"


def _go(page: str, done: str = "", problem: str = "") -> RedirectResponse:
    if problem:
        return RedirectResponse(f"{page}?problem={quote(problem)}", status_code=303)
    return RedirectResponse(f"{page}?done={quote(done)}" if done else page, status_code=303)


def _rupees(raw: str, what: str) -> int | None:
    """Blank stays blank (no rate yet); otherwise an amount in rupees."""
    if not raw.strip():
        return None
    try:
        return beds.parse_rupees(raw, what=what)
    except beds.WardError as error:
        raise tariff.TariffError(str(error)) from error


# ---- Settings → Tariff card -------------------------------------------------------------------


@router.get(CARD, response_class=HTMLResponse)
def card_page(
    request: Request, db: DbSession, _: Admin, done: str = "", problem: str = ""
) -> Response:
    return render(request, "settings/tariff.html", {
        "card": tariff.card(db, include_off=True), "units": list(Unit), "done": done,
        "problem": problem, "nav": "tariff",
    })  # fmt: skip


def _changes(form: FormData, current: tariff.Card) -> tariff.Changes:
    room_rates = {
        (c.id, r.id): _rupees(formparse.text(form, f"r_{c.id}_{r.id}"), f"{c.name} rate")
        for c in current.room_charges
        for r in current.rooms
    }
    extras = {c.id: _rupees(formparse.text(form, f"x_{c.id}"), f"{c.name} rate")
              for c in current.extras}  # fmt: skip
    things: list[TariffRoom | TariffCharge] = [
        *current.rooms,
        *current.room_charges,
        *current.extras,
    ]
    shown = {x.id for x in things}
    used = set(formparse.column(form, "on"))
    return tariff.Changes(room_rates, extras, frozenset(shown - used))


@router.post(CARD)
async def save_card(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    try:
        changed = tariff.save(db, _changes(form, tariff.card(db, include_off=True)),
                              actor_id=admin.user_id, now=now)  # fmt: skip
        db.commit()
    except tariff.TariffError as error:
        db.rollback()
        return _go(CARD, problem=str(error))
    return _go(CARD, done="Tariff card saved" if changed else "Nothing was changed")


@router.post(f"{CARD}/start")
def start_card(db: DbSession, admin: Admin, now: Now) -> Response:
    try:
        tariff.start_from_usual(db, actor_id=admin.user_id, now=now)
        db.commit()
    except tariff.TariffError as error:
        db.rollback()
        return _go(CARD, problem=str(error))
    return _go(CARD, done="The usual particulars are on the card: type in your rates")


@router.post(f"{CARD}/rooms")
async def add_room(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    try:
        tariff.add_room(db, name=formparse.text(form, "name"),
                        icu=formparse.text(form, "icu") == "1", actor_id=admin.user_id,
                        now=now)  # fmt: skip
        db.commit()
    except tariff.TariffError as error:
        db.rollback()
        return _go(CARD, problem=str(error))
    return _go(CARD, done="Room category added")


@router.post(f"{CARD}/charges")
async def add_charge(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    try:
        tariff.add_charge(db, name=formparse.text(form, "name"),
                          unit=formparse.text(form, "unit"),
                          per_room=formparse.text(form, "per_room") == "1",
                          actor_id=admin.user_id, now=now)  # fmt: skip
        db.commit()
    except tariff.TariffError as error:
        db.rollback()
        return _go(CARD, problem=str(error))
    return _go(CARD, done="Charge added")


@router.post(f"{CARD}/import")
async def import_card(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return _go(CARD, problem="Choose the CSV file to import")
    data = await upload.read(tariff.MAX_IMPORT_BYTES + 1)
    try:
        named = tariff.import_csv(db, data, actor_id=admin.user_id, now=now)
        db.commit()
    except tariff.TariffError as error:
        db.rollback()
        return _go(CARD, problem=str(error))
    return _go(CARD, done="The file is imported: check the rates below" if named else "")


# ---- the IPD bill -----------------------------------------------------------------------------


def _card_json(current: tariff.Card, request: Request) -> str:
    """What the bill screen needs to price lines as they are typed (the server prices again)."""
    gst = room_gst(request)
    return json.dumps({
        "rooms": [{"id": r.id, "name": r.name, "icu": r.icu} for r in current.rooms],
        "roomCharges": [{"id": c.id, "name": c.name, "unit": c.unit, "rent": c.room_rent,
                         "rates": {r.id: current.rate(c.id, r.id) for r in current.rooms}}
                        for c in current.room_charges],
        "extras": [{"id": c.id, "name": c.name, "unit": c.unit, "rate": c.rate_paise}
                   for c in current.extras],
        "gst": {"limit": gst.threshold_paise, "bp": gst.rate_bp},
    })  # fmt: skip


def _bill_page(
    request: Request, db: DbSession, store: Desk, now: datetime, values: dict[str, Any],
    problem: str = "", status: int = 200,
) -> Response:  # fmt: skip
    patient = store.get(values.get("uhid", ""))
    if patient is None:
        query = values.get("q", "")
        return render(request, "tariff/pick.html", {
            "query": query, "results": store.search(query) if query else [], "nav": "ipdbill",
        })  # fmt: skip
    current = tariff.card(db)
    local = now.astimezone(INDIA)
    defaults = {"out_day": local.date().isoformat(), "out_time": local.strftime("%H:%M"),
                "in_time": "10:00", "mode": "Cash"}  # fmt: skip
    return render(request, "tariff/new.html", {
        "patient": patient, "card": current, "card_json": _card_json(current, request),
        "values": {**defaults, **values}, "modes": PAYMENT_MODES, "problem": problem,
        "doctors": [d.full_name for d in opd.doctors(db)], "nav": "ipdbill",
    }, status_code=status)  # fmt: skip


@router.get("/ipd-bills/new", response_class=HTMLResponse)
def new_bill(
    request: Request, db: DbSession, store: Desk, _: Biller, now: Now, uhid: str = "", q: str = ""
) -> Response:
    return _bill_page(request, db, store, now, {"uhid": uhid, "q": q})


def _moves(rooms: list[str], days: list[str], times: list[str]) -> list[bills.Move]:
    """Moves to another room as typed; a row left without a room or date is skipped."""
    return [
        bills.Move(room, parse_moment(day, clock or "00:00"))
        for room, day, clock in zip(rooms, days, times, strict=False)
        if room and day
    ]


@router.get("/ipd-bills/days")
def days(
    request: Request, db: DbSession, _: Biller, room_id: str = "", in_day: str = "",
    in_time: str = "", out_day: str = "", out_time: str = "",
) -> JSONResponse:  # fmt: skip
    """The days of the stay in each room, by the hospital's rule, as the dates are typed."""
    query = request.query_params
    try:
        moves = _moves(query.getlist("move_room"), query.getlist("move_day"),
                       query.getlist("move_time"))  # fmt: skip
        stay = bills.room_days(db, room_id, parse_moment(in_day, in_time),
                               parse_moment(out_day, out_time), moves)  # fmt: skip
    except (adm.AdmissionError, bills.StayBillError) as error:
        return JSONResponse({"days": 0, "rooms": [], "problem": str(error)})
    return JSONResponse({
        "days": sum(part.days for part in stay),
        "rooms": [{"id": p.room.id, "days": p.days, "first": p.first} for p in stay],
    })  # fmt: skip


def _line_rows(form: FormData) -> list[tuple[str, ...]]:
    """The bill's lines as typed. The charge column sets the count; a shorter column (a line
    with no room, a page from before moves) is filled with blanks."""
    charges = formparse.column(form, "line_charge")
    rest = [formparse.column(form, c) for c in ("line_name", "line_qty", "line_rate", "line_room")]
    return [(c, *(col[i] if i < len(col) else "" for col in rest)) for i, c in enumerate(charges)]


def _wanted(form: FormData) -> list[bills.Wanted]:
    rows = _line_rows(form)
    wanted = []
    for charge_id, name, qty, rate, room in rows:
        try:
            count = int(qty)
        except ValueError as error:
            raise bills.StayBillError(f"Type the quantity of {name} as a whole number.") from error
        try:
            paise = beds.parse_rupees(rate, what=f"rate of {name}") if rate.strip() else None
        except beds.WardError as error:
            raise bills.StayBillError(str(error)) from error
        wanted.append(bills.Wanted(charge_id, count, name, paise, room))
    return wanted


def _typed_lines(form: FormData) -> str:
    """The lines as typed, for the screen to show again with the problem."""
    rows = _line_rows(form)
    return json.dumps(
        [{"charge": c, "name": n, "qty": q, "rate": r, "room": m} for c, n, q, r, m in rows]
    )


def _typed_moves(form: FormData) -> str:
    columns = ("move_room", "move_day", "move_time")
    rows = zip(*(formparse.column(form, c) for c in columns), strict=False)
    return json.dumps([{"room": r, "day": d, "time": t} for r, d, t in rows])


@router.post("/ipd-bills/new")
async def make_bill(
    request: Request, db: DbSession, store: Desk, user: Biller, now: Now, today: Today
) -> Response:
    form = await request.form()
    keys = ("uhid", "room_id", "in_day", "in_time", "out_day", "out_time", "doctor", "discount",
            "discount_reason",
            "mode", "received")  # fmt: skip
    values = {key: formparse.text(form, key) for key in keys}
    patient = patients.get_by_uhid(db, values["uhid"]) if values["uhid"] else None
    try:
        if patient is None:
            raise bills.StayBillError("Choose the patient.")
        received = values["received"].strip()
        request_ = bills.StayRequest(
            patient_id=patient.id, room_id=values["room_id"],
            admitted_at=parse_moment(values["in_day"], values["in_time"]),
            discharged_at=parse_moment(values["out_day"], values["out_time"]),
            lines=_wanted(form), mode=values["mode"], doctor_name=values["doctor"],
            moves=_moves(formparse.column(form, "move_room"), formparse.column(form, "move_day"),
                         formparse.column(form, "move_time")),
            discount_paise=beds.parse_rupees(values["discount"], what="discount"),
            discount_reason=values["discount_reason"],
            received_paise=(beds.parse_rupees(received, what="amount received")
                            if received else None),
            billed_by_id=user.user_id, billed_by_name=user.name,
        )  # fmt: skip
        invoice = bills.make_bill(db, request_, device_code=request.app.state.settings.device_code,
                                  now=now, today=today, room_gst=room_gst(request))  # fmt: skip
        db.commit()
    except (bills.StayBillError, adm.AdmissionError, beds.WardError) as error:
        db.rollback()
        values["lines_json"] = _typed_lines(form)
        values["moves_json"] = _typed_moves(form)
        return _bill_page(request, db, store, now, values, problem=str(error), status=422)
    return RedirectResponse(f"/ipd-bills/{invoice.id}", status_code=303)


def _sheet(db: DbSession, invoice_id: str) -> bills.Sheet | None:
    return bills.sheet(db, invoice_id)


@router.get("/ipd-bills/{invoice_id}", response_class=HTMLResponse)
def saved_bill(
    request: Request, db: DbSession, _: Viewer, invoice_id: str, done: str = "", problem: str = ""
) -> Response:
    found = _sheet(db, invoice_id)
    if found is None:
        return Response("Bill not found.", status_code=404)
    return render(request, "tariff/bill.html", {
        "sheet": found, "done": done, "problem": problem, "nav": "ipdbill",
    })  # fmt: skip


@router.post("/ipd-bills/{invoice_id}/cancel")
async def cancel_bill(
    request: Request, db: DbSession, user: Refunder, now: Now, invoice_id: str
) -> Response:
    form = await request.form()
    page = f"/ipd-bills/{invoice_id}"
    if _sheet(db, invoice_id) is None:
        return Response("Bill not found.", status_code=404)
    try:
        billing.void_invoice(db, invoice_id, reason=formparse.text(form, "reason"),
                             actor_id=user.user_id, now=now)  # fmt: skip
        db.commit()
    except billing.BillingError as error:
        db.rollback()
        return _go(page, problem=str(error))
    return _go(page, done="Bill cancelled")


@router.get("/ipd-bills/{invoice_id}/print", response_class=HTMLResponse)
def print_bill(
    request: Request, db: DbSession, store: Desk, _: Viewer, invoice_id: str
) -> Response:
    found = _sheet(db, invoice_id)
    patient = store.get(found.patient.uhid) if found else None
    if found is None or patient is None:
        return Response("Bill not found.", status_code=404)
    ctx = context(
        request, f"/ipd-bills/{invoice_id}", sheet=found, patient=patient,
        sex_word=SEX_WORDS.get(patient.sex, patient.sex),
        total_words=rupees_in_words(paise_to_rupees(found.invoice.net_paise)),
    )  # fmt: skip
    return render(request, "print/stay_bill_a4.html", ctx)
