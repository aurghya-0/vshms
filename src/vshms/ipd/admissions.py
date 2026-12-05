"""Admit, move between beds, discharge, and correct mistakes (docs/IPD.md, part 2).

Each step adds a row; nothing is edited (see ``vshms.ipd.models``). Where a patient was, and
which beds are taken, is worked out from those rows, so a stay entered after the event (the
small-hospital habit of entering the whole stay on the discharge day) is checked exactly like
one entered as it happened:

* a bed holds one patient at a time, and a patient has one admission at a time, at every moment
  from the time entered onwards;
* times run forward: each move is after the previous one, and the discharge after the last move;
* a time in the future is refused; a time more than ``LATE_AFTER`` ago is **late entry**, which
  needs the ``ipd.enter_late`` permission and a reason, and is audited.

Mistakes are cancelled with a void row: a whole admission, the last bed move, or a discharge
(which reopens the admission, if the bed is still free).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.core import audit
from vshms.ipd.models import (
    Admission,
    BedMove,
    BillingMode,
    Discharge,
    DischargeKind,
    IpdBill,
    IpdReceipt,
    IpdVoid,
)
from vshms.ipd.models import Bed as BedRow
from vshms.patients.models import Patient
from vshms.stock.numbers import document_number

# How long after the event a time still counts as "entered as it happened". A workflow default
# for a ward where the nurse types it in a little later, not a legal value.
LATE_AFTER = timedelta(minutes=30)
# Allowance for a computer clock that runs a little behind the one the time was read from.
CLOCK_SKEW = timedelta(minutes=2)


class AdmissionError(Exception):
    """An admission step was refused; the message says why in plain words."""


@dataclass(frozen=True)
class Entry:
    """Who is entering a step, and whether they may enter it late."""

    actor_id: str
    now: datetime
    may_enter_late: bool = False
    late_reason: str = ""


@dataclass(frozen=True)
class Stay:
    bed_id: str
    start: datetime
    end: datetime | None  # None: still in this bed
    move_id: str


@dataclass(frozen=True)
class AdmissionState:
    admission: Admission
    stays: list[Stay]
    discharge: Discharge | None

    @property
    def current_bed_id(self) -> str | None:
        return None if self.discharge or not self.stays else self.stays[-1].bed_id

    @property
    def ends_at(self) -> datetime | None:
        return utc(self.discharge.discharged_at) if self.discharge else None


def utc(moment: datetime) -> datetime:
    """The same moment in UTC. Every IPD time is stored in UTC because SQLite drops the time zone
    without converting (21:00 in India would come back as 21:00 UTC). A time read back from
    SQLite has no zone and is UTC already."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


# ---- reading ----------------------------------------------------------------------------------


def _voided(session: Session) -> set[str]:
    return set(session.scalars(select(IpdVoid.target_id)))


def voided_ids(session: Session) -> set[str]:
    """Ids of every cancelled IPD record (admissions, moves, discharges, bills)."""
    return _voided(session)


def final_bill(session: Session, admission_id: str) -> IpdBill | None:
    """The admission's final bill, if one stands (not cancelled)."""
    voided = _voided(session)
    rows = session.scalars(
        select(IpdBill).where(IpdBill.admission_id == admission_id, IpdBill.kind == "final")
    )
    return next((b for b in rows if b.id not in voided), None)


def check_not_billed(session: Session, admission_id: str) -> None:
    if final_bill(session, admission_id) is not None:
        raise AdmissionError("This stay has a final bill: cancel the bill first to change it")


def state(session: Session, admission: Admission, voided: set[str] | None = None) -> AdmissionState:
    voided = _voided(session) if voided is None else voided
    moves = [
        m
        for m in session.scalars(
            select(BedMove).where(BedMove.admission_id == admission.id).order_by(BedMove.moved_at)
        )
        if m.id not in voided
    ]
    discharge = next(
        (
            d
            for d in session.scalars(
                select(Discharge).where(Discharge.admission_id == admission.id)
            )
            if d.id not in voided
        ),
        None,
    )
    end = utc(discharge.discharged_at) if discharge else None
    stays = [
        Stay(m.bed_id, utc(m.moved_at),
             utc(moves[i + 1].moved_at) if i + 1 < len(moves) else end, m.id)
        for i, m in enumerate(moves)
    ]  # fmt: skip
    return AdmissionState(admission, stays, discharge)


def _live(session: Session) -> list[AdmissionState]:
    """Every admission that has not been cancelled, discharged or not."""
    voided = _voided(session)
    return [
        state(session, a, voided)
        for a in session.scalars(select(Admission).order_by(Admission.admitted_at))
        if a.id not in voided
    ]


def current(session: Session) -> list[AdmissionState]:
    """Patients in a bed now (admitted and not discharged)."""
    return [s for s in _live(session) if s.discharge is None]


def occupied_beds(session: Session) -> dict[str, AdmissionState]:
    """Bed id -> the admission in it now. If two computers gave out the same bed while
    offline, the later admission wins here and ``bed_conflicts`` lists the bed."""
    taken: dict[str, AdmissionState] = {}
    for s in current(session):
        if s.current_bed_id:
            taken[s.current_bed_id] = s
    return taken


def bed_conflicts(session: Session) -> dict[str, list[AdmissionState]]:
    """Beds that more than one current admission is in (possible only after an offline sync)."""
    by_bed: dict[str, list[AdmissionState]] = {}
    for s in current(session):
        if s.current_bed_id:
            by_bed.setdefault(s.current_bed_id, []).append(s)
    return {bed: rows for bed, rows in by_bed.items() if len(rows) > 1}


def get(session: Session, admission_id: str) -> AdmissionState:
    admission = session.get(Admission, admission_id)
    if admission is None or admission.id in _voided(session):
        raise AdmissionError("No such admission")
    return state(session, admission)


# ---- checks -----------------------------------------------------------------------------------


def _check_time(when: datetime, entry: Entry, what: str) -> str:
    """Refuse a future time; allow a late one only with permission and a reason. Returns the
    late reason to store ('' when entered as it happened)."""
    moment, now = utc(when), utc(entry.now)
    if moment > now + CLOCK_SKEW:
        raise AdmissionError(f"The {what} time cannot be in the future")
    if moment >= now - LATE_AFTER:
        return ""
    if not entry.may_enter_late:
        raise AdmissionError(
            f"The {what} time is more than {int(LATE_AFTER.total_seconds() // 60)} minutes ago. "
            "Only someone allowed to enter stays late (an administrator or manager) can do this"
        )
    reason = " ".join(entry.late_reason.split())
    if not reason:
        raise AdmissionError(f"Say why the {what} is being entered late")
    return reason


def _bed(session: Session, bed_id: str) -> BedRow:
    bed = session.get(BedRow, bed_id)
    if bed is None or bed.deleted:
        raise AdmissionError("No such bed")
    if not bed.active:
        raise AdmissionError(f"Bed {bed.label} is out of service")
    return bed


def _any_bed(session: Session, bed_id: str) -> BedRow:
    """A bed a past move names, even if it has since gone out of service."""
    bed = session.get(BedRow, bed_id)
    if bed is None:
        raise AdmissionError("No such bed")
    return bed


def _check_bed_free(
    session: Session, bed: BedRow, start: datetime, *, ignore_admission: str = ""
) -> None:
    """The bed must hold nobody else at any moment from ``start`` on."""
    for s in _live(session):
        if s.admission.id == ignore_admission:
            continue
        for stay in s.stays:
            if stay.bed_id == bed.id and (stay.end is None or stay.end > start):
                raise AdmissionError(
                    f"Bed {bed.label} is taken from that time (admission {s.admission.number})"
                )


def _check_patient_free(session: Session, patient_id: str, start: datetime) -> None:
    for s in _live(session):
        if s.admission.patient_id != patient_id:
            continue
        end = s.ends_at
        if end is None:
            raise AdmissionError(
                f"This patient is already admitted (admission {s.admission.number})"
            )
        if end > start:
            raise AdmissionError(
                f"This patient was in hospital at that time (admission {s.admission.number})"
            )


def _stamp(entry: Entry, late: str) -> dict[str, Any]:
    """When and by whom a step was typed in, and why late (if it was)."""
    return {"entered_at": utc(entry.now), "entered_by_id": entry.actor_id, "late_reason": late}


def _record(session: Session, action: str, admission: Admission, entry: Entry, late: str) -> None:
    detail: dict[str, str | int] = {"number": admission.number, "late": int(bool(late))}
    audit.record(session, action=action, now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission.id, detail=detail)  # fmt: skip


# ---- steps ------------------------------------------------------------------------------------


def admit(
    session: Session, *, patient_id: str, bed_id: str, admitted_at: datetime,
    billing_mode: BillingMode, entry: Entry, device_code: str, today: date,
    doctor_id: str | None = None,
) -> Admission:  # fmt: skip
    """Admit a patient to a bed. ``admitted_at`` may be earlier than now (late entry)."""
    patient = session.get(Patient, patient_id)
    if patient is None or patient.deleted:
        raise AdmissionError("No such patient")
    if doctor_id is not None:
        doctor = session.get(Practitioner, doctor_id)
        if doctor is None or doctor.deleted:
            raise AdmissionError("No such doctor")
    late = _check_time(admitted_at, entry, "admission")
    start = utc(admitted_at)
    bed = _bed(session, bed_id)
    _check_patient_free(session, patient.id, start)
    _check_bed_free(session, bed, start)
    try:
        number = document_number(session, Admission.number, "A", device_code, today)
    except ValueError as error:
        raise AdmissionError(str(error)) from error
    admission = Admission(
        number=number, patient_id=patient.id, doctor_id=doctor_id, admitted_at=start,
        billing_mode=BillingMode(billing_mode).value, **_stamp(entry, late),
    )  # fmt: skip
    session.add(admission)
    session.flush()
    session.add(
        BedMove(admission_id=admission.id, bed_id=bed.id, moved_at=start, **_stamp(entry, late))
    )
    session.flush()
    _record(session, "ipd.admitted", admission, entry, late)
    return admission


def _open(session: Session, admission_id: str) -> AdmissionState:
    current_state = get(session, admission_id)
    if current_state.discharge is not None:
        raise AdmissionError("This patient has been discharged")
    return current_state


def transfer(
    session: Session, *, admission_id: str, bed_id: str, moved_at: datetime, entry: Entry
) -> BedMove:
    """Move an admitted patient to another bed."""
    now_state = _open(session, admission_id)
    late = _check_time(moved_at, entry, "transfer")
    start = utc(moved_at)
    if now_state.stays and start <= now_state.stays[-1].start:
        raise AdmissionError("A transfer must be later than the patient's last bed move")
    bed = _bed(session, bed_id)
    if bed.id == now_state.current_bed_id:
        raise AdmissionError(f"The patient is already in bed {bed.label}")
    _check_bed_free(session, bed, start, ignore_admission=admission_id)
    move = BedMove(admission_id=admission_id, bed_id=bed.id, moved_at=start, **_stamp(entry, late))
    session.add(move)
    session.flush()
    _record(session, "ipd.transferred", now_state.admission, entry, late)
    return move


def discharge(
    session: Session, *, admission_id: str, discharged_at: datetime, kind: DischargeKind,
    entry: Entry,
) -> Discharge:  # fmt: skip
    """Discharge a patient. The bed is free from ``discharged_at``."""
    now_state = _open(session, admission_id)
    late = _check_time(discharged_at, entry, "discharge")
    end = utc(discharged_at)
    if now_state.stays and end <= now_state.stays[-1].start:
        raise AdmissionError("The discharge must be later than the patient's last bed move")
    try:
        kind_value = DischargeKind(kind).value
    except ValueError as error:
        raise AdmissionError("Choose how the patient left") from error
    row = Discharge(
        admission_id=admission_id, discharged_at=end, kind=kind_value, **_stamp(entry, late)
    )
    session.add(row)
    session.flush()
    _record(session, "ipd.discharged", now_state.admission, entry, late)
    return row


# ---- a whole stay entered afterwards ----------------------------------------------------------


@dataclass(frozen=True)
class Move:
    """One bed of a stay entered afterwards, from ``at`` until the next move or the discharge."""

    bed_id: str
    at: datetime


def _check_overlap(session: Session, *, patient_id: str, bed: BedRow, start: datetime,
                   end: datetime) -> None:  # fmt: skip
    """Nobody else in ``bed`` between ``start`` and ``end``, and the patient in no other stay."""
    for s in _live(session):
        ends = s.ends_at
        overlaps = utc(s.admission.admitted_at) < end and (ends is None or ends > start)
        if s.admission.patient_id == patient_id and overlaps:
            raise AdmissionError(
                f"This patient was in hospital at that time (admission {s.admission.number})"
            )
        for stay in s.stays:
            if (
                stay.bed_id == bed.id
                and stay.start < end
                and (stay.end is None or stay.end > start)
            ):
                raise AdmissionError(
                    f"Bed {bed.label} was taken at that time (admission {s.admission.number})"
                )


def enter_stay(
    session: Session, *, patient_id: str, moves: list[Move], discharged_at: datetime,
    kind: DischargeKind, entry: Entry, device_code: str, today: date,
    doctor_id: str | None = None, billing_mode: BillingMode = BillingMode.AT_DISCHARGE,
) -> Admission:  # fmt: skip
    """Enter a stay that has already ended, all at once (the discharge-day screen, part 6d).

    Unlike ``admit``, a bed only has to be free while this patient was in it, so a stay can be
    entered after someone else has taken the bed. Every time is checked as late entry."""
    patient = session.get(Patient, patient_id)
    if patient is None or patient.deleted:
        raise AdmissionError("No such patient")
    if doctor_id is not None:
        doctor = session.get(Practitioner, doctor_id)
        if doctor is None or doctor.deleted:
            raise AdmissionError("No such doctor")
    if not moves:
        raise AdmissionError("Choose the bed the patient was admitted to")
    try:
        kind_value = DischargeKind(kind).value
    except ValueError as error:
        raise AdmissionError("Choose how the patient left") from error
    times = [utc(m.at) for m in moves] + [utc(discharged_at)]
    if any(later <= earlier for earlier, later in pairwise(times)):
        raise AdmissionError("Each bed move must be after the one before, and the discharge last")
    lates = [_check_time(m.at, entry, "admission" if i == 0 else "transfer")
             for i, m in enumerate(moves)]  # fmt: skip
    lates.append(_check_time(discharged_at, entry, "discharge"))
    beds_used = [_any_bed(session, m.bed_id) for m in moves]
    for i, bed in enumerate(beds_used):
        if bed.deleted:
            raise AdmissionError("No such bed")
        if i and bed.id == beds_used[i - 1].id:
            raise AdmissionError(f"The patient is already in bed {bed.label}")
        _check_overlap(session, patient_id=patient.id, bed=bed, start=times[i], end=times[i + 1])
    try:
        number = document_number(session, Admission.number, "A", device_code, today)
    except ValueError as error:
        raise AdmissionError(str(error)) from error
    admission = Admission(
        number=number, patient_id=patient.id, doctor_id=doctor_id, admitted_at=times[0],
        billing_mode=BillingMode(billing_mode).value, **_stamp(entry, lates[0]),
    )  # fmt: skip
    session.add(admission)
    session.flush()
    for i, bed in enumerate(beds_used):
        session.add(BedMove(admission_id=admission.id, bed_id=bed.id, moved_at=times[i],
                            **_stamp(entry, lates[i])))  # fmt: skip
    session.add(Discharge(admission_id=admission.id, discharged_at=times[-1], kind=kind_value,
                          **_stamp(entry, lates[-1])))  # fmt: skip
    session.flush()
    _record(session, "ipd.admitted", admission, entry, lates[0])
    for late in lates[1:-1]:
        _record(session, "ipd.transferred", admission, entry, late)
    _record(session, "ipd.discharged", admission, entry, lates[-1])
    return admission


# ---- corrections ------------------------------------------------------------------------------


def _void(
    session: Session, target_id: str, kind: str, reason: str, entry: Entry, admission: Admission
) -> IpdVoid:
    why = " ".join(reason.split())
    if not why:
        raise AdmissionError("Say why this is being cancelled")
    row = IpdVoid(target_id=target_id, target_kind=kind, reason=why, voided_at=utc(entry.now),
                  voided_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action=f"ipd.{kind}.voided", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission.id,
                 detail={"number": admission.number, "target": target_id})  # fmt: skip
    return row


def cancel_admission(session: Session, *, admission_id: str, reason: str, entry: Entry) -> IpdVoid:
    """The patient was admitted by mistake (wrong patient, or never stayed)."""
    now_state = get(session, admission_id)
    check_not_billed(session, admission_id)
    voided = _voided(session)
    held = sum(
        r.amount_paise if r.kind == "deposit" else -r.amount_paise
        for r in session.scalars(select(IpdReceipt).where(IpdReceipt.admission_id == admission_id))
        if r.id not in voided
    )
    if held > 0:
        raise AdmissionError(
            "Money was taken against this admission: cancel or refund the receipts first"
        )
    return _void(session, admission_id, "admission", reason, entry, now_state.admission)


def undo_last_transfer(
    session: Session, *, admission_id: str, reason: str, entry: Entry
) -> IpdVoid:
    """The last bed move was a mistake: the patient goes back to the bed before it."""
    now_state = _open(session, admission_id)
    if len(now_state.stays) < 2:
        raise AdmissionError("There is no transfer to undo")
    last, before = now_state.stays[-1], now_state.stays[-2]
    _check_bed_free(session, _any_bed(session, before.bed_id), last.start,
                    ignore_admission=admission_id)  # fmt: skip
    return _void(session, last.move_id, "bed_move", reason, entry, now_state.admission)


def undo_discharge(session: Session, *, admission_id: str, reason: str, entry: Entry) -> IpdVoid:
    """The discharge was a mistake: the patient is back in their last bed, if it is still free."""
    now_state = get(session, admission_id)
    if now_state.discharge is None:
        raise AdmissionError("This patient has not been discharged")
    check_not_billed(session, admission_id)
    bed = _any_bed(session, now_state.stays[-1].bed_id)
    _check_bed_free(session, bed, utc(now_state.discharge.discharged_at),
                    ignore_admission=admission_id)  # fmt: skip
    return _void(session, now_state.discharge.id, "discharge", reason, entry, now_state.admission)
