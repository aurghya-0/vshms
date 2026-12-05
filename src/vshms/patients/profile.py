"""One patient's page: their details, OPD visits, bills and admissions, all read-only.

Nothing here changes a record; it gathers what the other modules already keep about a patient.
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.billing.models import Invoice, InvoiceVoid
from vshms.ipd import admissions as adm
from vshms.ipd.models import Admission
from vshms.opd.models import QueueToken
from vshms.patients.models import Patient
from vshms.patients.services import age_label, get_by_uhid


def masked(number: str, shown: int = 4) -> str:
    """An ID number with all but its last few characters hidden, as the screens show it."""
    clean = number.replace("-", "").replace(" ", "")
    if len(clean) <= shown:
        return clean
    return "•" * (len(clean) - shown) + clean[-shown:]


@dataclass(frozen=True)
class Visit:
    day: date
    token: str
    doctor: str
    status: str


@dataclass(frozen=True)
class Bill:
    id: str
    number: str
    day: date
    net_paise: int
    cancelled: bool


@dataclass(frozen=True)
class Stay:
    id: str
    number: str
    admitted_at: datetime
    discharged_at: datetime | None


@dataclass(frozen=True)
class Profile:
    patient: Patient
    age: str
    abha: str
    visits: list[Visit]
    bills: list[Bill]
    stays: list[Stay]


def profile(session: Session, uhid: str, today: date) -> Profile | None:
    """Everything about the patient with this UHID, newest first; None if there is none."""
    patient = get_by_uhid(session, uhid)
    if patient is None:
        return None
    doctors = {d.id: d.full_name for d in session.scalars(select(Practitioner))}
    visits = [
        Visit(t.queue_date, t.token, doctors.get(t.practitioner_id, ""), t.status)
        for t in session.scalars(
            select(QueueToken).where(QueueToken.patient_id == patient.id)
            .order_by(QueueToken.queue_date.desc(), QueueToken.issued_at.desc())
        )
    ]  # fmt: skip
    cancelled = set(session.scalars(select(InvoiceVoid.invoice_id)))
    bills = [
        Bill(i.id, i.number, i.invoice_date, i.net_paise, i.id in cancelled)
        for i in session.scalars(
            select(Invoice).where(Invoice.patient_id == patient.id)
            .order_by(Invoice.invoice_date.desc(), Invoice.created.desc())
        )
    ]  # fmt: skip
    voided = adm.voided_ids(session)
    stays = []
    for row in session.scalars(
        select(Admission).where(Admission.patient_id == patient.id)
        .order_by(Admission.admitted_at.desc())
    ):  # fmt: skip
        if row.id in voided:
            continue
        state = adm.state(session, row, voided)
        out = state.discharge.discharged_at if state.discharge else None
        stays.append(Stay(row.id, row.number, adm.utc(row.admitted_at),
                          adm.utc(out) if out else None))  # fmt: skip
    return Profile(patient, age_label(patient, today), masked(patient.abha) if patient.abha else "",
                   visits, bills, stays)  # fmt: skip
