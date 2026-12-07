"""The bills list: every OPD bill and IPD bill made in a date range, newest first, for finding
and reprinting an earlier bill. Read-only."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from vshms.billing.models import Invoice, InvoiceVoid
from vshms.ipd.models import Admission, IpdBill, IpdVoid
from vshms.patients.models import Patient
from vshms.tariff.models import StayBill

LIMIT = 300  # rows shown at once; a narrower range or a search finds the rest


@dataclass(frozen=True)
class Row:
    kind: str  # "opd", "stay" (tariff card), "interim" or "final"
    id: str
    number: str
    day: date
    patient: str
    uhid: str
    amount_paise: int
    cancelled: bool

    @property
    def link(self) -> str:
        if self.kind == "opd":
            return f"/billing/bills/{self.id}"
        if self.kind == "stay":  # an IPD bill from the tariff card
            return f"/ipd-bills/{self.id}"
        return f"/ipd/bills/{self.id}/print"


@dataclass(frozen=True)
class Register:
    rows: list[Row]
    more: bool  # more bills matched than are shown

    @property
    def total_paise(self) -> int:
        """Bills not cancelled, added up."""
        return sum(r.amount_paise for r in self.rows if not r.cancelled)


def _matches(text: str) -> ColumnElement[bool]:
    needle = f"%{text.replace('%', '').replace('_', '')}%"
    return or_(Patient.name.ilike(needle), Patient.uhid.ilike(needle))


def bills(
    session: Session, *, start: date, end: date, text: str = "", opd: bool = True,
    ipd: bool = False, stay: bool = True,
) -> Register:  # fmt: skip
    """Bills dated ``start`` to ``end`` (both included). ``text`` matches the bill number, the
    patient's name or UHID. ``opd``, ``ipd`` and ``stay`` (IPD bills from the tariff card)
    choose which kinds are listed."""
    typed = text.strip()
    rows: list[Row] = []
    if opd or stay:
        cancelled = set(session.scalars(select(InvoiceVoid.invoice_id)))
        query = (
            select(Invoice, Patient)
            .join(Patient, Patient.id == Invoice.patient_id)
            .where(Invoice.invoice_date >= start, Invoice.invoice_date <= end)
        )
        if typed:
            query = query.where(or_(Invoice.number.ilike(f"%{typed}%"), _matches(typed)))
        stays = set(session.scalars(select(StayBill.invoice_id)))
        if not stay:
            query = query.where(Invoice.id.not_in(select(StayBill.invoice_id)))
        elif not opd:
            query = query.where(Invoice.id.in_(select(StayBill.invoice_id)))
        rows += [
            Row("stay" if i.id in stays else "opd", i.id, i.number, i.invoice_date, p.name,
                p.uhid, i.net_paise, i.id in cancelled)
            for i, p in session.execute(query.limit(LIMIT + 1))
        ]  # fmt: skip
    if ipd:
        voided = set(
            session.scalars(select(IpdVoid.target_id).where(IpdVoid.target_kind == "bill"))
        )
        ipd_query = (
            select(IpdBill, Patient)
            .join(Admission, Admission.id == IpdBill.admission_id)
            .join(Patient, Patient.id == Admission.patient_id)
            .where(IpdBill.bill_date >= start, IpdBill.bill_date <= end)
        )
        if typed:
            ipd_query = ipd_query.where(or_(IpdBill.number.ilike(f"%{typed}%"), _matches(typed)))
        rows += [
            Row(b.kind, b.id, b.number, b.bill_date, p.name, p.uhid, b.total_paise,
                b.id in voided)
            for b, p in session.execute(ipd_query.limit(LIMIT + 1))
        ]  # fmt: skip
    rows.sort(key=lambda r: (r.day, r.number), reverse=True)
    return Register(rows[:LIMIT], len(rows) > LIMIT)
