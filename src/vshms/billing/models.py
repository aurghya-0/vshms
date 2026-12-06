"""OPD billing records (task C6). Money is whole paise (rule 7).

Invoices, their lines, payments and voids are append-only (rule 2): nothing is edited. A wrong
bill is voided by adding an ``InvoiceVoid`` and, if needed, issuing a new bill.
"""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.sync_base import SyncBase
from vshms.db import Base

PAYMENT_MODES: tuple[str, ...] = ("Cash", "UPI", "Card")


class ServiceRate(SyncBase, Base):
    """The tariff: what a service costs. Editing a rate does not touch old bills (they copy it)."""

    __tablename__ = "billing_service_rate"

    code: Mapped[str] = mapped_column(String(24), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    department: Mapped[str] = mapped_column(String(60))
    rate_paise: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(default=True)


@append_only
class Invoice(SyncBase, Base):
    __tablename__ = "billing_invoice"

    number: Mapped[str] = mapped_column(String(16), unique=True)  # 'R1/26-27/00123'
    invoice_date: Mapped[date] = mapped_column(Date)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.id"), index=True)
    token_id: Mapped[str | None] = mapped_column(
        ForeignKey("opd_queue_token.id"), nullable=True, index=True
    )
    doctor_name: Mapped[str] = mapped_column(String(120), default="")
    subtotal_paise: Mapped[int] = mapped_column(Integer)
    discount_paise: Mapped[int] = mapped_column(Integer, default=0)
    net_paise: Mapped[int] = mapped_column(Integer)
    billed_by_id: Mapped[str] = mapped_column(String(36), default="")
    billed_by_name: Mapped[str] = mapped_column(String(120), default="")


@append_only
class InvoiceLine(SyncBase, Base):
    __tablename__ = "billing_invoice_line"

    invoice_id: Mapped[str] = mapped_column(ForeignKey("billing_invoice.id"), index=True)
    service_code: Mapped[str] = mapped_column(String(24))
    name: Mapped[str] = mapped_column(String(120))
    department: Mapped[str] = mapped_column(String(60))
    qty: Mapped[int] = mapped_column(Integer)
    rate_paise: Mapped[int] = mapped_column(Integer)
    amount_paise: Mapped[int] = mapped_column(Integer)


@append_only
class Payment(SyncBase, Base):
    __tablename__ = "billing_payment"

    invoice_id: Mapped[str] = mapped_column(ForeignKey("billing_invoice.id"), index=True)
    mode: Mapped[str] = mapped_column(String(8))
    amount_paise: Mapped[int] = mapped_column(Integer)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class InvoiceVoid(SyncBase, Base):
    """Cancels an invoice without changing it. At most one per invoice."""

    __tablename__ = "billing_invoice_void"

    invoice_id: Mapped[str] = mapped_column(ForeignKey("billing_invoice.id"), unique=True)
    reason: Mapped[str] = mapped_column(Text)
    voided_by_id: Mapped[str] = mapped_column(String(36), default="")
    voided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


@append_only
class DayClosing(SyncBase, Base):
    """One computer's day-end closing (docs/CLOSING.md): what it took that day by mode, copied in
    when closed, and the cash counted. Closing again (money taken after closing, a recount) adds
    a new row that ``supersedes`` the last; the newest is the closing. Its ``device_id`` names
    the computer whose takings it covers."""

    __tablename__ = "billing_day_closing"

    closing_date: Mapped[date] = mapped_column(Date, index=True)  # the hospital's (IST) day
    cash_paise: Mapped[int] = mapped_column(Integer)  # cash expected: taken less given back
    upi_paise: Mapped[int] = mapped_column(Integer)
    card_paise: Mapped[int] = mapped_column(Integer)
    entries: Mapped[int] = mapped_column(Integer)  # how many money entries it covers
    cash_counted_paise: Mapped[int] = mapped_column(Integer)
    difference_paise: Mapped[int] = mapped_column(Integer)  # counted less expected
    reason: Mapped[str] = mapped_column(Text, default="")  # for a difference, or closing again
    supersedes_id: Mapped[str | None] = mapped_column(
        ForeignKey("billing_day_closing.id"), nullable=True, unique=True
    )
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_by_id: Mapped[str] = mapped_column(String(36), default="")
