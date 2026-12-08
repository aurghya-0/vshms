"""The doctor's screen (docs/OPD.md part 3): the doctor's own queue, the consultation form and
signing. Needs ``opd.consult``.

The doctor, or an assistant on the doctor's behalf, writes the consultation (owner's decision,
05-12-2026); the record keeps the token's doctor and who typed it. A doctor signed in sees their
own queue (Staff links a person to their doctor record); anyone else chooses the doctor. Signing
sends the patient on to billing. A medicine matching an allergy on the patient's record asks
for a confirmation once: a warning for the doctor, never a block. Routes stay thin: the rules
are in vshms.opd.consult.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import escape
from starlette.datastructures import FormData

from vshms.admin import staff
from vshms.admin.models import Practitioner
from vshms.api.deps import DbSession, Now, require_module
from vshms.core.permissions import Principal
from vshms.i18n import LANGUAGES, t, translate
from vshms.masters import catalogue
from vshms.nursing import vitals
from vshms.opd import consult, services
from vshms.opd.models import QueueToken, RxLine
from vshms.opd.reception import vitals_line
from vshms.patients import services as patients
from vshms.patients.models import Patient as PatientRow
from vshms.patients.services import PRINT_LANGUAGES
from vshms.stock import services as stock
from vshms.stock.models import StoreKind
from vshms.ui import formparse, printing
from vshms.ui.access import require_ui
from vshms.ui.routes import Desk, render

router = APIRouter(dependencies=[Depends(require_module("opd"))])
Doctor = Annotated[Principal, Depends(require_ui("opd.consult"))]

TEXTS = ("complaints", "findings", "diagnosis", "advice")
LINE_FIELDS = ("generic", "brand", "dose", "quantity", "instructions")
BLANK_ROWS = 3  # empty medicine rows offered on a new form


def _chosen(db: DbSession, user: Principal, doctor: str) -> Practitioner | None:
    """The doctor asked for, else the signed-in person's own doctor record, else the first."""
    choices = [d for d in services.doctors(db) if d.active]
    asked = next((d for d in choices if d.id == doctor), None)
    own = staff.doctor_for(db, user.user_id)
    return asked or own or (choices[0] if choices else None)


@router.get("/doctor", response_class=HTMLResponse)
def doctor_queue(
    request: Request, db: DbSession, store: Desk, user: Doctor, doctor: str = "", done: str = ""
) -> Response:
    chosen = _chosen(db, user, doctor)
    rows = store.queue_rows(doctor=chosen.full_name) if chosen else []
    return render(request, "opd/doctor_queue.html", {
        "chosen": chosen, "doctors": [d for d in services.doctors(db) if d.active],
        "own": staff.doctor_for(db, user.user_id), "rows": rows, "nav": "doctor",
        "done": t(request, done) if done else "",
    })  # fmt: skip


@router.get("/doctor/medicine-names", response_class=HTMLResponse)
def medicine_names(db: DbSession, now: Now, _: Doctor, generic: str = "") -> Response:
    """Options for a medicine box, generic name first: typing a brand ("dolo") offers its
    composition ("Paracetamol 650 mg"). The hospital's medicines first, then the catalogue."""
    names: list[str] = []
    if len(generic.strip()) >= 2:
        items = stock.items_like(db, generic, store_kind=StoreKind.PHARMACY, limit=8)
        names = [i.generic_name for i in items if i.generic_name]
        catalogue.ensure_loaded(db, now)
        names += [e.composition for e in catalogue.search(db, generic, limit=10)]
    options = "".join(f'<option value="{escape(n)}">' for n in dict.fromkeys(names))
    return HTMLResponse(options)


def _token(db: DbSession, token_id: str) -> QueueToken | None:
    return db.get(QueueToken, token_id)


@router.post("/doctor/visits/{token_id}/call")
def call_in(db: DbSession, user: Doctor, now: Now, token_id: str) -> Response:
    token = _token(db, token_id)
    if token is None:
        return Response("This token is not in the queue.", status_code=404)
    services.call_in(db, token, actor_id=user.user_id, now=now)
    db.commit()
    return RedirectResponse(f"/doctor/visits/{token.id}", status_code=303)


def _visit_page(
    request: Request, db: DbSession, store: Desk, token: QueueToken, *, changing: bool = False,
    values: dict[str, str] | None = None, lines: list[dict[str, str]] | None = None,
    problem: str = "", allergy_hits: list[str] | None = None, status_code: int = 200,
) -> Response:  # fmt: skip
    """The visit: the form while unsigned or being changed, else what was signed."""
    row = db.get(PatientRow, token.patient_id)
    patient = store.get(row.uhid) if row is not None else None
    doctor = db.get(Practitioner, token.practitioner_id)
    signed = consult.current_for_token(db, token.id)
    blank = {key: "" for key in LINE_FIELDS}
    earlier = [c for c in consult.history(db, token.patient_id, limit=6) if c.token_id != token.id]
    rows = lines or [dict(blank) for _ in range(BLANK_ROWS)]
    if len(rows) < BLANK_ROWS:
        rows += [dict(blank) for _ in range(BLANK_ROWS - len(rows))]
    return render(request, "opd/visit.html", {
        "token": token, "patient": patient, "doctor": doctor, "signed": signed,
        "changing": changing, "signed_lines": consult.lines_of(db, signed.id) if signed else [],
        "vitals": vitals_line(consult.latest_triage(db, token.id), vitals.temp_unit(db)),
        "earlier": [(c, consult.lines_of(db, c.id)) for c in earlier[:5]],
        "can_repeat": not signed and bool(consult.last_prescription(db, token.patient_id)),
        "favourites": consult.favourite_diagnoses(db, token.practitioner_id),
        "values": values or {}, "lines": rows,
        "problem": problem, "allergy_hits": allergy_hits or [], "today": store.today,
        "nav": "doctor",
    }, status_code=status_code)  # fmt: skip


def _shown(line: RxLine) -> dict[str, str]:
    """A saved medicine line as the form shows it."""
    return {"generic": line.generic, "brand": line.brand, "dose": line.dose,
            "quantity": "" if line.quantity is None else str(line.quantity),
            "instructions": line.instructions}  # fmt: skip


@router.get("/doctor/visits/{token_id}", response_class=HTMLResponse)
def visit_form(
    request: Request, db: DbSession, store: Desk, _: Doctor, token_id: str, repeat: str = ""
) -> Response:
    """``repeat=1`` fills the medicine rows from the patient's last prescription; nothing is
    saved until the doctor signs. The quantity is left to be worked out from the dose again."""
    token = _token(db, token_id)
    if token is None:
        return Response("This token is not in the queue.", status_code=404)
    lines = None
    if repeat == "1":
        lines = [_shown(line) | {"quantity": ""}
                 for line in consult.last_prescription(db, token.patient_id)]  # fmt: skip
    return _visit_page(request, db, store, token, lines=lines)


@router.get("/doctor/visits/{token_id}/change", response_class=HTMLResponse)
def change_form(request: Request, db: DbSession, store: Desk, _: Doctor, token_id: str) -> Response:
    """The signed consultation in the form, to change. Saving makes a new version."""
    token = _token(db, token_id)
    signed = consult.current_for_token(db, token_id) if token is not None else None
    if token is None or signed is None:
        return Response("No signed consultation for this visit.", status_code=404)
    values = {key: getattr(signed, key) for key in TEXTS}
    values["follow_up_on"] = signed.follow_up_on.isoformat() if signed.follow_up_on else ""
    lines = [_shown(line) | ({"quantity": ""} if _worked_out(line) else {})
             for line in consult.lines_of(db, signed.id)]  # fmt: skip
    return _visit_page(request, db, store, token, changing=True, values=values, lines=lines)


def _worked_out(line: RxLine) -> bool:
    """The quantity is the one the dose gives, not one the doctor typed: left empty in the form
    so a changed dose works it out again."""
    return line.quantity is not None and line.quantity == consult.dose_of(line).quantity


def _rows(form: FormData) -> list[dict[str, str]]:
    """The medicine rows as typed, blank rows left out."""
    columns = {key: formparse.column(form, key) for key in LINE_FIELDS}
    count = max((len(c) for c in columns.values()), default=0)
    rows = [{key: (columns[key][n] if n < len(columns[key]) else "") for key in LINE_FIELDS}
            for n in range(count)]  # fmt: skip
    return [r for r in rows if any(v.strip() for v in r.values())]


def _line(row: dict[str, str]) -> consult.LineInput:
    quantity = row["quantity"].strip()
    if quantity and not quantity.isdigit():
        raise consult.ConsultError(
            f"{row['generic'] or 'A medicine'}: write the quantity as a number"
        )
    return consult.LineInput(
        generic=row["generic"], brand=row["brand"], dose=row["dose"],
        quantity=int(quantity) if quantity else None, instructions=row["instructions"],
    )  # fmt: skip


def _follow_up(raw: str) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as error:
        raise consult.ConsultError("Choose the follow-up date from the calendar") from error


async def _save(
    request: Request, db: DbSession, store: Desk, user: Principal, now: datetime, token_id: str,
    *, changing: bool,
) -> Response:  # fmt: skip
    """Sign the visit, or save a change to it as a new version. A medicine matching an allergy
    shows the form again with the warning once; the second time it saves."""
    token = _token(db, token_id)
    if token is None:
        return Response("This token is not in the queue.", status_code=404)
    signed = consult.current_for_token(db, token.id)
    if changing and signed is None:
        return Response("No signed consultation for this visit.", status_code=404)
    form = await request.form()
    values = {key: formparse.text(form, key) for key in (*TEXTS, "follow_up_on", "reason")}
    rows = _rows(form)

    def again(problem: str = "", hits: list[str] | None = None) -> Response:
        return _visit_page(
            request, db, store, token, changing=changing, values=values, lines=rows,
            problem=problem, allergy_hits=hits, status_code=422,
        )  # fmt: skip

    try:
        lines = [_line(row) for row in rows]
        hits = consult.allergy_warnings(db, token.patient_id, lines)
        if hits and formparse.text(form, "allergy_checked") != "1":
            return again(hits=hits)
        given = consult.ConsultInput(
            **{key: values[key] for key in TEXTS}, follow_up_on=_follow_up(values["follow_up_on"]),
            lines=lines,
        )  # fmt: skip
        if changing and signed is not None:
            consult.amend(db, consult_id=signed.id, given=given, reason=values["reason"],
                          actor_id=user.user_id, now=now)  # fmt: skip
        else:
            consult.sign(db, token_id=token.id, practitioner_id=token.practitioner_id,
                         given=given, actor_id=user.user_id, now=now)  # fmt: skip
    except consult.ConsultError as error:
        db.rollback()
        return again(problem=str(error))
    db.commit()
    if changing:
        return RedirectResponse(f"/doctor/visits/{token.id}", status_code=303)
    return RedirectResponse(f"/doctor?doctor={token.practitioner_id}&done=Signed", status_code=303)


Viewer = Annotated[Principal, Depends(require_ui("patient.view"))]


def _lang(tables: dict[str, dict[str, str]], language: str) -> Callable[[str], str]:
    return lambda text: translate(tables, language, text)


@router.get("/doctor/visits/{token_id}/print", response_class=HTMLResponse)
def print_rx(request: Request, db: DbSession, store: Desk, _: Viewer, token_id: str) -> Response:
    """The A5 prescription of the visit's newest signed version (docs/OPD.md part 4): how to take
    each medicine in English and, when chosen for the patient, in their language too."""
    token = _token(db, token_id)
    signed = consult.current_for_token(db, token_id) if token is not None else None
    if token is None or signed is None:
        return Response("No signed prescription for this visit.", status_code=404)
    row = db.get(PatientRow, token.patient_id)
    patient = store.get(row.uhid) if row is not None else None
    if row is None or patient is None:
        return Response("Patient not found.", status_code=404)
    tables = getattr(request.app.state, "translations", {})
    english, own = _lang(tables, "en"), _lang(tables, row.language)
    lines = [(line, consult.instructions(line, english),
              consult.instructions(line, own) if row.language else [])
             for line in consult.lines_of(db, signed.id)]  # fmt: skip
    ctx = printing.context(
        request, f"/doctor/visits/{token.id}", consult=signed, lines=lines, patient=patient,
        token=token, doctor=db.get(Practitioner, signed.practitioner_id),
        language=row.language, languages={code: LANGUAGES[code] for code in PRINT_LANGUAGES},
        sex_word=printing.SEX_WORDS.get(patient.sex, patient.sex),
        vitals=vitals_line(consult.latest_triage(db, token.id), vitals.temp_unit(db)),
    )  # fmt: skip
    return render(request, "print/rx_a5.html", ctx)


@router.post("/doctor/visits/{token_id}/print/language")
async def print_language(
    request: Request, db: DbSession, user: Viewer, now: Now, token_id: str
) -> Response:
    """The patient's print language, chosen on the preview and kept for next time. Reception
    (patient.register) or the doctor (opd.consult) may set it."""
    if not {"patient.register", "opd.consult"} & set(user.permissions):
        return Response("You do not have permission", status_code=403)
    token = _token(db, token_id)
    row = db.get(PatientRow, token.patient_id) if token is not None else None
    if token is None or row is None:
        return Response("This token is not in the queue.", status_code=404)
    form = await request.form()
    try:
        patients.set_language(db, row, formparse.text(form, "language"), actor_id=user.user_id,
                              now=now)  # fmt: skip
    except ValueError as error:
        db.rollback()
        return Response(str(error), status_code=422)
    db.commit()
    return RedirectResponse(f"/doctor/visits/{token.id}/print", status_code=303)


@router.post("/doctor/visits/{token_id}", response_class=HTMLResponse)
async def visit_sign(
    request: Request, db: DbSession, store: Desk, user: Doctor, now: Now, token_id: str
) -> Response:
    return await _save(request, db, store, user, now, token_id, changing=False)


@router.post("/doctor/visits/{token_id}/change", response_class=HTMLResponse)
async def visit_change(
    request: Request, db: DbSession, store: Desk, user: Doctor, now: Now, token_id: str
) -> Response:
    return await _save(request, db, store, user, now, token_id, changing=True)
