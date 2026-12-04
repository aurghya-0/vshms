"""Pages and HTMX fragments for the reception core: login, home, registration, OPD billing.

Routes stay thin: read the request, validate, call the store or the billing maths, render.
Sign-in is real (vshms.ui.auth_routes); the patient and billing data is still the in-memory demo
store until tasks B6 and C6 (see vshms.ui.demo).
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import OperationalError

from vshms.api.deps import enabled_for, require_module
from vshms.core import modules
from vshms.core.auth import csrf_token
from vshms.core.permissions import Principal
from vshms.i18n import LANGUAGES, request_language
from vshms.masters.loader import lookup_pin
from vshms.ui import billing
from vshms.ui.access import require_ui
from vshms.ui.demo import (
    CATEGORIES,
    PIN_DIRECTORY,
    BillLine,
    DemoStore,
    FormErrors,
    NewPatient,
    Patient,
    Status,
)
from vshms.ui.templating import templates

router = APIRouter()
opd = APIRouter(dependencies=[Depends(require_module("opd"))])  # everything OPD-only

STATUS_LABELS: dict[Status, str] = {
    Status.WAITING: "Waiting",
    Status.WITH_DOCTOR: "With doctor",
    Status.TO_BILLING: "To billing",
    Status.DONE: "Done",
}


# --- helpers -----------------------------------------------------------------------------


def store_of(request: Request) -> DemoStore:
    store: DemoStore = request.app.state.demo
    return store


def render(
    request: Request, name: str, context: dict[str, Any], status_code: int = 200
) -> Response:
    """Render a template with the context every page shares (hospital, user, status labels)."""
    store = store_of(request)
    user = request.app.state.authenticate(request)
    base = {
        "hospital_name": request.app.state.settings.hospital_name or "Your hospital",
        "user": user,
        "csrf_token": csrf_token(request),
        "lang": request_language(request),
        "languages": LANGUAGES,
        "today": store.clock(),
        "device": store.device,
        "status_labels": STATUS_LABELS,
        "Status": Status,
        "modules": enabled_for(request),
        "can_manage_modules": user is not None and "settings.modules" in user.permissions,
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


def home_context(store: DemoStore, doctor: str = "", query: str = "") -> dict[str, Any]:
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
    }


# --- home: search and OPD queue ------------------------------------------------------------


@router.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    _: Annotated[Principal, Depends(require_ui("patient.view"))],
    q: str = "",
    doctor: str = "",
    registered: str = "",
    issued: str = "",
    token: str = "",
    problem: str = "",
) -> Response:
    if "opd" not in enabled_for(request):
        return RedirectResponse(modules.landing_path(enabled_for(request)), status_code=303)
    store = store_of(request)
    context = home_context(store, doctor, q.strip())
    uhid = registered or issued
    context["notice"] = (
        {"patient": store.get(uhid), "token": token, "registered": bool(registered)}
        if uhid
        else None
    )
    context["problem"] = problem
    return render(request, "home.html", context)


@opd.get("/queue", response_class=HTMLResponse, dependencies=[Depends(require_ui("patient.view"))])
def queue_fragment(request: Request, doctor: str = "") -> Response:
    return render(request, "partials/_work.html", home_context(store_of(request), doctor))


@opd.get(
    "/patients/search",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.view"))],
)
def search_fragment(request: Request, q: str = "", doctor: str = "") -> Response:
    return render(
        request, "partials/_work.html", home_context(store_of(request), doctor, q.strip())
    )


# --- registration -----------------------------------------------------------------------------


def duplicate_context(store: DemoStore, mobile: str, name: str) -> dict[str, Any]:
    """Patients already on file with this mobile, and the one that looks like the same person."""
    duplicates = store.same_mobile(mobile)
    wanted = " ".join(name.lower().split())
    same_person = next((p for p in duplicates if wanted and p.name.lower() == wanted), None)
    return {"duplicates": duplicates, "possible_duplicate": same_person}


def pin_info_for(request: Request, pin: str) -> tuple[str, str] | None:
    """District and state for a PIN code: the loaded directory first (offline), then the demo
    sample. A database that has no directory yet falls back to the sample."""
    try:
        with request.app.state.session_factory() as db:
            found = lookup_pin(db, pin)
    except OperationalError:
        found = None
    return found or PIN_DIRECTORY.get(pin)


def registration_context(
    request: Request, store: DemoStore, values: dict[str, str], errors: FormErrors
) -> dict[str, Any]:
    return {
        "values": values,
        "errors": errors,
        "next_uhid": store.next_uhid(),
        "doctors": [d for d in store.doctors if d.available],
        "categories": CATEGORIES,
        "pin_info": pin_info_for(request, values.get("pin", "")),
        **duplicate_context(store, values.get("mobile", ""), values.get("name", "")),
    }


@opd.get(
    "/patients/new",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.register"))],
)
def new_patient_page(request: Request, name: str = "", mobile: str = "") -> Response:
    values = {
        "sex": "",
        "age_mode": "age",
        "age_unit": "years",
        "category": "General",
        "relation": "S/o",
    }
    values.update({"name": name, "mobile": mobile})
    return render(
        request,
        "patients/new.html",
        registration_context(request, store_of(request), values, FormErrors()),
    )


@opd.post("/patients/{uhid}/token", dependencies=[Depends(require_ui("queue.manage"))])
async def issue_token_for_patient(request: Request, uhid: str) -> Response:
    """Put a patient who is already on file into a doctor's queue."""
    store = store_of(request)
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
        token = store.issue_token(uhid, doctor.name)
        return RedirectResponse(f"/?issued={uhid}&token={token}", status_code=303)
    return RedirectResponse(f"/?q={uhid}&problem={quote(problem)}", status_code=303)


@opd.get(
    "/patients/pin-lookup",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.register"))],
)
def pin_lookup(request: Request, pin: str = "") -> Response:
    pin = pin.strip()
    return render(
        request, "patients/_pin.html", {"pin": pin, "pin_info": pin_info_for(request, pin)}
    )


@opd.get(
    "/patients/duplicate-check",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.register"))],
)
def duplicate_check(request: Request, mobile: str = "", name: str = "") -> Response:
    return render(
        request, "patients/_duplicate.html", duplicate_context(store_of(request), mobile, name)
    )


def age_label(values: dict[str, str], today: date, errors: FormErrors) -> str:
    """Age as the screen shows it, from a typed age or a date of birth."""
    if values.get("age_mode") == "dob":
        raw = values.get("dob", "")
        try:
            born = date.fromisoformat(raw)
        except ValueError:
            errors.messages["dob"] = "Enter the date of birth."
            return ""
        if born > today:
            errors.messages["dob"] = "Date of birth cannot be in the future."
            return ""
        years = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
        return (
            f"{years} Y"
            if years >= 1
            else f"{(today.year - born.year) * 12 + today.month - born.month} mo"
        )
    raw = values.get("age_value", "")
    unit = {"years": "Y", "months": "mo", "days": "d"}.get(values.get("age_unit", "years"), "Y")
    if not raw.isdigit() or not 0 <= int(raw) <= (120 if unit == "Y" else 1200):
        errors.messages["age_value"] = "Enter the age as a number."
        return ""
    return f"{int(raw)} {unit}"


def validate_patient(
    store: DemoStore, values: dict[str, str]
) -> tuple[NewPatient | None, FormErrors]:
    errors = FormErrors()
    name = " ".join(values.get("name", "").split())
    if len(name) < 2:
        errors.messages["name"] = "Enter the full name."
    if values.get("sex") not in {"M", "F", "O"}:
        errors.messages["sex"] = "Choose the sex."
    label = age_label(values, store.clock().date(), errors)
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
    guardian = values.get("guardian", "")
    relation = values.get("relation", "")
    return (
        NewPatient(
            name=name,
            sex=values["sex"],
            age_label=label,
            mobile=f"{mobile[:5]} {mobile[5:]}",
            guardian=f"{relation} {guardian}".strip() if guardian else "",
            category=values["category"],
        ),
        errors,
    )


@opd.post("/patients", dependencies=[Depends(require_ui("patient.register"))])
async def register_patient(request: Request) -> Response:
    store = store_of(request)
    form = await request.form()
    values = {key: field(form, key) for key in form}
    patient, errors = validate_patient(store, values)
    if patient is None:
        return render(
            request,
            "patients/new.html",
            registration_context(request, store, values, errors),
            status_code=422,
        )
    created = store.register(patient)
    token = (
        store.issue_token(created.uhid, values["doctor"]) if values.get("action") == "token" else ""
    )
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
    store: DemoStore,
    patient: Patient,
    items: list[tuple[str, int]],
    discount_raw: str,
    mode: str,
    received_raw: str,
    token: str = "",
) -> dict[str, Any]:
    errors = FormErrors()
    try:
        discount = billing.parse_money(discount_raw)
    except ValueError:
        discount = Decimal(0)
        errors.messages["discount"] = "Enter the discount as an amount."
    lines: list[BillLine] = billing.build_lines(store, items)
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
        "mode": mode if mode in billing.PAYMENT_MODES else "Cash",
        "modes": billing.PAYMENT_MODES,
        "received_raw": received_raw,
        "received": received,
        "balance": sums.net - received,
        "errors": errors,
        "invoice_number": store.next_invoice_number(),
        "token": token,
    }


@opd.get(
    "/billing/new",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.create"))],
)
def new_bill_page(request: Request, uhid: str = "", token: str = "", q: str = "") -> Response:
    store = store_of(request)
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
def service_suggestions(request: Request, q: str = "") -> Response:
    return render(
        request,
        "billing/_suggest.html",
        {"services": store_of(request).search_services(q), "query": q},
    )


@opd.post(
    "/billing/lines",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.create"))],
)
async def update_bill_lines(request: Request, add: str = "", remove: str = "") -> Response:
    store = store_of(request)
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
    )
    return render(request, "billing/_body.html", {**context, "page_error": ""})


@opd.post("/billing", dependencies=[Depends(require_ui("billing.create"))])
async def save_bill(
    request: Request, user: Annotated[Principal, Depends(require_ui("billing.create"))]
) -> Response:
    store = store_of(request)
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
    )
    if not context["lines"]:
        context["page_error"] = "Add at least one service before saving the bill."
    elif context["errors"]:
        context["page_error"] = "Fix the highlighted amounts before saving."
    else:
        invoice = store.add_invoice(
            patient.uhid,
            tuple(context["lines"]),
            context["sums"].subtotal,
            context["sums"].discount,
            context["sums"].net,
            context["mode"],
            context["received"],
            token=context["token"],
            billed_by=user.name,
        )
        return RedirectResponse(f"/billing/bills/{invoice.sequence}", status_code=303)
    return render(request, "billing/new.html", context, status_code=422)


@opd.get(
    "/billing/bills/{sequence}",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.view"))],
)
def saved_bill(request: Request, sequence: int) -> Response:
    store = store_of(request)
    invoice = store.invoice(sequence)
    patient = store.get(invoice.uhid) if invoice else None
    if invoice is None or patient is None:
        return Response("Bill not found.", status_code=404)
    return render(request, "billing/bill.html", {"invoice": invoice, "patient": patient})


router.include_router(opd)
