"""The bed board: every ward and bed, and who is in it now (docs/IPD.md, part 6).

Read-only. A bed that two computers gave out while offline (PLAN.md 5.4, class D) shows both
patients and is marked as a conflict, so staff can move one of them.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import beds, charges
from vshms.ipd.models import Bed, BedCategory, Ward
from vshms.patients.models import Patient


@dataclass(frozen=True)
class Occupant:
    admission_id: str
    number: str
    patient_name: str
    uhid: str
    since: datetime  # Indian time of the admission
    days: int  # bed days so far, under the hospital's rule
    billing_mode: str


@dataclass(frozen=True)
class Tile:
    bed: Bed
    category: BedCategory
    occupants: list[Occupant]

    @property
    def status(self) -> str:
        if len(self.occupants) > 1:
            return "conflict"
        if self.occupants:
            return "occupied"
        return "free" if self.bed.active else "out"


@dataclass(frozen=True)
class WardBoard:
    ward: Ward
    tiles: list[Tile]

    def count(self, status: str) -> int:
        return sum(1 for t in self.tiles if t.status == status)


def _occupant(session: Session, state: adm.AdmissionState, as_of: datetime) -> Occupant:
    patient = session.get(Patient, state.admission.patient_id)
    return Occupant(
        admission_id=state.admission.id, number=state.admission.number,
        patient_name=patient.name if patient else "", uhid=patient.uhid if patient else "",
        since=adm.utc(state.admission.admitted_at).astimezone(INDIA),
        days=len(charges.expected_days(session, state.admission.id, as_of=as_of)),
        billing_mode=state.admission.billing_mode,
    )  # fmt: skip


def board(session: Session, *, as_of: datetime) -> list[WardBoard]:
    in_bed: dict[str, list[Occupant]] = {}
    for state in adm.current(session):
        if state.current_bed_id:
            in_bed.setdefault(state.current_bed_id, []).append(_occupant(session, state, as_of))
    return [
        WardBoard(w.ward, [Tile(bed, category, in_bed.get(bed.id, [])) for bed, category in w.beds])
        for w in beds.wards(session)
        if w.ward.active or any(in_bed.get(bed.id) for bed, _ in w.beds)
    ]


def free_beds(session: Session) -> list[tuple[Ward, Bed, BedCategory]]:
    """Beds in service with nobody in them, ward by ward, for the admission form."""
    taken = set(adm.occupied_beds(session))
    return [
        (w.ward, bed, category)
        for w in beds.wards(session)
        if w.ward.active
        for bed, category in w.beds
        if bed.active and bed.id not in taken
    ]
