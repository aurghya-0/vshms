"""Everything the admission page shows about one stay, gathered in one place (docs/IPD.md,
part 6). Read-only: the page's buttons go to ``admissions``, ``charges``, ``deposits`` and
``bills``."""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import beds, bills, board, charges, deposits
from vshms.ipd.models import (
    Bed,
    BedCategory,
    IpdBill,
    IpdCharge,
    IpdReceipt,
    Ward,
)
from vshms.patients.models import Patient


@dataclass(frozen=True)
class StayRow:
    bed: str  # 'G-01 · Female ward · General'
    start: datetime  # Indian time
    end: datetime | None


@dataclass(frozen=True)
class ChargeRow:
    line: IpdCharge
    reversed: bool  # a later line cancels it
    is_reversal: bool
    returnable: int = 0  # a medicine line: how many can still be taken back


@dataclass(frozen=True)
class DailyRow:
    """A bed, nursing or visit line the next bill will add, shown for checking."""

    kind: str
    on: date
    category: str
    rate_paise: int


@dataclass(frozen=True)
class Overview:
    state: adm.AdmissionState
    patient: Patient
    doctor: str
    stays: list[StayRow]
    discharged_at: datetime | None
    days: int
    charges: list[ChargeRow]
    receipts: list[tuple[IpdReceipt, bool]]
    bills: list[tuple[IpdBill, bool]]
    account: deposits.Account
    final_bill: IpdBill | None
    to_add: list[DailyRow]
    to_take_off: int  # daily lines already entered that no longer apply

    @property
    def in_bed(self) -> bool:
        return self.state.discharge is None


def _bed_text(session: Session, bed_id: str) -> str:
    bed = session.get(Bed, bed_id)
    if bed is None:
        return ""
    ward = session.get(Ward, bed.ward_id)
    category = session.get(BedCategory, bed.category_id)
    return " · ".join(x for x in (bed.label, ward.name if ward else "",
                                  category.name if category else "") if x)  # fmt: skip


def _local(moment: datetime) -> datetime:
    return adm.utc(moment).astimezone(INDIA)


def overview(
    session: Session, admission_id: str, *, as_of: datetime, room_gst: charges.RoomGst
) -> Overview | None:
    try:
        state = adm.get(session, admission_id)
    except adm.AdmissionError:
        return None
    patient = session.get(Patient, state.admission.patient_id)
    if patient is None:
        return None
    doctor = (session.get(Practitioner, state.admission.doctor_id)
              if state.admission.doctor_id else None)  # fmt: skip
    every = charges.lines(session, admission_id)
    plan = charges.plan_daily(session, admission_id=admission_id, as_of=as_of)
    reversed_ids = {c.reverses_id for c in every if c.reverses_id}
    returned: dict[str, int] = {}
    for c in every:
        if c.returns_id:
            returned[c.returns_id] = returned.get(c.returns_id, 0) - c.qty
    return Overview(
        state=state, patient=patient, doctor=doctor.full_name if doctor else "",
        stays=[StayRow(_bed_text(session, s.bed_id), _local(s.start),
                       _local(s.end) if s.end else None) for s in state.stays],
        discharged_at=_local(state.discharge.discharged_at) if state.discharge else None,
        days=len(charges.expected_days(session, admission_id, as_of=as_of)),
        charges=[ChargeRow(c, c.id in reversed_ids, c.reverses_id is not None,
                           c.qty - returned.get(c.id, 0) if c.stock_movement_id
                           and not c.returns_id else 0) for c in every],
        receipts=deposits.receipts(session, admission_id),
        bills=bills.bills(session, admission_id),
        account=deposits.account(session, admission_id, as_of=as_of, room_gst=room_gst),
        final_bill=adm.final_bill(session, admission_id),
        to_add=[DailyRow(k, on, c.name, rate) for k, on, c, rate in plan.to_add],
        to_take_off=len(plan.to_reverse),
    )  # fmt: skip


def transfer_beds(session: Session) -> list[tuple[str, str]]:
    """(bed id, label) of the free beds a patient can be moved to."""
    return [(bed.id, f"{bed.label} · {ward.name} · {category.name}")
            for ward, bed, category in board.free_beds(session)]  # fmt: skip


def every_bed(session: Session) -> list[tuple[str, str]]:
    """(bed id, label) of every bed in service, for entering a stay that has ended."""
    return [(bed.id, f"{bed.label} · {w.ward.name} · {category.name}")
            for w in beds.wards(session) if w.ward.active
            for bed, category in w.beds if bed.active]  # fmt: skip
