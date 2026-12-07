"""Day-end closing (docs/CLOSING.md): what one computer took in a day, by mode, and the cash
counted against it.

The hospital's day ends at a set time (Indian time, default 10 pm, in ``ClosingPolicy``): the
day dated D runs from that time on D-1 to that time on D. Bill dates and the financial year stay
on calendar dates; only closing uses this day. At its end each computer closes the day by
itself (``close_automatically``), unless the hospital chose manual closing with a cash count.

The takings are the money entries recorded on this computer (their ``device_id``) during the
hospital's day:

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
from typing import Any

from sqlalchemy import select, true
from sqlalchemy.orm import Session

from vshms.billing.models import (
    CLOSING_POLICY_ID,
    ClosingPolicy,
    DayClosing,
    Invoice,
    InvoiceVoid,
    Payment,
)
from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.db import this_device
from vshms.ipd.models import IpdReceipt, IpdVoid, ReceiptKind

MAX_REASON = 500
DEFAULT_DAY_ENDS_MIN = 22 * 60  # 10 pm: the owner's choice (06-12-2026), not a statutory value
EARLIEST_DAY_END = 12 * 60  # noon; a day ending in the morning would be dated the day after most
MIDNIGHT = 24 * 60  # of it
CATCH_UP_DAYS = 400  # how far back a computer that was off closes missed days


class ClosingError(Exception):
    """The closing could not be saved; the message says why, in plain words."""


@dataclass(frozen=True)
class Entry:
    at: datetime  # aware, UTC
    source: str  # opd_bill | opd_cancel | ipd_deposit | ipd_refund | ipd_cancel
    number: str  # the bill or receipt number
    mode: str  # Cash, UPI, Card
    amount_paise: int  # signed: money in is positive
    device: str = ""  # the computer it was recorded on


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


# ---- the hospital's day ------------------------------------------------------------------------


@dataclass(frozen=True)
class Policy:
    day_ends_min: int = DEFAULT_DAY_ENDS_MIN
    manual: bool = False

    @property
    def day_ends(self) -> str:
        """The time the day ends, as 22:00 (midnight is 24:00)."""
        return f"{self.day_ends_min // 60:02d}:{self.day_ends_min % 60:02d}"


def policy(session: Session) -> Policy:
    row = session.get(ClosingPolicy, CLOSING_POLICY_ID)
    if row is None or row.deleted:
        return Policy()
    return Policy(row.day_ends_min, row.manual)


def set_policy(
    session: Session, *, day_ends_min: int, manual: bool, actor_id: str, now: datetime
) -> Policy:
    """Change when the day ends and how it is closed. Closings already made keep their dates."""
    if not EARLIEST_DAY_END <= day_ends_min <= MIDNIGHT:
        raise ClosingError("The day can end between noon and midnight.")
    row = session.get(ClosingPolicy, CLOSING_POLICY_ID)
    if row is None:
        row = ClosingPolicy(id=CLOSING_POLICY_ID)
        session.add(row)
    row.day_ends_min, row.manual, row.deleted = day_ends_min, manual, False
    session.flush()
    audit.record(
        session, action="billing.closing_settings_changed", now=now, actor_id=actor_id,
        entity_type="billing_closing_policy", entity_id=row.id,
        detail={"day_ends_min": day_ends_min, "manual": manual},
    )  # fmt: skip
    return Policy(day_ends_min, manual)


def day_end(day: date, day_ends_min: int) -> datetime:
    """When the day dated ``day`` ends (aware, IST)."""
    return datetime.combine(day, time(), INDIA) + timedelta(minutes=day_ends_min)


def day_of(moment: datetime, day_ends_min: int) -> date:
    """The hospital's day ``moment`` falls in: after the day's end, it is the next day's."""
    local = _aware(moment).astimezone(INDIA)
    return (
        local.date() + timedelta(days=1)
        if local >= day_end(local.date(), day_ends_min)
        else local.date()
    )


def day_bounds(day: date, day_ends_min: int = DEFAULT_DAY_ENDS_MIN) -> tuple[datetime, datetime]:
    """The hospital's day as UTC times without a zone, as SQLite stores them (rule: all stored
    times are UTC)."""
    end = day_end(day, day_ends_min).astimezone(UTC).replace(tzinfo=None)
    return end - timedelta(days=1), end


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def takings(session: Session, *, device_id: str, day: date) -> Takings:
    """Every money entry recorded on ``device_id`` during ``day``, oldest first."""
    start, end = day_bounds(day, policy(session).day_ends_min)
    return Takings(_entries(session, device_id, start, end))


def entries_between(
    session: Session, start: datetime, end: datetime, device_id: str | None = None
) -> list[Entry]:
    """Money entries recorded between ``start`` and ``end`` (UTC without a zone), on one computer
    or, with ``device_id`` None, on every computer; oldest first."""
    return _entries(session, device_id, start, end)


def _entries(
    session: Session, device_id: str | None, start: datetime, end: datetime
) -> list[Entry]:
    found: list[Entry] = []

    def on(model: Any) -> Any:  # a condition on any money model's computer
        return model.device_id == device_id if device_id is not None else true()

    paid = session.execute(
        select(Payment, Invoice.number)
        .join(Invoice, Invoice.id == Payment.invoice_id)
        .where(on(Payment))
        .where(Payment.received_at >= start, Payment.received_at < end)
    )
    found += [
        Entry(_aware(p.received_at), "opd_bill", number, p.mode, p.amount_paise, p.device_id)
        for p, number in paid
    ]

    cancelled = session.execute(
        select(InvoiceVoid, Invoice.number)
        .join(Invoice, Invoice.id == InvoiceVoid.invoice_id)
        .where(on(InvoiceVoid))
        .where(InvoiceVoid.voided_at >= start, InvoiceVoid.voided_at < end)
    )
    for void, number in cancelled:
        for p in session.scalars(select(Payment).where(Payment.invoice_id == void.invoice_id)):
            at = _aware(void.voided_at)
            found.append(Entry(at, "opd_cancel", number, p.mode, -p.amount_paise, void.device_id))

    receipts = session.scalars(
        select(IpdReceipt)
        .where(on(IpdReceipt))
        .where(IpdReceipt.received_at >= start, IpdReceipt.received_at < end)
    )
    for r in receipts:
        refund = r.kind == ReceiptKind.REFUND
        source = "ipd_refund" if refund else "ipd_deposit"
        amount = -r.amount_paise if refund else r.amount_paise
        found.append(Entry(_aware(r.received_at), source, r.number, r.mode, amount, r.device_id))

    voided = session.execute(
        select(IpdVoid, IpdReceipt)
        .join(IpdReceipt, IpdReceipt.id == IpdVoid.target_id)
        .where(IpdVoid.target_kind == "receipt", on(IpdVoid))
        .where(IpdVoid.voided_at >= start, IpdVoid.voided_at < end)
    )
    for ipd_void, r in voided:
        amount = r.amount_paise if r.kind == ReceiptKind.REFUND else -r.amount_paise
        found.append(
            Entry(
                _aware(ipd_void.voided_at),
                "ipd_cancel",
                r.number,
                r.mode,
                amount,
                ipd_void.device_id,
            )
        )

    return sorted(found, key=lambda e: (e.at, e.number))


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


# ---- closing by itself ---------------------------------------------------------------------------

SYSTEM = "system"  # closed_by_id of a closing the computer made


def current_day(session: Session, now: datetime) -> date:
    """The hospital's day that is running at ``now``."""
    return day_of(now, policy(session).day_ends_min)


def days_to_close(session: Session, *, now: datetime) -> list[date]:
    """Days that have ended with money taken on this computer and no closing yet, oldest first
    (at most ``CATCH_UP_DAYS`` back)."""
    rule = policy(session)
    device_id = this_device(session)
    today = day_of(now, rule.day_ends_min)
    closed = set(
        session.scalars(select(DayClosing.closing_date).where(DayClosing.device_id == device_id))
    )
    first = today - timedelta(days=CATCH_UP_DAYS)
    start, _ = day_bounds(first, rule.day_ends_min)
    _, end = day_bounds(today - timedelta(days=1), rule.day_ends_min)
    taken_on = {day_of(e.at, rule.day_ends_min) for e in _entries(session, device_id, start, end)}
    return sorted(d for d in taken_on if d < today and d not in closed)


def close_automatically(session: Session, *, now: datetime) -> list[DayClosing]:
    """Close every ended day with money taken on this computer: its totals by mode, no cash
    count. Does nothing when the hospital closes by hand (a count must never be overwritten).
    The caller commits."""
    if policy(session).manual:
        return []
    made: list[DayClosing] = []
    device_id = this_device(session)
    for day in days_to_close(session, now=now):
        taken = takings(session, device_id=device_id, day=day)
        closing = DayClosing(
            closing_date=day, cash_paise=taken.cash, upi_paise=taken.upi, card_paise=taken.card,
            entries=len(taken.entries), cash_counted_paise=0, difference_paise=0, reason="",
            supersedes_id=None, closed_at=now, closed_by_id=SYSTEM, automatic=True,
        )  # fmt: skip
        session.add(closing)
        session.flush()
        audit.record(
            session, action="billing.day_closed_automatically", now=now, actor_id=SYSTEM,
            entity_type="day_closing", entity_id=closing.id,
            detail={"date": day.isoformat(), "entries": closing.entries},
        )  # fmt: skip
        made.append(closing)
    return made
