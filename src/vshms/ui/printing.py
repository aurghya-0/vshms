"""Print views: A4 bill, 80 mm receipt and patient card.

Each is a preview page with a screen-only toolbar over the sheet at its real size; the browser or
desktop window prints only the sheet. Silent thermal printing is task C4 in docs/TASKS.md.
"""

import math
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from vshms.admin import print_style, upi
from vshms.api.deps import require_module
from vshms.config import Settings
from vshms.core.clock import INDIA, now_utc
from vshms.opd.reception import Invoice, Patient
from vshms.ui.access import require_ui
from vshms.ui.routes import Desk, render

router = APIRouter(dependencies=[Depends(require_module("opd"))])

SEX_WORDS = {"M": "Male", "F": "Female", "O": "Other"}
UPI_QR_MM = 30  # the QR's printed width; a phone camera reads it easily at this size
UPI_QR_EXTRA_MM = UPI_QR_MM + 3 * 4.45  # on the receipt: the QR, its two caption rows and a gap


def upi_qr(session: Session, invoice: Invoice) -> upi.QrShape | None:
    """The UPI payment QR for what is still due on a bill (owner's decision, 08-12-2026): none
    without a UPI ID, on a cancelled bill or once it is paid."""
    payee = upi.current(session)
    if payee is None or invoice.cancelled or invoice.balance <= 0:
        return None
    paise = int(invoice.balance * 100)
    return upi.qr_shape(upi.payment_link(payee, paise, f"Bill {invoice.number}"))


def hospital_context(settings: Settings) -> dict[str, Any]:
    """The hospital's own details for paper. Empty settings are simply absent from the paper."""
    contact = [f"Ph: {settings.hospital_phone}"] if settings.hospital_phone else []
    if settings.hospital_email:
        contact.append(settings.hospital_email)
    missing = [
        label
        for label, value in (
            ("hospital name", settings.hospital_name),
            ("address", settings.hospital_address),
            ("phone", settings.hospital_phone),
            ("registration number", settings.hospital_registration),
        )
        if not value
    ]
    return {
        "name": settings.hospital_name,
        "address_lines": [p.strip() for p in settings.hospital_address.split(";") if p.strip()],
        "address_inline": ", ".join(
            p.strip() for p in settings.hospital_address.split(";") if p.strip()
        ),
        "contact": " · ".join(contact),
        "emergency_phone": settings.hospital_emergency_phone,
        "registration": settings.hospital_registration,
        "gstin": settings.hospital_gstin,
        "tax_note": settings.hospital_tax_note,
        "accent": settings.hospital_accent,
        "missing": missing,
    }


def wrapped_rows(text: str, per_line: int) -> int:
    """How many printed rows a text takes when it wraps at ``per_line`` characters."""
    return max(1, math.ceil(len(text) / per_line))


def receipt_page_height_mm(invoice: Invoice, patient: Patient, hospital: dict[str, Any]) -> int:
    """Roll-paper length for one receipt, from its rows. Browsers ignore an automatic page height,
    so the server estimates it, fitted to measured receipts and leaving a few mm after the last
    row. Anything that can wrap onto a second row is counted as such, so it cannot run short."""
    header = wrapped_rows(hospital["name"], 24) if hospital["name"] else 0
    header += sum(wrapped_rows(line, 38) for line in hospital["address_lines"])
    header += sum(1 for key in ("contact", "registration", "gstin") if hospital[key])
    patient_rows = 3 + wrapped_rows(f"{patient.name}, {patient.age_label}/{patient.sex}", 30)
    patient_rows += wrapped_rows(invoice.doctor, 30) if invoice.doctor else 0
    # " x 2" is counted with a plain x: it is as wide as the printed multiplication sign
    items = sum(
        wrapped_rows(line.name + (f" x {line.qty}" if line.qty > 1 else ""), 26)
        for line in invoice.lines
    )
    totals = 3 + (1 if invoice.discount > 0 else 0)
    billed = wrapped_rows(f"Billed by {invoice.billed_by} · Computer generated", 40)
    fixed = 6 + billed  # title, number under the barcode, three thank-you lines, bring-card
    cancelled = 1 + wrapped_rows(invoice.cancel_reason, 38) if invoice.cancelled else 0
    rows = header + patient_rows + items + totals + fixed + cancelled
    return math.ceil(49 + rows * 4.45) + 5


def context(request: Request, back_url: str, **extra: Any) -> dict[str, Any]:
    hospital = hospital_context(request.app.state.settings)
    with request.app.state.session_factory() as session:  # the hospital's print style
        style = print_style.current(session)
    hospital["accent"] = style.accent(hospital["accent"])
    return {
        "hospital": hospital,
        "report_theme": style.report_theme,
        "back_url": back_url,
        "printed_at": now_utc(request).astimezone(INDIA),
        **extra,
    }


@router.get(
    "/billing/bills/{sequence}/print",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.view"))],
)
def print_bill(request: Request, store: Desk, sequence: str) -> Response:
    invoice = store.invoice(sequence)
    patient = store.invoice_patient(sequence)
    if invoice is None or patient is None:
        return Response("Bill not found.", status_code=404)
    ctx = context(
        request,
        f"/billing/bills/{sequence}",
        invoice=invoice,
        patient=patient,
        sex_word=SEX_WORDS.get(patient.sex, patient.sex),
        upi_qr=upi_qr(store.session, invoice),
        upi_mm=UPI_QR_MM,
    )
    return render(request, "print/bill_a4.html", ctx)


@router.get(
    "/billing/bills/{sequence}/receipt",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("billing.view"))],
)
def print_receipt(request: Request, store: Desk, sequence: str) -> Response:
    invoice = store.invoice(sequence)
    patient = store.invoice_patient(sequence)
    if invoice is None or patient is None:
        return Response("Bill not found.", status_code=404)
    qr = upi_qr(store.session, invoice)
    ctx = context(request, f"/billing/bills/{sequence}", invoice=invoice, patient=patient,
                  upi_qr=qr, upi_mm=UPI_QR_MM)  # fmt: skip
    height = receipt_page_height_mm(invoice, patient, ctx["hospital"])
    ctx["page_height_mm"] = height + (math.ceil(UPI_QR_EXTRA_MM) if qr else 0)
    return render(request, "print/receipt_80.html", ctx)


@router.get(
    "/patients/{uhid}/card",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("patient.view"))],
)
def print_card(request: Request, store: Desk, uhid: str) -> Response:
    patient = store.get(uhid)
    if patient is None:
        return Response("Patient not found.", status_code=404)
    ctx = context(request, "/", patient=patient, sex_word=SEX_WORDS.get(patient.sex, patient.sex))
    return render(request, "print/card.html", ctx)
