"""IPD pages: the bed board, admitting a patient, and the printed bill. Every page here is behind
the IPD module switch. Routes stay thin: the rules live in ``vshms.ipd``."""

from datetime import date, datetime, time
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vshms.api.deps import DbSession, Now, Today, require_module
from vshms.billing import services as billing
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.ipd import admissions as adm
from vshms.ipd import beds, bills, board, charges, clearance, deposits, medicines, overview
from vshms.ipd.models import BillingMode, BillKind, ChargeKind, DischargeKind, IpdClearance
from vshms.opd import services as opd
from vshms.patients import services as patients
from vshms.pharmacy.services import DispenseRequest, Prescriber
from vshms.stock import queries
from vshms.stock.models import StoreKind
from vshms.stock.services import search_items
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.pharmacy_routes import pharmacy_stores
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
        "problem": request.query_params.get("problem", ""),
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


# ---- the admission page -----------------------------------------------------------------------

Charger = Annotated[Principal, Depends(require_ui("ipd.charge"))]
Cashier = Annotated[Principal, Depends(require_ui("ipd.deposit"))]
Biller = Annotated[Principal, Depends(require_ui("ipd.bill"))]
Refunder = Annotated[Principal, Depends(require_ui("billing.refund"))]
Mover = Annotated[Principal, Depends(require_ui("ipd.transfer"))]
Discharger = Annotated[Principal, Depends(require_ui("ipd.discharge"))]
Canceller = Annotated[Principal, Depends(require_ui("ipd.enter_late"))]
REFUSED = (adm.AdmissionError, charges.ChargeError, deposits.DepositError, bills.BillError,
           beds.WardError, medicines.MedicineError, clearance.ClearanceError)  # fmt: skip
DISCHARGE_KINDS = ("normal", "lama", "referred", "absconded", "death")


def _page(admission_id: str, done: str = "", problem: str = "", anchor: str = "") -> Response:
    """Back to the admission page. Messages never carry a patient's name (URLs are logged)."""
    query = f"?problem={quote(problem)}" if problem else (f"?done={quote(done)}" if done else "")
    return RedirectResponse(f"/ipd/admissions/{admission_id}{query}{anchor}", status_code=303)


def _carry_out(db: DbSession, admission_id: str, done: str, anchor: str, act: Any) -> Response:
    try:
        act()
        db.commit()
    except REFUSED as error:
        db.rollback()
        return _page(admission_id, problem=str(error), anchor=anchor)
    return _page(admission_id, done=done, anchor=anchor)


@router.get("/ipd/admissions/{admission_id}", response_class=HTMLResponse)
def admission_page(
    request: Request, db: DbSession, user: Viewer, now: Now, admission_id: str
) -> Response:
    found = overview.overview(db, admission_id, as_of=now, room_gst=room_gst(request))
    if found is None:
        return Response("Admission not found.", status_code=404)
    local = now.astimezone(INDIA)
    return render(request, "ipd/admission.html", {
        "o": found, "nav": "ipd", "can": user.permissions, "today_iso": local.date().isoformat(),
        "time_now": local.strftime("%H:%M"), "services": billing.list_services(db, limit=500),
        "free_beds": overview.transfer_beds(db), "pay_modes": MODES,
        "stores": pharmacy_stores(db),
        "clearance": (items := clearance.checklist(db, admission_id, as_of=now,
                                                   room_gst=room_gst(request))),
        "cleared": clearance.all_cleared(items), "cleared_by": clearance.cleared_by(db, items),
        "discharge_kinds": DISCHARGE_KINDS,
        "done": request.query_params.get("done", ""),
        "problem": request.query_params.get("problem", ""),
    })  # fmt: skip


def _money(form: FormData, key: str, what: str) -> int:
    return beds.parse_rupees(formparse.text(form, key), what=what, required=True)


def _quantity(form: FormData) -> int:
    raw = formparse.text(form, "qty") or "1"
    if not raw.isdigit():
        raise charges.ChargeError("Enter the quantity as a whole number")
    return int(raw)


def _on(form: FormData, key: str = "charge_date") -> date:
    try:
        return date.fromisoformat(formparse.text(form, key))
    except ValueError as error:
        raise charges.ChargeError("Enter the date of the charge") from error


@router.post("/ipd/admissions/{admission_id}/charges")
async def add_charge(
    request: Request, db: DbSession, user: Charger, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    entry = entry_for(user, now)

    def act() -> None:
        code = formparse.text(form, "service_code")
        if code:
            charges.add_service(
                db, admission_id=admission_id, service_code=code, qty=_quantity(form),
                charge_date=_on(form), entry=entry,
            )  # fmt: skip
            return
        charges.add_charge(db, admission_id=admission_id, kind=ChargeKind.OTHER,
                           description=formparse.text(form, "description"), qty=_quantity(form),
                           rate_paise=_money(form, "rate", "rate"), charge_date=_on(form),
                           entry=entry)  # fmt: skip

    return _carry_out(db, admission_id, "Charge added", "#charges", act)


@router.post("/ipd/admissions/{admission_id}/charges/{charge_id}/reverse")
async def reverse_charge(
    request: Request, db: DbSession, user: Charger, now: Now, admission_id: str, charge_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, admission_id, "Charge reversed", "#charges", lambda: (
        charges.reverse_charge(db, charge_id=charge_id, reason=reason, entry=entry_for(user, now))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/deposits")
async def take_deposit(
    request: Request, db: DbSession, user: Cashier, now: Now, today: Today, admission_id: str
) -> Response:
    form = await request.form()
    device = request.app.state.settings.device_code
    return _carry_out(db, admission_id, "Deposit received", "#money", lambda: (
        deposits.take_deposit(db, admission_id=admission_id,
                              amount_paise=_money(form, "amount", "amount"),
                              mode=formparse.text(form, "mode"), entry=entry_for(user, now),
                              device_code=device, today=today,
                              reference=formparse.text(form, "reference"))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/refunds")
async def refund(
    request: Request, db: DbSession, user: Refunder, now: Now, today: Today, admission_id: str
) -> Response:
    form = await request.form()
    device = request.app.state.settings.device_code
    return _carry_out(db, admission_id, "Refund paid", "#money", lambda: (
        deposits.refund(db, admission_id=admission_id,
                        amount_paise=_money(form, "amount", "amount"),
                        mode=formparse.text(form, "mode"), reason=formparse.text(form, "reason"),
                        entry=entry_for(user, now), device_code=device, today=today,
                        room_gst=room_gst(request), reference=formparse.text(form, "reference"))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/receipts/{receipt_id}/cancel")
async def cancel_receipt(
    request: Request, db: DbSession, user: Refunder, now: Now, admission_id: str, receipt_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, admission_id, "Receipt cancelled", "#money", lambda: (
        deposits.cancel_receipt(db, receipt_id=receipt_id, reason=reason,
                                entry=entry_for(user, now))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/bills")
async def make_bill(
    request: Request, db: DbSession, user: Biller, now: Now, today: Today, admission_id: str
) -> Response:
    form = await request.form()
    device = request.app.state.settings.device_code

    def act() -> None:
        try:
            kind = BillKind(formparse.text(form, "kind"))
        except ValueError as error:
            raise bills.BillError("Choose an interim or a final bill") from error
        bills.make_bill(db, admission_id=admission_id, kind=kind, entry=entry_for(user, now),
                        device_code=device, today=today, room_gst=room_gst(request))  # fmt: skip

    return _carry_out(db, admission_id, "Bill made", "#bills", act)


@router.post("/ipd/admissions/{admission_id}/bills/{bill_id}/cancel")
async def cancel_bill(
    request: Request, db: DbSession, user: Refunder, now: Now, admission_id: str, bill_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, admission_id, "Bill cancelled", "#bills", lambda: (
        bills.cancel_bill(db, bill_id=bill_id, reason=reason, entry=entry_for(user, now))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/transfer")
async def transfer(
    request: Request, db: DbSession, user: Mover, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    entry = entry_for(user, now, formparse.text(form, "late_reason"))
    return _carry_out(db, admission_id, "Moved to the new bed", "#stay", lambda: adm.transfer(
        db, admission_id=admission_id, bed_id=formparse.text(form, "bed_id"),
        moved_at=parse_moment(formparse.text(form, "on"), formparse.text(form, "at")),
        entry=entry,
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/discharge")
async def discharge(
    request: Request, db: DbSession, user: Discharger, now: Now, admission_id: str
) -> Response:
    form = await request.form()
    entry = entry_for(user, now, formparse.text(form, "late_reason"))

    def act() -> None:
        try:
            kind = DischargeKind(formparse.text(form, "kind"))
        except ValueError as error:
            raise adm.AdmissionError("Choose how the patient left") from error
        adm.discharge(db, admission_id=admission_id, kind=kind, entry=entry,
                      discharged_at=parse_moment(formparse.text(form, "on"),
                                                 formparse.text(form, "at")))  # fmt: skip

    return _carry_out(db, admission_id, "Discharged", "#stay", act)


@router.post("/ipd/admissions/{admission_id}/undo-transfer")
async def undo_transfer(
    request: Request, db: DbSession, user: Mover, now: Now, admission_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, admission_id, "Transfer undone", "#stay", lambda: (
        adm.undo_last_transfer(db, admission_id=admission_id, reason=reason,
                               entry=entry_for(user, now))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/undo-discharge")
async def undo_discharge(
    request: Request, db: DbSession, user: Discharger, now: Now, admission_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, admission_id, "Discharge undone", "#stay", lambda: (
        adm.undo_discharge(db, admission_id=admission_id, reason=reason,
                           entry=entry_for(user, now))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/cancel")
async def cancel_admission(
    request: Request, db: DbSession, user: Canceller, now: Now, admission_id: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    try:
        adm.cancel_admission(db, admission_id=admission_id, reason=reason,
                             entry=entry_for(user, now))  # fmt: skip
        db.commit()
    except REFUSED as error:
        db.rollback()
        return _page(admission_id, problem=str(error), anchor="#stay")
    return RedirectResponse(f"/ipd?done={quote('Admission cancelled')}", status_code=303)


# ---- medicines --------------------------------------------------------------------------------

Issuer = Annotated[Principal, Depends(require_ui("pharmacy.dispense"))]
Taker = Annotated[Principal, Depends(require_ui("pharmacy.return"))]


@router.get("/ipd/medicines/items", response_class=HTMLResponse)
def medicine_choices(
    request: Request, db: DbSession, _: Issuer, today: Today, q: str = "", store: str = ""
) -> Response:
    """Medicines matching ``q`` with what is usable in the chosen pharmacy store."""
    stores = pharmacy_stores(db)
    chosen = next((s for s in stores if s.id == store), stores[0] if stores else None)
    items = search_items(db, text=q, store_kind=StoreKind.PHARMACY, limit=8) if q.strip() else []
    usable = queries.usable_by_item(db, chosen.id, [i.id for i in items], today=today) if chosen \
        else {}  # fmt: skip
    rows = [(i, usable.get(i.id, 0), queries.latest_mrp_paise(db, i.id, today=today))
            for i in items]  # fmt: skip
    return render(request, "ipd/_medicines.html", {"rows": rows, "query": q})


@router.post("/ipd/admissions/{admission_id}/medicines")
async def issue_medicine(
    request: Request, db: DbSession, user: Issuer, now: Now, today: Today, admission_id: str
) -> Response:
    form = await request.form()
    name, reg = formparse.text(form, "prescriber_name"), formparse.text(form, "prescriber_reg")

    def act() -> None:
        raw = formparse.text(form, "quantity")
        if not raw.isdigit() or int(raw) <= 0:
            raise medicines.MedicineError("Enter how many tablets, ml or pieces were given")
        if not formparse.text(form, "item_id"):
            raise medicines.MedicineError("Choose the medicine")
        medicines.issue(
            db, admission_id=admission_id, store_id=formparse.text(form, "store_id"),
            requests=[DispenseRequest(formparse.text(form, "item_id"), int(raw))],
            charge_date=_on(form), entry=entry_for(user, now), today=today,
            may_dispense_scheduled="pharmacy.dispense_scheduled" in user.permissions,
            prescriber=Prescriber(name, reg) if name or reg else None,
            prescription_ref=formparse.text(form, "prescription_ref"),
            second_signer_id=formparse.text(form, "second_signer"),
        )  # fmt: skip

    return _carry_out(db, admission_id, "Medicine issued", "#medicines", act)


@router.post("/ipd/admissions/{admission_id}/medicines/{charge_id}/return")
async def return_medicine(
    request: Request, db: DbSession, user: Taker, now: Now, today: Today, admission_id: str,
    charge_id: str,
) -> Response:  # fmt: skip
    form = await request.form()

    def act() -> None:
        raw = formparse.text(form, "quantity")
        if not raw.isdigit() or int(raw) <= 0:
            raise medicines.MedicineError("Enter how many are coming back")
        medicines.give_back(db, charge_id=charge_id, quantity=int(raw),
                            reason=formparse.text(form, "reason"), entry=entry_for(user, now),
                            today=today)  # fmt: skip

    return _carry_out(db, admission_id, "Medicine taken back", "#medicines", act)


# ---- a whole stay entered on the discharge day --------------------------------------------------

Late = Annotated[Principal, Depends(require_ui("ipd.enter_late"))]
STAY_KEYS = ("uhid", "doctor_id", "bed_id", "admitted_on", "admitted_time", "discharged_on",
             "discharged_time", "kind", "late_reason")  # fmt: skip


def _stay_page(
    request: Request, db: DbSession, values: dict[str, str], moves: list[tuple[str, str, str]],
    problem: str = "", status: int = 200,
) -> Response:  # fmt: skip
    patient = patients.get_by_uhid(db, values.get("uhid", "")) if values.get("uhid") else None
    rows = moves + [("", "", "")] * max(0, 2 - len(moves))  # room for two moves
    return render(request, "ipd/stay.html", {
        "nav": "ipd-stay", "values": values, "moves": rows, "problem": problem,
        "patient": patient, "beds": overview.every_bed(db), "doctors": opd.doctors(db),
        "discharge_kinds": DISCHARGE_KINDS,
    }, status_code=status)  # fmt: skip


@router.get("/ipd/stay", response_class=HTMLResponse)
def stay_form(request: Request, db: DbSession, _: Late, today: Today) -> Response:
    values = {"uhid": request.query_params.get("uhid", ""), "admitted_on": "",
              "discharged_on": today.isoformat(), "kind": "normal"}  # fmt: skip
    return _stay_page(request, db, values, [])


@router.get("/ipd/stay/patients", response_class=HTMLResponse)
def find_stay_patient(request: Request, db: DbSession, _: Late, q: str = "") -> Response:
    # A past stay may belong to someone in a bed now; the service checks for overlap.
    found = [(p, False) for p in patients.search(db, q, limit=8)]
    return render(request, "ipd/_patients.html", {"found": found, "query": q})


@router.post("/ipd/stay")
async def enter_stay(
    request: Request, db: DbSession, user: Late, now: Now, today: Today
) -> Response:
    form = await request.form()
    values = {k: formparse.text(form, k) for k in STAY_KEYS}
    moves = [m for m in zip(formparse.column(form, "move_bed"), formparse.column(form, "move_on"),
                            formparse.column(form, "move_at"), strict=False) if m[0]]  # fmt: skip
    try:
        patient = patients.get_by_uhid(db, values["uhid"])
        if patient is None:
            raise adm.AdmissionError("Choose the patient")
        if not values["bed_id"]:
            raise adm.AdmissionError("Choose the bed the patient was admitted to")
        try:
            kind = DischargeKind(values["kind"])
        except ValueError as error:
            raise adm.AdmissionError("Choose how the patient left") from error
        admission = adm.enter_stay(
            db, patient_id=patient.id, kind=kind, entry=entry_for(user, now, values["late_reason"]),
            moves=[adm.Move(values["bed_id"],
                            parse_moment(values["admitted_on"], values["admitted_time"]))]
            + [adm.Move(bed, parse_moment(on, at)) for bed, on, at in moves],
            discharged_at=parse_moment(values["discharged_on"], values["discharged_time"]),
            device_code=request.app.state.settings.device_code, today=today,
            doctor_id=values["doctor_id"] or None,
        )  # fmt: skip
        db.commit()
    except adm.AdmissionError as error:
        db.rollback()
        return _stay_page(request, db, values, moves, str(error), 422)
    return _page(admission.id, done=f"Stay entered: {admission.number}", anchor="#charges")


# ---- discharge clearance and the discharge slip -------------------------------------------------

Clearer = Annotated[Principal, Depends(require_ui("ipd.clear"))]


@router.post("/ipd/admissions/{admission_id}/clearance/{item}/tick")
def tick_clearance(
    db: DbSession, user: Clearer, now: Now, admission_id: str, item: str
) -> Response:
    return _carry_out(db, admission_id, "Cleared", "#clearance", lambda: clearance.tick(
        db, admission_id=admission_id, item=item, entry=entry_for(user, now)))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/clearance/{item}/override")
async def override_clearance(
    request: Request, db: DbSession, user: Canceller, now: Now, admission_id: str, item: str
) -> Response:
    reason = formparse.text(await request.form(), "reason")
    return _carry_out(db, admission_id, "Let go with a reason", "#clearance", lambda: (
        clearance.override(db, admission_id=admission_id, item=item, reason=reason,
                           entry=entry_for(user, now), as_of=now, room_gst=room_gst(request))
    ))  # fmt: skip


@router.post("/ipd/admissions/{admission_id}/clearance/{clearance_id}/undo")
async def undo_clearance(
    request: Request, db: DbSession, user: Clearer, now: Now, admission_id: str,
    clearance_id: str,
) -> Response:  # fmt: skip
    reason = formparse.text(await request.form(), "reason")

    def act() -> None:
        row = db.get(IpdClearance, clearance_id)
        if row is not None and row.override and "ipd.enter_late" not in user.permissions:
            raise clearance.ClearanceError("Only a manager can take back a manager's decision")
        clearance.undo(db, clearance_id=clearance_id, reason=reason, entry=entry_for(user, now))

    return _carry_out(db, admission_id, "Undone", "#clearance", act)


@router.get("/ipd/admissions/{admission_id}/slip", response_class=HTMLResponse)
def discharge_slip(
    request: Request, db: DbSession, store: Desk, _: Viewer, now: Now, admission_id: str
) -> Response:
    found = overview.overview(db, admission_id, as_of=now, room_gst=room_gst(request))
    patient = store.get(found.patient.uhid) if found else None
    if found is None or patient is None:
        return Response("Admission not found.", status_code=404)
    if found.in_bed:
        return _page(admission_id, problem="Enter the discharge first", anchor="#clearance")
    items = clearance.checklist(db, admission_id, as_of=now, room_gst=room_gst(request))
    if not clearance.all_cleared(items):
        return _page(admission_id, problem="Clear every item before printing the discharge slip",
                     anchor="#clearance")  # fmt: skip
    ctx = context(request, f"/ipd/admissions/{admission_id}", o=found, patient=patient,
                  sex_word=SEX_WORDS.get(patient.sex, patient.sex), items=items,
                  names=clearance.cleared_by(db, items))  # fmt: skip
    return render(request, "print/ipd_slip_a5.html", ctx)
