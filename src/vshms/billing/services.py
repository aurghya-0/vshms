"""OPD billing (task C6). Takes a ``Session``; never touches a request. Money is whole paise.

A saved invoice is never edited. ``void_invoice`` adds a void row; the bill then shows as
cancelled and a corrected bill is a new invoice with a new number.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.billing.models import (
    PAYMENT_MODES,
    Invoice,
    InvoiceLine,
    InvoiceVoid,
    Payment,
    ServiceRate,
)
from vshms.core import audit
from vshms.opd import services as queue
from vshms.stock.numbers import document_number

MAX_QTY = 99


class BillingError(Exception):
    """A bill could not be saved or voided; the message says why."""


def to_paise(rupees: Decimal) -> int:
    return int((rupees * 100).to_integral_value())


def list_services(session: Session, query: str = "", limit: int = 8) -> list[ServiceRate]:
    needle = query.strip().lower()
    stmt = select(ServiceRate).where(ServiceRate.active.is_(True), ServiceRate.deleted.is_(False))
    if needle:
        like = f"%{needle}%"
        stmt = stmt.where(
            func.lower(ServiceRate.name).like(like) | func.lower(ServiceRate.department).like(like)
        )
    return list(
        session.scalars(stmt.order_by(ServiceRate.department, ServiceRate.name).limit(limit))
    )


def get_service(session: Session, code: str) -> ServiceRate | None:
    return session.scalars(
        select(ServiceRate).where(
            ServiceRate.code == code, ServiceRate.active.is_(True), ServiceRate.deleted.is_(False)
        )
    ).first()


FREE_NOTE = " (free revisit)"  # added to the name of a service charged at nothing


REASON_MAX = 200


def discount_reason(discount_paise: int, reason: str) -> str:
    """The reason for a discount, tidied; refused when a discount has none (owner's decision,
    08-12-2026: anyone billing may give a discount, with a reason)."""
    reason = " ".join(reason.split())
    if discount_paise <= 0:
        return ""
    if not reason:
        raise BillingError("Type the reason for the discount.")
    if len(reason) > REASON_MAX:
        raise BillingError(f"Keep the reason for the discount to {REASON_MAX} letters or fewer.")
    return reason


@dataclass(frozen=True)
class BillRequest:
    patient_id: str
    items: list[tuple[str, int]]  # (service code, quantity)
    discount_paise: int
    mode: str
    received_paise: int | None  # None means the whole net amount
    token_id: str | None = None
    doctor_name: str = ""
    billed_by_id: str = ""
    billed_by_name: str = ""
    # Services charged at nothing on this bill: the consultation on a free revisit, decided by
    # the caller from the hospital's rule (vshms.opd.revisit), never from the form.
    free_codes: frozenset[str] = frozenset()
    discount_reason: str = ""


def create_invoice(
    session: Session, request: BillRequest, *, device_code: str, now: datetime, today: date
) -> Invoice:
    """Price the lines from the tariff, number the invoice and record the payment. Does not
    commit. The device's invoice series restarts each financial year (April to March)."""
    if request.mode not in PAYMENT_MODES:
        raise BillingError("Choose how the patient paid.")
    merged: dict[str, int] = {}
    for code, qty in request.items:
        merged[code] = min(MAX_QTY, merged.get(code, 0) + max(qty, 0))
    priced: list[tuple[ServiceRate, int, int, bool]] = []  # service, rate, quantity, free
    for code, qty in merged.items():
        service = get_service(session, code)
        if service is not None and qty >= 1:
            free = code in request.free_codes
            priced.append((service, 0 if free else service.rate_paise, qty, free))
    if not priced:
        raise BillingError("Add at least one service before saving the bill.")
    subtotal = sum(rate * q for _, rate, q, _ in priced)
    discount = min(max(request.discount_paise, 0), subtotal)
    reason = discount_reason(discount, request.discount_reason)
    net = subtotal - discount
    received = net if request.received_paise is None else request.received_paise
    if received < 0 or received > net:
        raise BillingError("The amount received cannot be more than the bill.")
    invoice = Invoice(
        number=document_number(session, Invoice.number, "R", device_code, today),
        invoice_date=today,
        created=now,
        patient_id=request.patient_id,
        token_id=request.token_id,
        doctor_name=request.doctor_name,
        subtotal_paise=subtotal,
        discount_paise=discount,
        discount_reason=reason,
        net_paise=net,
        billed_by_id=request.billed_by_id,
        billed_by_name=request.billed_by_name,
    )
    session.add(invoice)
    session.flush()
    for service, rate, qty, free in priced:
        session.add(
            InvoiceLine(
                invoice_id=invoice.id, service_code=service.code,
                name=f"{service.name}{FREE_NOTE if free else ''}"[:120],
                department=service.department, qty=qty, rate_paise=rate, amount_paise=rate * qty,
            )
        )  # fmt: skip
    if received > 0:
        session.add(
            Payment(
                invoice_id=invoice.id, mode=request.mode, amount_paise=received,
                received_at=now, received_by_id=request.billed_by_id,
            )
        )  # fmt: skip
    queue.finish_billing(session, request.patient_id, today)
    session.flush()
    audit.record(
        session, action="invoice.created", now=now, actor_id=request.billed_by_id,
        entity_type="invoice", entity_id=invoice.id, detail={"number": invoice.number},
    )  # fmt: skip
    return invoice


def void_invoice(
    session: Session, invoice_id: str, *, reason: str, actor_id: str, now: datetime
) -> InvoiceVoid:
    """Cancel an invoice by adding a void row. The invoice itself is left as it was."""
    if not reason.strip():
        raise BillingError("Give a reason for cancelling the bill.")
    invoice = session.get(Invoice, invoice_id)
    if invoice is None:
        raise BillingError("That bill does not exist.")
    if voided(session, invoice_id):
        raise BillingError("That bill is already cancelled.")
    void = InvoiceVoid(
        invoice_id=invoice_id, reason=reason.strip(), voided_by_id=actor_id, voided_at=now
    )
    session.add(void)
    session.flush()
    audit.record(
        session, action="invoice.voided", now=now, actor_id=actor_id,
        entity_type="invoice", entity_id=invoice_id, detail={"number": invoice.number},
    )  # fmt: skip
    return void


def voided(session: Session, invoice_id: str) -> bool:
    return void_of(session, invoice_id) is not None


def void_of(session: Session, invoice_id: str) -> InvoiceVoid | None:
    """The cancellation of an invoice, if it was cancelled."""
    return session.scalar(select(InvoiceVoid).where(InvoiceVoid.invoice_id == invoice_id))


def invoice_lines(session: Session, invoice_id: str) -> list[InvoiceLine]:
    return list(
        session.scalars(
            select(InvoiceLine)
            .where(InvoiceLine.invoice_id == invoice_id)
            .order_by(InvoiceLine.created_at, InvoiceLine.id)
        )
    )


def payments(session: Session, invoice_id: str) -> list[Payment]:
    return list(session.scalars(select(Payment).where(Payment.invoice_id == invoice_id)))


def collected_on(session: Session, on: date) -> int:
    """Paise received on invoices dated ``on``, leaving out voided bills."""
    total = session.scalar(
        select(func.coalesce(func.sum(Payment.amount_paise), 0))
        .join(Invoice, Invoice.id == Payment.invoice_id)
        .where(Invoice.invoice_date == on)
        .where(Invoice.id.not_in(select(InvoiceVoid.invoice_id)))
    )
    return int(total or 0)
