"""Interim and final bills for an admission (docs/IPD.md, part 5).

A bill is a copy of the charges standing at that moment, with GST on room rent and what the
family has paid so far. It never changes afterwards.

* **Interim bill** (``S1/26-27/00001``): a statement while the patient is still in, usually for a
  running bill. As many as needed.
* **Final bill** (``B1/26-27/00001``): made after the discharge is entered. Once it stands, the
  stay and its charges are locked: a mistake is put right by cancelling the bill (with a reason),
  correcting, and making it again. Deposits and refunds stay open, because the balance is settled
  after the bill.

Both billing modes end here: under "bill at discharge" the final bill posts the whole stay's daily
charges first; under a running bill most are posted already by ``post_running_bills``.
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.core.ids import uuid7
from vshms.ipd import admissions as adm
from vshms.ipd import charges, deposits
from vshms.ipd.models import (
    Admission,
    Bed,
    BedCategory,
    BillingMode,
    BillKind,
    ChargeKind,
    IpdBill,
    IpdBillLine,
    IpdVoid,
)
from vshms.patients.models import Patient
from vshms.stock.numbers import document_number

LETTERS = {BillKind.INTERIM: "S", BillKind.FINAL: "B"}


class BillError(Exception):
    """A bill was refused; the message says why in plain words."""


def bills(session: Session, admission_id: str) -> list[tuple[IpdBill, bool]]:
    """Every bill of the admission in the order made, with whether it was cancelled."""
    voided = set(session.scalars(select(IpdVoid.target_id).where(IpdVoid.target_kind == "bill")))
    rows = session.scalars(
        select(IpdBill)
        .where(IpdBill.admission_id == admission_id)
        .order_by(IpdBill.created_at, IpdBill.number)
    )
    return [(b, b.id in voided) for b in rows]


def bill_lines(session: Session, bill_id: str) -> list[IpdBillLine]:
    return list(
        session.scalars(
            select(IpdBillLine)
            .where(IpdBillLine.bill_id == bill_id)
            .order_by(IpdBillLine.charge_date, IpdBillLine.kind, IpdBillLine.description)
        )
    )


def make_bill(
    session: Session, *, admission_id: str, kind: BillKind, entry: adm.Entry, device_code: str,
    today: date, room_gst: charges.RoomGst,
) -> IpdBill:  # fmt: skip
    """Post any daily charges still missing, then copy the account into a numbered bill."""
    kind = BillKind(kind)
    try:
        state = adm.get(session, admission_id)
    except adm.AdmissionError as error:
        raise BillError(str(error)) from error
    if adm.final_bill(session, admission_id) is not None:
        raise BillError("This stay already has a final bill: cancel it to make a new one")
    if kind == BillKind.FINAL and state.discharge is None:
        raise BillError("Enter the discharge before making the final bill")
    if kind == BillKind.INTERIM and state.discharge is not None:
        raise BillError("The patient has been discharged: make the final bill")
    charges.sync_daily_charges(session, admission_id=admission_id, entry=entry)
    standing = charges.standing(session, admission_id)
    try:
        number = document_number(session, IpdBill.number, LETTERS[kind], device_code, today)
    except ValueError as error:
        raise BillError(str(error)) from error

    bill_id = uuid7()
    lines = []
    for charge in standing:
        category = session.get(BedCategory, charge.category_id) if charge.category_id else None
        rate_bp = charges.gst_rate_bp(charge.kind, category, charge.rate_paise, room_gst)
        lines.append(IpdBillLine(
            bill_id=bill_id, charge_id=charge.id, charge_date=charge.charge_date,
            kind=charge.kind, description=charge.description, qty=charge.qty,
            rate_paise=charge.rate_paise, amount_paise=charge.amount_paise, gst_rate_bp=rate_bp,
            gst_paise=charges.gst_on(charge.amount_paise, rate_bp),
        ))  # fmt: skip
    deposited, refunded = deposits.money_in_and_out(session, admission_id)
    subtotal = sum(line.amount_paise for line in lines)
    gst = sum(line.gst_paise for line in lines)
    bill = IpdBill(id=bill_id, number=number, admission_id=admission_id, kind=kind.value,
                   bill_date=today, created_at=adm.utc(entry.now), charges_paise=subtotal,
                   gst_paise=gst, total_paise=subtotal + gst, paid_paise=deposited - refunded,
                   balance_paise=subtotal + gst - (deposited - refunded),
                   billed_by_id=entry.actor_id)  # fmt: skip
    session.add(bill)
    session.flush()  # the bill before its lines (foreign key)
    session.add_all(lines)
    session.flush()
    audit.record(session, action=f"ipd.bill.{kind.value}", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission_id,
                 detail={"number": number, "total_paise": subtotal + gst})  # fmt: skip
    return bill


def cancel_bill(session: Session, *, bill_id: str, reason: str, entry: adm.Entry) -> IpdVoid:
    """Cancel a wrong bill. It stays on record, marked cancelled; a final bill's stay and charges
    can then be corrected and the bill made again with a new number."""
    bill = session.get(IpdBill, bill_id)
    if bill is None:
        raise BillError("No such bill")
    if session.scalars(select(IpdVoid).where(IpdVoid.target_id == bill.id)).first():
        raise BillError("This bill is already cancelled")
    why = " ".join(reason.split())
    if not why:
        raise BillError("Say why the bill is being cancelled")
    row = IpdVoid(target_id=bill.id, target_kind="bill", reason=why,
                  voided_at=adm.utc(entry.now), voided_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="ipd.bill.voided", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=bill.admission_id,
                 detail={"number": bill.number})  # fmt: skip
    return row


def post_running_bills(session: Session, *, entry: adm.Entry) -> int:
    """Post the day's bed, nursing and visit charges for every patient in a bed on a running bill.
    Safe to call as often as wanted (it only adds what is missing). There is no background job
    queue yet, so the bed board and admission page call it when they open (part 6).
    Returns the number of lines added."""
    added = 0
    for state in adm.current(session):
        if state.admission.billing_mode == BillingMode.RUNNING:
            result = charges.sync_daily_charges(
                session, admission_id=state.admission.id, entry=entry
            )
            added += result.added
    return added


# ---- the printed bill -------------------------------------------------------------------------


@dataclass
class Group:
    """Bill lines for the same item at the same rate and GST, shown as one printed line."""

    kind: str
    description: str
    first: date
    last: date
    qty: int
    rate_paise: int
    gst_rate_bp: int
    amount_paise: int
    gst_paise: int


# The order groups are printed in: the daily charges first, then everything else.
KIND_ORDER = [k.value for k in ChargeKind]


def grouped(lines: list[IpdBillLine]) -> list[Group]:
    """Combine lines for the same item, rate and GST (five days of "Bed charges: General" become
    one line of quantity 5 from the first day to the last). Presentation only: the bill's lines
    and totals are unchanged, and the amounts add up to the same total."""
    found: dict[tuple[str, str, int, int], Group] = {}
    for line in sorted(lines, key=lambda x: x.charge_date):
        key = (line.kind, line.description, line.rate_paise, line.gst_rate_bp)
        group = found.get(key)
        if group is None:
            found[key] = Group(line.kind, line.description, line.charge_date, line.charge_date,
                               line.qty, line.rate_paise, line.gst_rate_bp, line.amount_paise,
                               line.gst_paise)  # fmt: skip
            continue
        group.last = line.charge_date
        group.qty += line.qty
        group.amount_paise += line.amount_paise
        group.gst_paise += line.gst_paise

    def order(g: Group) -> tuple[int, date, str]:
        rank = KIND_ORDER.index(g.kind) if g.kind in KIND_ORDER else len(KIND_ORDER)
        return rank, g.first, g.description

    return sorted(found.values(), key=order)


@dataclass(frozen=True)
class Sheet:
    """Everything the printed bill shows."""

    bill: IpdBill
    cancelled: bool
    lines: list[IpdBillLine]
    admission: Admission
    patient_uhid: str
    admitted_at: datetime  # Indian time
    discharged_at: datetime | None
    beds: list[str]  # 'G-01 (General)', in the order used
    doctor: str

    @property
    def groups(self) -> list[Group]:
        return grouped(self.lines)


def sheet(session: Session, bill_id: str) -> Sheet | None:
    bill = session.get(IpdBill, bill_id)
    if bill is None:
        return None
    admission = session.get(Admission, bill.admission_id)
    patient = session.get(Patient, admission.patient_id) if admission else None
    if admission is None or patient is None:
        return None
    now = adm.state(session, admission)
    discharge = now.discharge
    labels: list[str] = []
    for stay in now.stays:
        bed = session.get(Bed, stay.bed_id)
        category = session.get(BedCategory, bed.category_id) if bed else None
        label = f"{bed.label} ({category.name})" if bed and category else ""
        if label and label not in labels:
            labels.append(label)
    doctor = session.get(Practitioner, admission.doctor_id) if admission.doctor_id else None
    voided = session.scalars(select(IpdVoid).where(IpdVoid.target_id == bill.id)).first()
    return Sheet(
        bill=bill, cancelled=voided is not None, lines=bill_lines(session, bill.id),
        admission=admission, patient_uhid=patient.uhid,
        admitted_at=adm.utc(admission.admitted_at).astimezone(INDIA),
        discharged_at=adm.utc(discharge.discharged_at).astimezone(INDIA) if discharge else None,
        beds=labels, doctor=doctor.full_name if doctor else "",
    )  # fmt: skip
