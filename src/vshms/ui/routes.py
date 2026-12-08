"""Pages and HTMX fragments for the reception core: login, home, registration, OPD billing.

Routes stay thin: read the request, validate, call the store or the billing maths, render.
Sign-in is real (vshms.ui.auth_routes). Patients, the queue and bills are in the database, read
and written through ``vshms.opd.reception.Reception`` (one per request).
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from vshms import __version__
from vshms.api.deps import DbSession, Now, enabled_for, require_any_module, require_module
from vshms.billing import closing
from vshms.billing import services as billing_services
from vshms.billing.services import BillingError
from vshms.core import modules
from vshms.core.auth import csrf_token
from vshms.core.clock import INDIA, now_utc
from vshms.core.permissions import Principal
from vshms.db import get_session
from vshms.i18n import LANGUAGES, request_language, t
from vshms.masters.loader import lookup_pin
from vshms.opd import revisit
from vshms.opd.reception import (
    CATEGORIES,
    BillLine,
    FormErrors,
    NewPatient,
    Patient,
    Reception,
    Status,
)
from vshms.patients import profile
from vshms.ui import billing
from vshms.ui.access import require_ui
from vshms.ui.status import device_status
from vshms.ui.templating import templates

router = APIRouter()
opd = APIRouter(dependencies=[Depends(require_module("opd"))])  # everything OPD-only
# Registering a patient: for the OPD, and for IPD billing in a hospital without the OPD module.
registration = APIRouter(dependencies=[Depends(require_any_module("opd", "ipdbill"))])

STATUS_LABELS: dict[Status, str] = {
    Status.WAITING: "Waiting",
    Status.WITH_DOCTOR: "With doctor",
    Status.TO_BILLING: "To billing",
    Status.DONE: "Done",
}


# --- helpers -----------------------------------------------------------------------------


def get_reception(request: Request, db: Annotated[Session, Depends(get_session)]) -> Reception:
    return Reception(db, request.app.state.settings, lambda: now_utc(request))


Desk = Annotated[Reception, Depends(get_reception)]


def render(
    request: Request, name: str, context: dict[str, Any], status_code: int = 200
) -> Response:
    """Render a template with the context every page shares (hospital, user, status labels)."""
    user = request.app.state.authenticate(request)
    now = now_utc(request).astimezone(INDIA)
    base = {
        "hospital_name": request.app.state.settings.hospital_name or "Your hospital",
        "user": user,
        "csrf_token": csrf_token(request),
        "lang": request_language(request),
        "languages": LANGUAGES,
        "today": now,
        "device": device_status(request, now),
        "device_code": request.app.state.settings.device_code,
        "version": __version__,
        "status_labels": STATUS_LABELS,
        "Status": Status,
        "modules": enabled_for(request),
        "can_manage_modules": user is not None and "settings.modules" in user.permissions,
        "can_view_bills": user is not None and "billing.view" in user.permissions,
        "can_close_day": user is not None and "billing.close" in user.permissions,
        # Reports: everything with reports.view; only the pharmacy tabs for pharmacists.
        "can_view_reports": user is not None
        and (
            "reports.view" in user.permissions
            or (
                "pharmacy.dispense_scheduled" in user.permissions
                and "pharmacy" in enabled_for(request)
            )
        ),
        "can_manage_people": user is not None and "admin.masters" in user.permissions,
        "can_view_audit": user is not None and "audit.view" in user.permissions,
        # Connected to the hospital's cloud sync: staff get passwords, and computers are listed.
        "online": bool(
            request.app.state.settings.online and getattr(request.app.state, "enrolled", False)
        ),
        "can_manage_masters": user is not None and "stock.masters" in user.permissions,
        # Opening stock may add a medicine and adds stock without an invoice: both are needed.
        "can_enter_opening": user is not None
        and {"stock.masters", "stock.adjust"} <= user.permissions,
    }
    return templates.TemplateResponse(request, name, {**base, **context}, status_code=status_code)


def field(form: FormData, key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


def shared_mobile(results: list[Patient]) -> tuple[str, int] | None:
    """The mobile number most results share, and how many do, when more than one patient does."""
    mobiles = [p.mobile for p in results]
    if not mobiles:
        return None
    top = max(set(mobiles), key=mobiles.count)
    return (top, mobiles.count(top)) if mobiles.count(top) > 1 else None


def home_context(store: Reception, doctor: str = "", query: str = "") -> dict[str, Any]:
    results = store.search(query) if query else []
    return {
        "rows": store.queue_rows(doctor or None),
        "counts": store.counts(),
        "doctors": store.doctors,
        "available_doctors": [d for d in store.doctors if d.available],
        "waiting_for": store.waiting_for,
        "selected_doctor": doctor,
        "query": query,
        "results": results,
        "shared": shared_mobile(results),
        "query_is_number": bool(query) and all(c.isdigit() or c == " " for c in query),
        "collected": store.collected_today(),
        "due_back": store.due_back(),
    }


# --- home: search and OPD queue ------------------------------------------------------------


@router.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    user: Annotated[Principal, Depends(require_ui("patient.view"))],
    store: Desk,
    db: DbSession,
    now: Now,
    q: str = "",
    doctor: str = "",
    registered: str = "",
    issued: str = "",
    token: str = "",
    problem: str = "",
) -> Response:
    if "opd" not in enabled_for(request):
        return RedirectResponse(modules.landing_path(enabled_for(request)), status_code=303)
    context = home_context(store, doctor, q.strip())
    uhid = registered or issued
    context["notice"] = (
        {"patient": store.get(uhid), "token": token, "registered": bool(registered)}
        if uhid
        else None
    )
    context["problem"] = problem
    # With manual closing, whoever may close is reminded of ended days left open on this computer.
    manual = "billing.close" in user.permissions and closing.policy(db).manual
    context["unclosed"] = closing.days_to_close(db, now=now) if manual else []
    return render(request, "home.html", context)


@opd.get("/queue", response_class=HTMLResponse, dependencies=[Depends(require_ui("patient.view"))])
def queue_fragment(request: Request, store: Desk, doctor: str = "") -> Response:
    return render(request, "partials/_work.html", home_context(store, doctor))


@opd.get(
    "/patients/search",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.view"))],
)
def search_fragment(request: Request, store: Desk, q: str = "", doctor: str = "") -> Response:
    return render(request, "partials/_work.html", home_context(store, doctor, q.strip()))


# --- registration -----------------------------------------------------------------------------


def duplicate_context(store: Reception, mobile: str, name: str) -> dict[str, Any]:
    """Patients already on file with this mobile, and the one that looks like the same person."""
    duplicates = store.same_mobile(mobile)
    wanted = " ".join(name.lower().split())
    same_person = next((p for p in duplicates if wanted and p.name.lower() == wanted), None)
    return {"duplicates": duplicates, "possible_duplicate": same_person}


def pin_info_for(store: Reception, pin: str) -> tuple[str, str] | None:
    """District and state for a PIN code, from the PIN directory loaded on this computer
    (``vshms masters load pincodes``). Works offline; ``None`` when the PIN is not in it."""
    return lookup_pin(store.session, pin)


def registration_context(
    store: Reception, values: dict[str, str], errors: FormErrors
) -> dict[str, Any]:
    return {
        "values": values,
        "errors": errors,
        "next_uhid": store.next_uhid(),
        "doctors": [d for d in store.doctors if d.available],
        "categories": CATEGORIES,
        "pin_info": pin_info_for(store, values.get("pin", "")),
        **duplicate_context(store, values.get("mobile", ""), values.get("name", "")),
    }


def next_step(request: Request, asked: str) -> str:
    """Where registering leads on to: the job asked for, if it is a known one. Without the OPD
    module there is no token to issue, so it always leads on to the IPD bill."""
    if "opd" not in enabled_for(request):
        return "ipd-bill"
    return asked if asked in AFTER_REGISTERING else ""


@registration.get(
    "/patients/new",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.register"))],
)
def new_patient_page(
    request: Request, store: Desk, name: str = "", mobile: str = "", then: str = ""
) -> Response:
    values = {
        "sex": "",
        "age_mode": "age",
        "age_unit": "years",
        "category": "General",
        "relation": "S/o",
    }
    then = next_step(request, then)
    values.update({"name": name, "mobile": mobile, "then": then})
    return render(request, "patients/new.html", registration_context(store, values, FormErrors()))


@opd.post("/patients/{uhid}/token", dependencies=[Depends(require_ui("queue.manage"))])
async def issue_token_for_patient(
    request: Request,
    uhid: str,
    store: Desk,
    user: Annotated[Principal, Depends(require_ui("queue.manage"))],
) -> Response:
    """Put a patient who is already on file into a doctor's queue."""
    form = await request.form()
    patient = store.get(uhid)
    doctor = store.doctor(field(form, "doctor"))
    if patient is None:
        return Response("Patient not found.", status_code=404)
    if doctor is None or not doctor.available:
        problem = "Choose a doctor to issue a token."
    elif existing := store.active_token(uhid):
        problem = f"{patient.name} is already in the queue with token {existing}."
    else:
        token = store.issue_token(uhid, doctor.name, actor_id=user.user_id)
        store.session.commit()
        return RedirectResponse(f"/?issued={uhid}&token={token}", status_code=303)
    return RedirectResponse(f"/?q={uhid}&problem={quote(problem)}", status_code=303)


@registration.get(
    "/patients/pin-lookup",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.register"))],
)
def pin_lookup(request: Request, store: Desk, pin: str = "") -> Response:
    pin = pin.strip()
    return render(request, "patients/_pin.html", {"pin": pin, "pin_info": pin_info_for(store, pin)})


@registration.get(
    "/patients/duplicate-check",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.register"))],
)
def duplicate_check(request: Request, store: Desk, mobile: str = "", name: str = "") -> Response:
    return render(request, "patients/_duplicate.html", duplicate_context(store, mobile, name))


def parse_age(
    values: dict[str, str], today: date, errors: FormErrors
) -> tuple[date | None, int | None, str]:
    """A date of birth, or a typed age with its unit (Y, M or D)."""
    if values.get("age_mode") == "dob":
        try:
            born = date.fromisoformat(values.get("dob", ""))
        except ValueError:
            errors.messages["dob"] = "Enter the date of birth."
            return None, None, "Y"
        if born > today:
            errors.messages["dob"] = "Date of birth cannot be in the future."
            return None, None, "Y"
        return born, None, "Y"
    raw = values.get("age_value", "")
    unit = {"years": "Y", "months": "M", "days": "D"}.get(values.get("age_unit", "years"), "Y")
    if not raw.isdigit() or not 0 <= int(raw) <= (120 if unit == "Y" else 1200):
        errors.messages["age_value"] = "Enter the age as a number."
        return None, None, unit
    return None, int(raw), unit


def validate_patient(
    store: Reception, values: dict[str, str]
) -> tuple[NewPatient | None, FormErrors]:
    errors = FormErrors()
    name = " ".join(values.get("name", "").split())
    if len(name) < 2:
        errors.messages["name"] = "Enter the full name."
    if values.get("sex") not in {"M", "F", "O"}:
        errors.messages["sex"] = "Choose the sex."
    dob, age_value, age_unit = parse_age(values, store.today, errors)
    mobile = "".join(c for c in values.get("mobile", "") if c.isdigit())
    if len(mobile) != 10 or mobile[0] not in "6789":
        errors.messages["mobile"] = "Enter a 10-digit mobile number."
    if values.get("category") not in CATEGORIES:
        errors.messages["category"] = "Choose a category."
    pin = values.get("pin", "")
    if pin and (not pin.isdigit() or len(pin) != 6):
        errors.messages["pin"] = "PIN code has 6 digits."
    if values.get("consent") != "on":
        errors.messages["consent"] = "Consent must be confirmed before saving."
    if values.get("action") == "token" and not store.doctor(values.get("doctor", "")):
        errors.messages["doctor"] = "Choose a doctor to issue a token."
    if errors:
        return None, errors
    found = lookup_pin(store.session, pin) if pin else None
    return (
        NewPatient(
            name=name,
            sex=values["sex"],
            mobile=mobile,
            category=values["category"],
            dob=dob,
            age_value=age_value,
            age_unit=age_unit,
            alt_mobile="".join(c for c in values.get("alt_mobile", "") if c.isdigit())[:10],
            guardian_relation=values.get("relation", "") if values.get("guardian") else "",
            guardian_name=values.get("guardian", ""),
            address=values.get("address", "")[:200],
            pin=pin,
            district=values.get("district", "")[:80] or (found[0] if found else ""),
            state=values.get("state", "")[:60] or (found[1] if found else ""),
            abha=values.get("abha", "")[:20],
        ),
        errors,
    )


# Where registering a patient may lead on to, by name (never a free address: no open redirect).
AFTER_REGISTERING = {"ipd-bill": "/ipd-bills/new?uhid={uhid}"}


@registration.post("/patients", dependencies=[Depends(require_ui("patient.register"))])
async def register_patient(
    request: Request,
    store: Desk,
    user: Annotated[Principal, Depends(require_ui("patient.register"))],
) -> Response:
    form = await request.form()
    values = {key: field(form, key) for key in form}
    values["then"] = next_step(request, values.get("then", ""))
    patient, errors = validate_patient(store, values)
    if patient is None:
        return render(
            request,
            "patients/new.html",
            registration_context(store, values, errors),
            status_code=422,
        )
    created = store.register(patient, actor_id=user.user_id)
    after = AFTER_REGISTERING.get(values.get("then", ""))
    if after:  # registered on the way to another job: straight on to it, no OPD token
        store.session.commit()
        return RedirectResponse(after.format(uhid=created.uhid), status_code=303)
    token = (
        store.issue_token(created.uhid, values["doctor"], actor_id=user.user_id)
        if values.get("action") == "token"
        else ""
    )
    store.session.commit()
    return RedirectResponse(f"/?registered={created.uhid}&token={token}", status_code=303)


# --- OPD billing -----------------------------------------------------------------------------


def parse_items(form: FormData) -> list[tuple[str, int]]:
    ids = [str(v) for v in form.getlist("sid")]
    quantities = [str(v) for v in form.getlist("qty")]
    items: list[tuple[str, int]] = []
    for index, service_id in enumerate(ids):
        raw = quantities[index] if index < len(quantities) else "1"
        items.append((service_id, int(raw) if raw.isdigit() else 1))
    return items


def bill_context(
    store: Reception,
    patient: Patient,
    items: list[tuple[str, int]],
    discount_raw: str,
    mode: str,
    received_raw: str,
    token: str = "",
    discount_reason: str = "",
) -> dict[str, Any]:
    errors = FormErrors()
    try:
        discount = billing.parse_money(discount_raw)
    except ValueError:
        discount = Decimal(0)
        errors.messages["discount"] = "Enter the discount as an amount."
    free = store.free_revisit(patient.uhid, token)
    lines: list[BillLine] = billing.build_lines(
        store, items, frozenset({revisit.CONSULT_CODE}) if free else frozenset()
    )
    sums = billing.totals(lines, discount)
    try:
        received = billing.parse_money(received_raw, default=sums.net)
    except ValueError:
        received = sums.net
        errors.messages["received"] = "Enter the amount received."
    if received > sums.net:
        errors.messages["received"] = "Received amount is more than the bill."
    return {
        "patient": patient,
        "lines": lines,
        "sums": sums,
        "discount_raw": discount_raw,
        "discount_reason": discount_reason,
        "mode": mode if mode in billing.PAYMENT_MODES else "Cash",
        "modes": billing.PAYMENT_MODES,
        "received_raw": received_raw,
        "received": received,
        "balance": sums.net - received,
        "errors": errors,
        "invoice_number": store.next_invoice_number(),
        "token": token,
        "free_revisit": free,
    }


@opd.get(
    "/billing/new",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.create"))],
)
def new_bill_page(
    request: Request, store: Desk, uhid: str = "", token: str = "", q: str = ""
) -> Response:
    patient = store.get(uhid)
    if patient is None:
        return render(
            request, "billing/pick.html", {"query": q, "results": store.search(q) if q else []}
        )
    context = bill_context(store, patient, [("consult", 1)], "", "Cash", "", token)
    return render(request, "billing/new.html", {**context, "page_error": ""})


@opd.get(
    "/billing/services",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.create"))],
)
def service_suggestions(request: Request, store: Desk, q: str = "") -> Response:
    return render(
        request, "billing/_suggest.html", {"services": store.search_services(q), "query": q}
    )


@opd.post(
    "/billing/lines",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.create"))],
)
async def update_bill_lines(
    request: Request, store: Desk, add: str = "", remove: str = ""
) -> Response:
    form = await request.form()
    patient = store.get(field(form, "uhid"))
    if patient is None:
        return Response("Patient not found.", status_code=404)
    items = [(sid, qty) for sid, qty in parse_items(form) if sid != remove]
    if add:
        items.append((add, 1))
    context = bill_context(
        store,
        patient,
        items,
        field(form, "discount"),
        field(form, "mode"),
        field(form, "received"),
        field(form, "token"),
        field(form, "discount_reason"),
    )
    return render(request, "billing/_body.html", {**context, "page_error": ""})


@opd.post("/billing", dependencies=[Depends(require_ui("billing.create"))])
async def save_bill(
    request: Request,
    store: Desk,
    user: Annotated[Principal, Depends(require_ui("billing.create"))],
) -> Response:
    form = await request.form()
    patient = store.get(field(form, "uhid"))
    if patient is None:
        return RedirectResponse("/billing/new", status_code=303)
    context = bill_context(
        store,
        patient,
        parse_items(form),
        field(form, "discount"),
        field(form, "mode"),
        field(form, "received"),
        field(form, "token"),
        field(form, "discount_reason"),
    )
    if context["sums"].discount > 0 and not context["discount_reason"].strip():
        context["errors"].messages["discount_reason"] = "Type the reason for the discount."
    if not context["lines"]:
        context["page_error"] = "Add at least one service before saving the bill."
    elif set(context["errors"].messages) == {"discount_reason"}:
        context["page_error"] = "Type the reason for the discount."
    elif context["errors"]:
        context["page_error"] = "Fix the highlighted amounts before saving."
    else:
        try:
            invoice = store.add_invoice(
                patient.uhid,
                parse_items(form),
                discount=context["sums"].discount,
                discount_reason=context["discount_reason"],
                mode=context["mode"],
                received=context["received"],
                token=context["token"],
                billed_by_id=user.user_id,
                billed_by_name=user.name,
            )
        except BillingError as error:
            context["page_error"] = t(request, str(error))
        else:
            store.session.commit()
            return RedirectResponse(f"/billing/bills/{invoice.sequence}", status_code=303)
    return render(request, "billing/new.html", context, status_code=422)


@opd.get(
    "/billing/bills/{sequence}",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.view"))],
)
def saved_bill(
    request: Request, store: Desk, sequence: str, done: str = "", problem: str = ""
) -> Response:
    invoice = store.invoice(sequence)
    patient = store.invoice_patient(sequence)
    if invoice is None or patient is None:
        return Response("Bill not found.", status_code=404)
    return render(request, "billing/bill.html", {
        "invoice": invoice, "patient": patient,
        "done": t(request, done) if done else "", "problem": t(request, problem) if problem else "",
    })  # fmt: skip


@opd.post("/billing/bills/{sequence}/cancel")
async def cancel_bill(
    request: Request,
    store: Desk,
    user: Annotated[Principal, Depends(require_ui("billing.refund"))],
    now: Now,
    sequence: str,
) -> Response:
    """Cancel a whole OPD bill with a reason (owner's decision, 08-12-2026): the money is given
    back and the counter makes a new bill for what was done. The bill itself stays as it was."""
    if store.invoice(sequence) is None:
        return Response("Bill not found.", status_code=404)
    form = await request.form()
    page = f"/billing/bills/{sequence}"
    try:
        billing_services.void_invoice(store.session, sequence, reason=field(form, "reason"),
                                      actor_id=user.user_id, now=now)  # fmt: skip
    except BillingError as error:
        store.session.rollback()
        return RedirectResponse(f"{page}?problem={quote(str(error))}", status_code=303)
    store.session.commit()
    return RedirectResponse(f"{page}?done={quote('Bill cancelled')}", status_code=303)


router.include_router(registration)
router.include_router(opd)


# After the OPD routes, so "/patients/search" and "/patients/new" are matched first.
@router.get("/patients/{uhid}", response_class=HTMLResponse)
def patient_page(
    request: Request,
    store: Desk,
    user: Annotated[Principal, Depends(require_ui("patient.view"))],
    uhid: str,
    done: str = "",
) -> Response:
    """One patient: details, OPD visits, bills and admissions. Bills need "billing.view" and
    admissions "ipd.view"; without them those parts are left out."""
    found = profile.profile(store.session, uhid, store.today)
    if found is None:
        return Response("Patient not found.", status_code=404)
    return render(request, "patients/profile.html", {
        "p": found, "can": user.permissions, "done": t(request, done) if done else "",
        "statuses": {s.value: label for s, label in STATUS_LABELS.items()},
        "local": lambda moment: moment.astimezone(INDIA),
        "modules_on": enabled_for(request),
    })  # fmt: skip
