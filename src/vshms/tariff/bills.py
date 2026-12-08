"""IPD bills from the tariff card, for a stay entered only at billing time (docs/adr/0009).

The bill is an ordinary ``Invoice`` in its own number series (letter H), so it is paid, listed,
counted in the day closing and cancelled exactly like an OPD bill. ``StayBill`` records the
stay. Rates are copied from the card into the lines; the card changing later never alters a
bill. Days are counted by the hospital's IPD rule (Settings → Wards and beds)."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import pairwise

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.billing import services as billing
from vshms.billing.models import PAYMENT_MODES, Invoice, InvoiceLine, InvoiceVoid, Payment
from vshms.core import audit
from vshms.ipd import charges as ipd_charges
from vshms.ipd.beddays import BedDay, Span, bed_days
from vshms.patients.models import Patient
from vshms.stock.numbers import document_number
from vshms.tariff import card as tariff
from vshms.tariff.models import StayBill, StayMove, TariffCharge, TariffRoom, Unit

LETTER = "H"
DEPARTMENT = "IPD"
MAX_QTY = 999
OTHER = "other"  # a line typed in, not on the card
EARLIEST_YEAR = 2000
MAX_STAY_DAYS = 366  # longer is a typing mistake in the dates; split a longer stay


class StayBillError(Exception):
    """A bill was refused; the message says why in plain words."""


@dataclass(frozen=True)
class Line:
    charge_id: str  # OTHER for a line typed in
    name: str
    unit: str
    qty: int
    rate_paise: int
    room_rent: bool = False
    room_id: str = ""  # a room charge: the room it is for
    icu: bool = False  # ... and whether that room is ICU (no GST on its rent)

    @property
    def amount_paise(self) -> int:
        return self.qty * self.rate_paise


@dataclass(frozen=True)
class Wanted:
    """A line as asked for on the bill screen. The rate counts only for a line typed in; the
    room only for a room charge."""

    charge_id: str
    qty: int
    name: str = ""
    rate_paise: int | None = None
    room_id: str = ""


@dataclass(frozen=True)
class Move:
    """The patient was moved to ``room_id`` at ``moved_at``."""

    room_id: str
    moved_at: datetime


@dataclass(frozen=True)
class StayRequest:
    patient_id: str
    room_id: str  # the room the patient was admitted to
    admitted_at: datetime
    discharged_at: datetime
    lines: list[Wanted]
    mode: str
    moves: list[Move] = field(default_factory=list)
    doctor_name: str = ""
    discount_paise: int = 0
    discount_reason: str = ""
    received_paise: int | None = None  # None: the whole amount
    billed_by_id: str = ""
    billed_by_name: str = ""


@dataclass(frozen=True)
class RoomDays:
    room: TariffRoom
    days: int
    first: bool  # the room of the admission: once-a-stay charges are at its rate
    since: datetime  # when the patient first came to it


def _check_dates(admitted_at: datetime, discharged_at: datetime) -> None:
    """A date typed with a wrong year (a half-typed 0020) must not become a bill for centuries."""
    if admitted_at.year < EARLIEST_YEAR or discharged_at.year < EARLIEST_YEAR:
        raise StayBillError("Check the dates: the year looks wrong.")
    if discharged_at < admitted_at:
        raise StayBillError("The discharge must be after the admission.")
    if discharged_at - admitted_at > timedelta(days=MAX_STAY_DAYS):
        raise StayBillError(f"A stay longer than {MAX_STAY_DAYS} days: check the dates.")


def _room(session: Session, room_id: str) -> TariffRoom:
    room = session.get(TariffRoom, room_id)
    if room is None or room.deleted or not room.active:
        raise StayBillError("Choose the room category.")
    return room


def room_days(
    session: Session, room_id: str, admitted_at: datetime, discharged_at: datetime,
    moves: list[Move] | None = None,
) -> list[RoomDays]:  # fmt: skip
    """The rooms of a stay, in order, with the days charged in each by the hospital's IPD rule
    (calendar days by default). On a day with a move, the dearer room counts, as for
    admissions. A room may come up with no days of its own (left on the day it was entered)."""
    _check_dates(admitted_at, discharged_at)
    steps = [Move(room_id, admitted_at), *sorted(moves or [], key=lambda m: m.moved_at)]
    for before, after in pairwise(steps):
        if not admitted_at < after.moved_at < discharged_at:
            raise StayBillError("A move must be after the admission and before the discharge.")
        if after.moved_at == before.moved_at:
            raise StayBillError("Two moves cannot be at the same time.")
        if after.room_id == before.room_id:
            raise StayBillError("A move must be to a different room category.")
    current = tariff.card(session)
    rent = next((c for c in current.room_charges if c.room_rent), None)
    rooms = {step.room_id: _room(session, step.room_id) for step in steps}
    spans = [
        Span(step.room_id, (current.rate(rent.id, step.room_id) or 0) if rent else 0,
             step.moved_at, steps[i + 1].moved_at if i + 1 < len(steps) else discharged_at)
        for i, step in enumerate(steps)
    ]  # fmt: skip
    charged = bed_days(spans, policy=ipd_charges.settings(session).policy, as_of=discharged_at)
    if not charged:  # a stay is never less than a day
        charged = [BedDay(admitted_at.date(), room_id)]
    counts: dict[str, int] = {}
    for day in charged:
        counts[day.category_id] = counts.get(day.category_id, 0) + 1
    order: dict[str, datetime] = {}
    for step in steps:
        order.setdefault(step.room_id, step.moved_at)
    return [RoomDays(rooms[rid], counts.get(rid, 0), rid == room_id, since)
            for rid, since in order.items()]  # fmt: skip


def stay_days(session: Session, admitted_at: datetime, discharged_at: datetime) -> int:
    """Days to charge for a stay in one room, by the hospital's IPD rule."""
    _check_dates(admitted_at, discharged_at)
    span = Span("room", 0, admitted_at, discharged_at)
    policy = ipd_charges.settings(session).policy
    return max(1, len(bed_days([span], policy=policy, as_of=discharged_at)))


def room_lines(session: Session, stay: list[RoomDays]) -> list[Line]:
    """The room charges of the card for a stay: once-a-stay charges once, at the admission
    room's rate; the rest once a day in each room. A charge with no rate for a room is left
    out (the card leaves it blank). With more than one room, each line names its room."""
    current = tariff.card(session)
    several = len(stay) > 1
    lines = []
    for part in stay:
        for charge in current.room_charges:
            rate = current.rate(charge.id, part.room.id)
            once = charge.unit == Unit.STAY
            qty = (1 if part.first else 0) if once else part.days
            if rate is None or qty == 0:
                continue
            name = f"{charge.name} ({part.room.name})" if several and not once else charge.name
            lines.append(Line(charge.id, name, charge.unit, qty, rate, charge.room_rent,
                              part.room.id, part.room.icu))  # fmt: skip
    return lines


def _priced(session: Session, stay: list[RoomDays], wanted: Wanted) -> Line:
    if not 1 <= wanted.qty <= MAX_QTY:
        raise StayBillError(f"A quantity must be between 1 and {MAX_QTY}.")
    if wanted.charge_id == OTHER:
        name = " ".join(wanted.name.split())
        if not name or len(name) > 120:
            raise StayBillError("Name each line typed in (up to 120 characters).")
        if wanted.rate_paise is None or not 0 < wanted.rate_paise <= tariff.MAX_RATE_PAISE:
            raise StayBillError(f"Give a rate for {name}.")
        return Line(OTHER, name, Unit.USE, wanted.qty, wanted.rate_paise)
    charge = session.get(TariffCharge, wanted.charge_id)
    if charge is None or charge.deleted or not charge.active:
        raise StayBillError(
            "A line is not on the tariff card any more. Remove it and add it again."
        )
    if not charge.per_room:
        if charge.rate_paise is None:
            raise StayBillError(f"{charge.name} has no rate yet. Set it in Settings → Tariff card.")
        return Line(charge.id, charge.name, charge.unit, wanted.qty, charge.rate_paise)
    part = next((p for p in stay if p.room.id == (wanted.room_id or stay[0].room.id)), None)
    if part is None:
        raise StayBillError(f"{charge.name} is for a room the patient was not in.")
    rate = tariff.card(session).rate(charge.id, part.room.id)
    if rate is None:
        raise StayBillError(f"{charge.name} has no rate for {part.room.name} on the tariff card.")
    several = len(stay) > 1 and charge.unit != Unit.STAY
    name = f"{charge.name} ({part.room.name})" if several else charge.name
    return Line(charge.id, name, charge.unit, wanted.qty, rate, charge.room_rent, part.room.id,
                part.room.icu)  # fmt: skip


def gst_paise(lines: list[Line], room_gst: ipd_charges.RoomGst) -> int:
    """GST on room rent, as for admissions: only a non-ICU room above the daily limit."""
    return sum(
        ipd_charges.gst_on(line.amount_paise, room_gst.rate_bp)
        for line in lines
        if line.room_rent
        and not line.icu
        and line.unit == Unit.DAY
        and line.rate_paise > room_gst.threshold_paise
    )


def make_bill(
    session: Session, request: StayRequest, *, device_code: str, now: datetime, today: date,
    room_gst: ipd_charges.RoomGst,
) -> Invoice:  # fmt: skip
    """Price the lines from the card, number the bill and take the payment. Does not commit."""
    patient = session.get(Patient, request.patient_id)
    if patient is None or patient.deleted:
        raise StayBillError("Choose the patient.")
    if request.mode not in PAYMENT_MODES:
        raise StayBillError("Choose how the patient paid.")
    if request.admitted_at > now or request.discharged_at > now:
        raise StayBillError("The admission and discharge cannot be later than now.")
    stay = room_days(session, request.room_id, request.admitted_at, request.discharged_at,
                     request.moves)  # fmt: skip
    days = sum(part.days for part in stay)
    room = stay[0].room
    lines = [_priced(session, stay, wanted) for wanted in request.lines]
    if not lines:
        raise StayBillError("Add at least one charge before saving the bill.")
    subtotal = sum(line.amount_paise for line in lines)
    discount = min(max(request.discount_paise, 0), subtotal)
    try:
        reason = billing.discount_reason(discount, request.discount_reason)
    except billing.BillingError as error:
        raise StayBillError(str(error)) from error
    gst = gst_paise(lines, room_gst)
    net = subtotal - discount + gst
    received = net if request.received_paise is None else request.received_paise
    if not 0 <= received <= net:
        raise StayBillError("The amount received cannot be more than the bill.")
    try:
        number = document_number(session, Invoice.number, LETTER, device_code, today)
    except ValueError as error:
        raise StayBillError(str(error)) from error
    invoice = Invoice(
        number=number, invoice_date=today, created=now, patient_id=patient.id,
        doctor_name=" ".join(request.doctor_name.split())[:120], subtotal_paise=subtotal,
        discount_paise=discount, discount_reason=reason, net_paise=net,
        billed_by_id=request.billed_by_id,
        billed_by_name=request.billed_by_name,
    )  # fmt: skip
    session.add(invoice)
    session.flush()
    for line in lines:
        code = "" if line.charge_id == OTHER else line.charge_id[:24]
        session.add(InvoiceLine(
            invoice_id=invoice.id, service_code=code,
            name=line.name, department=DEPARTMENT, qty=line.qty, rate_paise=line.rate_paise,
            amount_paise=line.amount_paise,
        ))  # fmt: skip
    session.add(StayBill(
        invoice_id=invoice.id, room_id=room.id, room_name=room.name,
        admitted_at=request.admitted_at, discharged_at=request.discharged_at, days=days,
        gst_paise=gst,
    ))  # fmt: skip
    session.flush()
    stay_bill_id = session.scalars(
        select(StayBill.id).where(StayBill.invoice_id == invoice.id)
    ).one()
    for move in sorted(request.moves, key=lambda m: m.moved_at):
        moved_to = _room(session, move.room_id)
        session.add(StayMove(stay_bill_id=stay_bill_id, room_id=moved_to.id,
                             room_name=moved_to.name, moved_at=move.moved_at))  # fmt: skip
    if received > 0:
        session.add(Payment(invoice_id=invoice.id, mode=request.mode, amount_paise=received,
                            received_at=now, received_by_id=request.billed_by_id))  # fmt: skip
    session.flush()
    audit.record(session, action="tariff.bill_made", now=now, actor_id=request.billed_by_id,
                 entity_type="invoice", entity_id=invoice.id,
                 detail={"number": invoice.number, "days": days})  # fmt: skip
    return invoice


@dataclass(frozen=True)
class Sheet:
    """Everything a saved bill shows and prints."""

    invoice: Invoice
    stay: StayBill
    patient: Patient
    lines: list[InvoiceLine]
    payments: list[Payment] = field(default_factory=list)
    cancelled: bool = False
    moves: list[StayMove] = field(default_factory=list)

    @property
    def paid_paise(self) -> int:
        return sum(p.amount_paise for p in self.payments)

    @property
    def due_paise(self) -> int:
        return self.invoice.net_paise - self.paid_paise


def sheet(session: Session, invoice_id: str) -> Sheet | None:
    stay = session.scalar(select(StayBill).where(StayBill.invoice_id == invoice_id))
    invoice = session.get(Invoice, invoice_id)
    if stay is None or invoice is None:
        return None
    patient = session.get(Patient, invoice.patient_id)
    if patient is None:
        return None
    lines = billing.invoice_lines(session, invoice_id)
    payments = list(session.scalars(select(Payment).where(Payment.invoice_id == invoice_id)))
    cancelled = session.scalar(select(InvoiceVoid.id).where(InvoiceVoid.invoice_id == invoice_id))
    moves = list(session.scalars(
        select(StayMove).where(StayMove.stay_bill_id == stay.id).order_by(StayMove.moved_at)
    ))  # fmt: skip
    return Sheet(invoice, stay, patient, lines, payments, cancelled is not None, moves)
