"""OPD billing records (task C6). Money is whole paise (rule 7).

Invoices, their lines, payments and voids are append-only (rule 2): nothing is edited. A wrong
bill is voided by adding an ``InvoiceVoid`` and, if needed, issuing a new bill.
"""

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.ids import fixed_id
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
    # Why the discount was given: required with any discount (owner's decision, 08-12-2026),
    # shown in the Discounts report. Empty on bills without one, and on older bills.
    discount_reason: Mapped[str] = mapped_column(String(200), default="", server_default="")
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
    # Made by the computer itself when the day ended (no cash was counted: ``cash_counted_paise``
    # and ``difference_paise`` are 0 and mean nothing), rather than by a person closing it.
    automatic: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


CLOSING_POLICY_ID = fixed_id("billing_closing_policy")  # one row, the same id on every computer


class ClosingPolicy(SyncBase, Base):
    """How the hospital closes its days (one row; no row means the defaults in
    ``vshms.billing.closing``): when the day ends, and whether people close by hand with a cash
    count instead of the computer closing by itself. A setting, edited in place and audited."""

    __tablename__ = "billing_closing_policy"

    # Minutes after midnight (Indian time) the hospital's day ends, 720 to 1440 (midnight). The
    # day dated D ends at that time on D; with 22:00, it runs from 10 pm on D-1 to 10 pm on D.
    day_ends_min: Mapped[int] = mapped_column(Integer, default=1320, server_default="1320")
    manual: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
