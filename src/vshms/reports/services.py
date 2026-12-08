"""The Phase 1 reports (docs/CLOSING.md, part 3): read-only views over records other modules
keep. Each takes a ``Session`` and a date range and returns plain rows that the screen, the CSV
file and the printout all show.

Which days count:

- Closings and collections use the hospital's day (it ends at the time set for closing, 10 pm
  unless changed), so they match what each computer closed.
- The census and doctor-wise revenue use calendar dates in Indian time, like bill dates.
- Dues are what is owed now, whatever the dates.

Money is in paise. Nothing here writes.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.billing import closing
from vshms.billing.models import Invoice, InvoiceVoid, Payment
from vshms.core.accounts import User
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import deposits
from vshms.ipd.charges import RoomGst
from vshms.ipd.models import Admission, IpdCharge
from vshms.opd.models import QueueToken
from vshms.patients.models import Patient
from vshms.tariff.models import StayBill

MAX_DAYS = 366  # a longer range is refused: a year at a time keeps the screen quick


class ReportError(Exception):
    """The report could not be made; the message says why, in plain words."""


def check_range(first: date, last: date) -> None:
    if first > last:
        raise ReportError("The first day comes after the last day.")
    if (last - first).days + 1 > MAX_DAYS:
        raise ReportError("Choose at most a year at a time.")


def days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def local_bounds(first: date, last: date) -> tuple[datetime, datetime]:
    """Calendar days in Indian time, as UTC without a zone (as SQLite stores times)."""
    start = datetime.combine(first, time(), INDIA).astimezone(UTC).replace(tzinfo=None)
    end = datetime.combine(last + timedelta(days=1), time(), INDIA).astimezone(UTC)
    return start, end.replace(tzinfo=None)


def local_day(moment: datetime) -> date:
    return adm.utc(moment).astimezone(INDIA).date()


def _voided_invoices(session: Session) -> set[str]:
    return set(session.scalars(select(InvoiceVoid.invoice_id)))


def _stay_invoices(session: Session) -> set[str]:
    """Bills made from the tariff card (an IPD stay billed without beds)."""
    return set(session.scalars(select(StayBill.invoice_id)))


# ---- discounts ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class DiscountRow:
    day: date
    number: str
    kind: str  # "OPD" or "IPD" (a tariff-card bill)
    patient: str
    uhid: str
    doctor: str
    billed_by: str
    subtotal_paise: int
    discount_paise: int
    reason: str


def discounts(session: Session, first: date, last: date) -> list[DiscountRow]:
    """Every bill with a discount, by bill date, with who gave it and why (owner's decision,
    08-12-2026). Cancelled bills are left out."""
    check_range(first, last)
    cancelled = _voided_invoices(session)
    stays = _stay_invoices(session)
    found = session.execute(
        select(Invoice, Patient.name, Patient.uhid)
        .join(Patient, Patient.id == Invoice.patient_id)
        .where(Invoice.invoice_date >= first, Invoice.invoice_date <= last,
               Invoice.discount_paise > 0)
        .order_by(Invoice.invoice_date, Invoice.number)
    ).all()  # fmt: skip
    return [
        DiscountRow(
            invoice.invoice_date, invoice.number, "IPD" if invoice.id in stays else "OPD", name,
            uhid, invoice.doctor_name, invoice.billed_by_name, invoice.subtotal_paise,
            invoice.discount_paise, invoice.discount_reason,
        )
        for invoice, name, uhid in found
        if invoice.id not in cancelled
    ]  # fmt: skip


# ---- every computer's closing ------------------------------------------------------------------


@dataclass(frozen=True)
class ClosingRow:
    day: date
    computer: str
    cash_paise: int
    upi_paise: int
    card_paise: int
    entries: int
    automatic: bool
    counted_paise: int | None  # None: closed by itself, no count
    difference_paise: int | None
    reason: str
    closed_by: str
    closed_at: datetime

    @property
    def total_paise(self) -> int:
        return self.cash_paise + self.upi_paise + self.card_paise


def closings(session: Session, first: date, last: date) -> list[ClosingRow]:
    """Each computer's current closing for each day, by day then computer."""
    check_range(first, last)
    names = {u.id: u.full_name for u in session.scalars(select(User))}
    rows: list[ClosingRow] = []
    for day in days(first, last):
        for c in closing.closings_on(session, day):
            who = "This computer, by itself" if c.automatic else names.get(c.closed_by_id, "")
            rows.append(ClosingRow(
                day, c.device_id, c.cash_paise, c.upi_paise, c.card_paise, c.entries,
                c.automatic, None if c.automatic else c.cash_counted_paise,
                None if c.automatic else c.difference_paise, c.reason, who,
                adm.utc(c.closed_at),
            ))  # fmt: skip
    return rows


# ---- collections ----------------------------------------------------------------------------

SOURCE_GROUPS = {
    "opd_bill": "OPD bills", "opd_cancel": "OPD bills",
    "ipd_deposit": "IPD deposits and refunds", "ipd_refund": "IPD deposits and refunds",
    "ipd_cancel": "IPD deposits and refunds",
}  # fmt: skip
STAY_GROUP = "IPD bills"  # bills from the tariff card are paid like OPD bills


@dataclass(frozen=True)
class CollectionRow:
    day: date
    computer: str
    source: str
    cash_paise: int
    upi_paise: int
    card_paise: int
    entries: int

    @property
    def total_paise(self) -> int:
        return self.cash_paise + self.upi_paise + self.card_paise


def collections(session: Session, first: date, last: date) -> list[CollectionRow]:
    """Money taken less money given back, by hospital day, computer and source, with each mode.
    Cancelling a bill or receipt gives money back on the day and computer that cancelled it."""
    check_range(first, last)
    ends = closing.policy(session).day_ends_min
    start, _ = closing.day_bounds(first, ends)
    _, end = closing.day_bounds(last, ends)
    stay_numbers = set(
        session.scalars(select(Invoice.number).where(Invoice.id.in_(_stay_invoices(session))))
    )
    totals: dict[tuple[date, str, str], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for e in closing.entries_between(session, start, end):
        group = SOURCE_GROUPS[e.source]
        if e.source.startswith("opd") and e.number in stay_numbers:
            group = STAY_GROUP
        row = totals[(closing.day_of(e.at, ends), e.device, group)]
        row[{"Cash": 0, "UPI": 1, "Card": 2}.get(e.mode, 0)] += e.amount_paise
        row[3] += 1
    return [
        CollectionRow(day, computer, source, *amounts)
        for (day, computer, source), amounts in sorted(totals.items())
    ]


# ---- daily census ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CensusRow:
    day: date
    opd_visits: int
    new_patients: int  # their first OPD visit
    admissions: int
    discharges: int
    in_hospital: int  # at the end of the day


@dataclass(frozen=True)
class _Stay:
    admitted: datetime
    discharged: datetime | None


def _stays(session: Session) -> list[_Stay]:
    """Inpatient stays: admissions to a bed (not cancelled), and stays billed from the tariff
    card (their bill not cancelled)."""
    voided = adm.voided_ids(session)
    found = []
    for admission in session.scalars(select(Admission)):
        if admission.id in voided:
            continue
        s = adm.state(session, admission, voided)
        found.append(_Stay(adm.utc(admission.admitted_at), s.ends_at))
    cancelled = _voided_invoices(session)
    for bill in session.scalars(select(StayBill)):
        if bill.invoice_id not in cancelled:
            found.append(_Stay(adm.utc(bill.admitted_at), adm.utc(bill.discharged_at)))
    return found


def census(session: Session, first: date, last: date) -> list[CensusRow]:
    """For each calendar day: OPD visits (tokens issued) and how many were a patient's first,
    admissions, discharges, and patients in hospital at midnight."""
    check_range(first, last)
    tokens = session.execute(
        select(QueueToken.queue_date, QueueToken.patient_id).where(
            QueueToken.queue_date >= first, QueueToken.queue_date <= last
        )
    ).all()
    first_visit = dict(
        session.execute(
            select(QueueToken.patient_id, func.min(QueueToken.queue_date)).group_by(
                QueueToken.patient_id
            )
        ).all()
    )
    stays = _stays(session)
    rows = []
    for day in days(first, last):
        midnight = datetime.combine(day + timedelta(days=1), time(), INDIA).astimezone(UTC)
        visits = [p for d, p in tokens if d == day]
        rows.append(CensusRow(
            day, len(visits), sum(1 for p in visits if first_visit.get(p) == day),
            sum(1 for s in stays if local_day(s.admitted) == day),
            sum(1 for s in stays if s.discharged and local_day(s.discharged) == day),
            sum(1 for s in stays
                if s.admitted < midnight and (s.discharged is None or s.discharged >= midnight)),
        ))  # fmt: skip
    return rows


# ---- doctor-wise revenue --------------------------------------------------------------------

NO_DOCTOR = "No doctor named"


@dataclass(frozen=True)
class DoctorRow:
    doctor: str
    opd_bills: int
    opd_paise: int
    ipd_bills: int  # bills from the tariff card
    ipd_bill_paise: int
    ipd_charges_paise: int  # charges on stays in a bed, by the admitting doctor

    @property
    def total_paise(self) -> int:
        return self.opd_paise + self.ipd_bill_paise + self.ipd_charges_paise


def doctor_revenue(session: Session, first: date, last: date) -> list[DoctorRow]:
    """Billed amounts by doctor: OPD bills and tariff-card IPD bills by their bill date (net of
    discount, cancelled bills left out), and charges on stays in a bed by the day they are for,
    under the admitting doctor (reversed charges net out). Billed, not collected."""
    check_range(first, last)
    cancelled = _voided_invoices(session)
    stays = _stay_invoices(session)
    sums: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0])
    invoices = session.scalars(
        select(Invoice).where(Invoice.invoice_date >= first, Invoice.invoice_date <= last)
    )
    for invoice in invoices:
        if invoice.id in cancelled:
            continue
        row = sums[invoice.doctor_name.strip() or NO_DOCTOR]
        if invoice.id in stays:
            row[2] += 1
            row[3] += invoice.net_paise
        else:
            row[0] += 1
            row[1] += invoice.net_paise
    doctors = {p.id: p.full_name for p in session.scalars(select(Practitioner))}
    voided = adm.voided_ids(session)
    charged = session.execute(
        select(Admission.id, Admission.doctor_id, func.sum(IpdCharge.amount_paise))
        .join(IpdCharge, IpdCharge.admission_id == Admission.id)
        .where(IpdCharge.charge_date >= first, IpdCharge.charge_date <= last)
        .group_by(Admission.id, Admission.doctor_id)
    ).all()
    for admission_id, doctor_id, amount in charged:
        if admission_id not in voided and amount:
            sums[doctors.get(doctor_id or "", "") or NO_DOCTOR][4] += int(amount)
    return sorted(
        (DoctorRow(name, *v) for name, v in sums.items()),
        key=lambda r: (r.doctor == NO_DOCTOR, -r.total_paise, r.doctor),
    )


# ---- outstanding dues -----------------------------------------------------------------------


@dataclass(frozen=True)
class DueRow:
    kind: str  # "OPD bill", "IPD bill", "IPD stay"
    number: str
    day: date
    patient: str
    uhid: str
    billed_paise: int
    paid_paise: int
    in_hospital: bool = False

    @property
    def owed_paise(self) -> int:
        return self.billed_paise - self.paid_paise


def dues(session: Session, *, now: datetime, room_gst: RoomGst) -> list[DueRow]:
    """What patients still owe now: bills not fully paid (cancelled ones left out), and stays in
    a bed whose charges are more than the deposits kept, oldest first."""
    cancelled = _voided_invoices(session)
    stays = _stay_invoices(session)
    paid = dict(
        session.execute(
            select(Payment.invoice_id, func.sum(Payment.amount_paise)).group_by(Payment.invoice_id)
        ).all()
    )
    rows: list[DueRow] = []
    for invoice, patient in session.execute(
        select(Invoice, Patient).join(Patient, Patient.id == Invoice.patient_id)
    ):
        received = int(paid.get(invoice.id) or 0)
        if invoice.id in cancelled or received >= invoice.net_paise:
            continue
        kind = "IPD bill" if invoice.id in stays else "OPD bill"
        rows.append(DueRow(kind, invoice.number, invoice.invoice_date, patient.name,
                           patient.uhid, invoice.net_paise, received))  # fmt: skip
    voided = adm.voided_ids(session)
    for admission, patient in session.execute(
        select(Admission, Patient).join(Patient, Patient.id == Admission.patient_id)
    ):
        if admission.id in voided:
            continue
        account = deposits.account(session, admission.id, as_of=now, room_gst=room_gst)
        if account.balance_paise >= 0:
            continue
        state = adm.state(session, admission, voided)
        kept = account.deposits_paise - account.refunds_paise
        rows.append(DueRow("IPD stay", admission.number, local_day(admission.admitted_at),
                           patient.name, patient.uhid, account.charges_paise, kept,
                           in_hospital=state.discharge is None))  # fmt: skip
    return sorted(rows, key=lambda r: (r.day, r.number))
