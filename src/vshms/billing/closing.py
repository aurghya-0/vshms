"""Day-end closing (docs/CLOSING.md): what one computer took in a day, by mode, and the cash
counted against it.

The takings are the money entries recorded on this computer (their ``device_id``) during the
hospital's day (IST):

- OPD bill payments (+), and the payments of OPD bills cancelled that day (-): cancelling a bill
  gives its money back;
- IPD deposits (+) and refunds (-), and IPD receipts cancelled that day (the reverse of the
  receipt).

The pharmacy counter is not included: its sales record stock, not payments (owner's decision,
06-12-2026). Services take a ``Session`` and do not commit.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.billing.models import DayClosing, Invoice, InvoiceVoid, Payment
from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.db import this_device
from vshms.ipd.models import IpdReceipt, IpdVoid, ReceiptKind

MAX_REASON = 500


class ClosingError(Exception):
    """The closing could not be saved; the message says why, in plain words."""


@dataclass(frozen=True)
class Entry:
    at: datetime  # aware, UTC
    source: str  # opd_bill | opd_cancel | ipd_deposit | ipd_refund | ipd_cancel
    number: str  # the bill or receipt number
    mode: str  # Cash, UPI, Card
    amount_paise: int  # signed: money in is positive


@dataclass
class Takings:
    entries: list[Entry] = field(default_factory=list)

    def total(self, mode: str) -> int:
        return sum(e.amount_paise for e in self.entries if e.mode == mode)

    @property
    def cash(self) -> int:
        return self.total("Cash")

    @property
    def upi(self) -> int:
        return self.total("UPI")

    @property
    def card(self) -> int:
        return self.total("Card")

    @property
    def net(self) -> int:
        return sum(e.amount_paise for e in self.entries)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """The hospital's day as UTC times without a zone, as SQLite stores them (rule: all stored
    times are UTC)."""
    start = datetime.combine(day, time(), INDIA).astimezone(UTC).replace(tzinfo=None)
    return start, start + timedelta(days=1)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def takings(session: Session, *, device_id: str, day: date) -> Takings:
    """Every money entry recorded on ``device_id`` during ``day``, oldest first."""
    start, end = day_bounds(day)
    found: list[Entry] = []

    paid = session.execute(
        select(Payment, Invoice.number)
        .join(Invoice, Invoice.id == Payment.invoice_id)
        .where(Payment.device_id == device_id)
        .where(Payment.received_at >= start, Payment.received_at < end)
    )
    found += [
        Entry(_aware(p.received_at), "opd_bill", number, p.mode, p.amount_paise)
        for p, number in paid
    ]

    cancelled = session.execute(
        select(InvoiceVoid, Invoice.number)
        .join(Invoice, Invoice.id == InvoiceVoid.invoice_id)
        .where(InvoiceVoid.device_id == device_id)
        .where(InvoiceVoid.voided_at >= start, InvoiceVoid.voided_at < end)
    )
    for void, number in cancelled:
        for p in session.scalars(select(Payment).where(Payment.invoice_id == void.invoice_id)):
            at = _aware(void.voided_at)
            found.append(Entry(at, "opd_cancel", number, p.mode, -p.amount_paise))

    receipts = session.scalars(
        select(IpdReceipt)
        .where(IpdReceipt.device_id == device_id)
        .where(IpdReceipt.received_at >= start, IpdReceipt.received_at < end)
    )
    for r in receipts:
        refund = r.kind == ReceiptKind.REFUND
        source = "ipd_refund" if refund else "ipd_deposit"
        amount = -r.amount_paise if refund else r.amount_paise
        found.append(Entry(_aware(r.received_at), source, r.number, r.mode, amount))

    voided = session.execute(
        select(IpdVoid, IpdReceipt)
        .join(IpdReceipt, IpdReceipt.id == IpdVoid.target_id)
        .where(IpdVoid.target_kind == "receipt", IpdVoid.device_id == device_id)
        .where(IpdVoid.voided_at >= start, IpdVoid.voided_at < end)
    )
    for ipd_void, r in voided:
        amount = r.amount_paise if r.kind == ReceiptKind.REFUND else -r.amount_paise
        found.append(Entry(_aware(ipd_void.voided_at), "ipd_cancel", r.number, r.mode, amount))

    return Takings(sorted(found, key=lambda e: (e.at, e.number)))


def _current(rows: Iterable[DayClosing]) -> list[DayClosing]:
    rows = list(rows)
    replaced = {r.supersedes_id for r in rows if r.supersedes_id}
    return [r for r in rows if r.id not in replaced]


def current_closing(session: Session, *, device_id: str, day: date) -> DayClosing | None:
    """This computer's closing for ``day`` (the newest, if it was closed again), or None."""
    rows = session.scalars(
        select(DayClosing).where(DayClosing.device_id == device_id, DayClosing.closing_date == day)
    )
    current = _current(rows)
    return current[0] if current else None


def closings_on(session: Session, day: date) -> list[DayClosing]:
    """Every computer's closing for ``day``, for the manager's view."""
    rows = session.scalars(select(DayClosing).where(DayClosing.closing_date == day))
    return sorted(_current(rows), key=lambda r: r.device_id)


def history(session: Session, *, device_id: str, day: date) -> list[DayClosing]:
    """Every closing of this computer for ``day``, oldest first (closing again keeps the old)."""
    return list(
        session.scalars(
            select(DayClosing)
            .where(DayClosing.device_id == device_id, DayClosing.closing_date == day)
            .order_by(DayClosing.closed_at, DayClosing.id)
        )
    )


def out_of_date(closing: DayClosing, now_taken: Takings) -> bool:
    """True when money was taken or given back on this computer after it closed the day."""
    return (closing.cash_paise, closing.upi_paise, closing.card_paise, closing.entries) != (
        now_taken.cash, now_taken.upi, now_taken.card, len(now_taken.entries)
    )  # fmt: skip


def close_day(
    session: Session,
    *,
    day: date,
    cash_counted_paise: int,
    reason: str,
    actor_id: str,
    now: datetime,
    today: date,
) -> DayClosing:
    """Close ``day`` on this computer: copy in its takings and the cash counted. A difference
    between counted and expected cash needs a reason, and so does closing a day again."""
    if day > today:
        raise ClosingError("A day can only be closed once it has begun.")
    if cash_counted_paise < 0:
        raise ClosingError("Enter the cash counted; it cannot be less than nothing.")
    reason = reason.strip()
    if len(reason) > MAX_REASON:
        raise ClosingError("Keep the reason short (500 characters at most).")
    device_id = this_device(session)
    taken = takings(session, device_id=device_id, day=day)
    previous = current_closing(session, device_id=device_id, day=day)
    difference = cash_counted_paise - taken.cash
    if difference and not reason:
        raise ClosingError("The cash counted does not match: say why it is short or over.")
    if previous is not None and not reason:
        raise ClosingError("This day is already closed: say why you are closing it again.")
    closing = DayClosing(
        closing_date=day,
        cash_paise=taken.cash,
        upi_paise=taken.upi,
        card_paise=taken.card,
        entries=len(taken.entries),
        cash_counted_paise=cash_counted_paise,
        difference_paise=difference,
        reason=reason,
        supersedes_id=previous.id if previous else None,
        closed_at=now,
        closed_by_id=actor_id,
    )
    session.add(closing)
    session.flush()
    audit.record(
        session, action="billing.day_closed", now=now, actor_id=actor_id,
        entity_type="day_closing", entity_id=closing.id,
        detail={"date": day.isoformat(), "difference_paise": difference,
                "again": previous is not None},
    )  # fmt: skip
    return closing
