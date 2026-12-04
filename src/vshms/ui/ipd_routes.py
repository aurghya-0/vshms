"""IPD pages: the bed board, admitting a patient, and the printed bill. Every page here is behind
the IPD module switch. Routes stay thin: the rules live in ``vshms.ipd``."""

from datetime import date, datetime, time
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vshms.api.deps import DbSession, Now, Today, require_module
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.ipd import admissions as adm
from vshms.ipd import beds, bills, board, charges, deposits
from vshms.ipd.models import BillingMode
from vshms.opd import services as opd
from vshms.patients import services as patients
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.printing import SEX_WORDS, context
from vshms.ui.routes import Desk, render
from vshms.ui.stockfmt import paise_to_rupees
from vshms.ui.words import rupees_in_words

router = APIRouter(dependencies=[Depends(require_module("ipd"))])
Viewer = Annotated[Principal, Depends(require_ui("ipd.view"))]
Admitter = Annotated[Principal, Depends(require_ui("ipd.admit"))]
MODES = ("Cash", "UPI", "Card")


def entry_for(user: Principal, now: datetime, late_reason: str = "") -> adm.Entry:
    return adm.Entry(user.user_id, now, may_enter_late="ipd.enter_late" in user.permissions,
                     late_reason=late_reason)  # fmt: skip


def room_gst(request: Request) -> charges.RoomGst:
    settings = request.app.state.settings
    return charges.RoomGst(settings.ipd_room_gst_threshold_paise, settings.ipd_room_gst_rate_bp)


def parse_moment(day: str, clock: str) -> datetime:
    """A date (YYYY-MM-DD) and a time (HH:MM) typed in India, as a moment."""
    try:
        return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), tzinfo=INDIA)
    except ValueError as error:
        raise adm.AdmissionError("Enter the date and time, like 10-12-2026 and 9:30 PM") from error


# ---- the bed board ----------------------------------------------------------------------------


@router.get("/ipd", response_class=HTMLResponse)
def bed_board(request: Request, db: DbSession, user: Viewer, now: Now) -> Response:
    # No job queue yet: the day's charges for running bills are posted when the board opens.
    # Safe to repeat; it only adds what is missing.
    if bills.post_running_bills(db, entry=entry_for(user, now)):
        db.commit()
    wards = board.board(db, as_of=now)
    return render(request, "ipd/board.html", {
        "wards": wards, "nav": "ipd",
        "free": sum(w.count("free") for w in wards),
        "occupied": sum(w.count("occupied") + w.count("conflict") for w in wards),
        "conflicts": sum(w.count("conflict") for w in wards),
        "done": request.query_params.get("done", ""),
        "can_admit": "ipd.admit" in user.permissions,
    })  # fmt: skip


# ---- admitting --------------------------------------------------------------------------------


def _admit_page(
    request: Request, db: DbSession, user: Principal, now: datetime, values: dict[str, str],
    problem: str = "", status: int = 200,
) -> Response:  # fmt: skip
    local = now.astimezone(INDIA)
    defaults = {
        "admitted_on": local.date().isoformat(), "admitted_time": local.strftime("%H:%M"),
        "billing_mode": charges.settings(db).billing_mode.value, "deposit_mode": "Cash",
    }  # fmt: skip
    patient = patients.get_by_uhid(db, values.get("uhid", "")) if values.get("uhid") else None
    ctx: dict[str, Any] = {
        "nav": "ipd-admit", "values": {**defaults, **values}, "problem": problem,
        "patient": patient, "free_beds": board.free_beds(db), "doctors": opd.doctors(db),
        "modes": list(BillingMode), "pay_modes": MODES,
        "may_enter_late": "ipd.enter_late" in user.permissions,
        "may_take_deposit": "ipd.deposit" in user.permissions,
    }  # fmt: skip
    return render(request, "ipd/admit.html", ctx, status_code=status)


@router.get("/ipd/admit", response_class=HTMLResponse)
def admit_form(request: Request, db: DbSession, user: Admitter, now: Now) -> Response:
    values = {k: request.query_params.get(k, "") for k in ("bed_id", "uhid")}
    return _admit_page(request, db, user, now, {k: v for k, v in values.items() if v})


@router.get("/ipd/admit/patients", response_class=HTMLResponse)
def find_patient(request: Request, db: DbSession, user: Admitter, q: str = "") -> Response:
    current = {s.admission.patient_id for s in adm.current(db)}
    found = [(p, p.id in current) for p in patients.search(db, q, limit=8)]
    return render(request, "ipd/_patients.html", {"found": found, "query": q})


def _admit_values(form: FormData) -> dict[str, str]:
    keys = ("uhid", "bed_id", "doctor_id", "admitted_on", "admitted_time", "billing_mode",
            "late_reason", "deposit", "deposit_mode", "deposit_reference")  # fmt: skip
    return {k: formparse.text(form, k) for k in keys}


@router.post("/ipd/admit")
async def admit(
    request: Request, db: DbSession, user: Admitter, now: Now, today: Today
) -> Response:
    values = _admit_values(await request.form())
    device = request.app.state.settings.device_code
    try:
        patient = patients.get_by_uhid(db, values["uhid"])
        if patient is None:
            raise adm.AdmissionError("Choose the patient to admit")
        if not values["bed_id"]:
            raise adm.AdmissionError("Choose a bed")
        try:
            mode = BillingMode(values["billing_mode"])
        except ValueError as error:
            raise adm.AdmissionError("Choose how this stay is billed") from error
        entry = entry_for(user, now, values["late_reason"])
        admission = adm.admit(
            db, patient_id=patient.id, bed_id=values["bed_id"],
            admitted_at=parse_moment(values["admitted_on"], values["admitted_time"]),
            billing_mode=mode, entry=entry, device_code=device, today=today,
            doctor_id=values["doctor_id"] or None,
        )  # fmt: skip
        amount = beds.parse_rupees(values["deposit"], what="deposit")
        if amount and "ipd.deposit" not in user.permissions:
            raise adm.AdmissionError("You may not take deposits: leave the deposit empty")
        if amount:
            deposits.take_deposit(db, admission_id=admission.id, amount_paise=amount,
                                  mode=values["deposit_mode"], entry=entry, device_code=device,
                                  today=today, reference=values["deposit_reference"])  # fmt: skip
        db.commit()
    except (adm.AdmissionError, beds.WardError, deposits.DepositError) as error:
        db.rollback()
        return _admit_page(request, db, user, now, values, problem=str(error), status=422)
    done = f"Admitted: {admission.number}"  # no patient name: URLs reach the access log
    return RedirectResponse(f"/ipd?done={quote(done)}", status_code=303)


# ---- printing ---------------------------------------------------------------------------------


@router.get("/ipd/bills/{bill_id}/print", response_class=HTMLResponse)
def print_ipd_bill(
    request: Request, db: DbSession, store: Desk, user: Viewer, bill_id: str
) -> Response:
    found = bills.sheet(db, bill_id)
    patient = store.get(found.patient_uhid) if found else None
    if found is None or patient is None:
        return Response("Bill not found.", status_code=404)
    ctx = context(
        request, "/ipd", sheet=found, patient=patient,
        sex_word=SEX_WORDS.get(patient.sex, patient.sex),
        total_words=rupees_in_words(paise_to_rupees(found.bill.total_paise)),
    )  # fmt: skip
    return render(request, "print/ipd_bill_a4.html", ctx)
