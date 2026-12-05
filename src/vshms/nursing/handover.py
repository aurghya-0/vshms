"""Shifts, nursing notes and shift handover (docs/NURSING.md, part 4).

Shifts are the hospital's own (Settings -> Nursing): no pattern is assumed, and handover is not
possible until at least one shift is set. Shifts may not overlap, so every moment belongs to at
most one shift; gaps are allowed. A shift may run past midnight.

Notes and handovers are append-only: a mistake is struck out with a reason. A patient has at most
one live handover for each shift on each day; to change it, strike it out and give it again.

The caller commits.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import board
from vshms.nursing import fluids, vitals
from vshms.nursing.models import Handover, NursingNote, NursingShift, NursingVoid
from vshms.nursing.vitals import VitalsError

DAY_MINUTES = 24 * 60
SBAR = ("situation", "background", "assessment", "recommendation")


# ---- shifts --------------------------------------------------------------------------------------


def shifts(session: Session) -> list[NursingShift]:
    rows = session.scalars(select(NursingShift).where(NursingShift.deleted.is_(False)))
    return sorted(rows, key=lambda s: s.start_minute)


def _minutes(shift: NursingShift | tuple[int, int]) -> set[int]:
    start, end = (shift.start_minute, shift.end_minute) if isinstance(shift, NursingShift) \
        else shift  # fmt: skip
    length = (end - start) % DAY_MINUTES
    return {(start + m) % DAY_MINUTES for m in range(length)}


def _check_shift(session: Session, name: str, start: int, end: int, keep_id: str = "") -> str:
    name = " ".join(name.split())
    if not name:
        raise VitalsError("Give the shift a name")
    if not (0 <= start < DAY_MINUTES and 0 <= end < DAY_MINUTES):
        raise VitalsError("Enter the start and end times")
    if start == end:
        raise VitalsError("A shift must end at a different time from its start")
    mine = _minutes((start, end))
    for other in shifts(session):
        if other.id == keep_id:
            continue
        if other.name.casefold() == name.casefold():
            raise VitalsError(f"There is already a shift called {other.name}")
        if mine & _minutes(other):
            raise VitalsError(f"This overlaps the {other.name} shift")
    return name


def add_shift(session: Session, *, name: str, start: int, end: int, actor_id: str,
              now: datetime) -> NursingShift:  # fmt: skip
    row = NursingShift(name=_check_shift(session, name, start, end), start_minute=start,
                       end_minute=end)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.shift.added", now=now, actor_id=actor_id,
                 entity_type="nursing_shift", entity_id=row.id,
                 detail={"start": start, "end": end})  # fmt: skip
    return row


def change_shift(session: Session, *, shift_id: str, name: str, start: int, end: int,
                 actor_id: str, now: datetime) -> NursingShift:  # fmt: skip
    row = session.get(NursingShift, shift_id)
    if row is None or row.deleted:
        raise VitalsError("No such shift")
    row.name = _check_shift(session, name, start, end, keep_id=row.id)
    row.start_minute, row.end_minute = start, end
    session.flush()
    audit.record(session, action="nursing.shift.changed", now=now, actor_id=actor_id,
                 entity_type="nursing_shift", entity_id=row.id,
                 detail={"start": start, "end": end})  # fmt: skip
    return row


def remove_shift(session: Session, *, shift_id: str, actor_id: str, now: datetime) -> None:
    row = session.get(NursingShift, shift_id)
    if row is None or row.deleted:
        raise VitalsError("No such shift")
    row.deleted = True  # a tombstone: handovers given in it keep their shift
    session.flush()
    audit.record(session, action="nursing.shift.removed", now=now, actor_id=actor_id,
                 entity_type="nursing_shift", entity_id=row.id, detail={})  # fmt: skip


def shift_at(all_shifts: list[NursingShift], moment: datetime) -> tuple[NursingShift, date] | None:
    """The shift working at ``moment`` and the date it started, or None in a gap."""
    local = adm.utc(moment).astimezone(INDIA)
    minute = local.hour * 60 + local.minute
    for shift in all_shifts:
        if minute in _minutes(shift):
            started_yesterday = shift.end_minute < shift.start_minute and minute < shift.end_minute
            return shift, local.date() - timedelta(days=1) if started_yesterday else local.date()
    return None


def previous_shift(all_shifts: list[NursingShift], shift: NursingShift,
                   day: date) -> tuple[NursingShift, date]:  # fmt: skip
    """The shift before this one (the last shift of the day before, for the first one)."""
    index = all_shifts.index(shift)
    if index > 0:
        return all_shifts[index - 1], day
    return all_shifts[-1], day - timedelta(days=1)


# ---- notes ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Written:
    """A note or handover with its strike-out, if any."""

    row: NursingNote | Handover
    struck: NursingVoid | None


def _struck(session: Session, kind: str) -> dict[str, NursingVoid]:
    rows = session.scalars(select(NursingVoid).where(NursingVoid.target_kind == kind))
    return {v.target_id: v for v in rows}


def _strike(session: Session, row: NursingNote | Handover | None, kind: str, reason: str,
            entry: adm.Entry) -> NursingVoid:  # fmt: skip
    if row is None or row.id in _struck(session, kind):
        raise VitalsError(f"No such {kind}")
    why = " ".join(reason.split())
    if not why:
        raise VitalsError("Say why this is being struck out")
    void = NursingVoid(target_id=row.id, target_kind=kind, reason=why,
                       voided_at=adm.utc(entry.now), voided_by_id=entry.actor_id)  # fmt: skip
    session.add(void)
    session.flush()
    audit.record(session, action=f"nursing.{kind}.struck", now=entry.now,
                 actor_id=entry.actor_id, entity_type="admission", entity_id=row.admission_id,
                 detail={kind: row.id})  # fmt: skip
    return void


def write_note(session: Session, *, admission_id: str, text: str, noted_at: datetime,
               entry: adm.Entry) -> NursingNote:  # fmt: skip
    state = vitals.live(session, admission_id)
    text = text.strip()
    if not text:
        raise VitalsError("Write the note")
    row = NursingNote(admission_id=admission_id, text=text,
                      noted_at=vitals.check_moment(state, noted_at, entry.now),
                      entered_at=adm.utc(entry.now), entered_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.note.written", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission_id,
                 detail={"note": row.id})  # fmt: skip
    return row


def strike_note(session: Session, *, note_id: str, reason: str, entry: adm.Entry) -> NursingVoid:
    return _strike(session, session.get(NursingNote, note_id), "note", reason, entry)


def notes(session: Session, admission_id: str) -> list[Written]:
    """Newest first, struck ones included."""
    struck = _struck(session, "note")
    rows = session.scalars(
        select(NursingNote)
        .where(NursingNote.admission_id == admission_id)
        .order_by(NursingNote.noted_at.desc(), NursingNote.entered_at.desc(), NursingNote.id.desc())
    )
    return [Written(r, struck.get(r.id)) for r in rows]


# ---- handover ------------------------------------------------------------------------------------


def give(session: Session, *, admission_id: str, shift_id: str, shift_day: date,
         sbar: dict[str, str], entry: adm.Entry) -> Handover:  # fmt: skip
    state = vitals.live(session, admission_id)
    shift = session.get(NursingShift, shift_id)
    if shift is None or shift.deleted:
        raise VitalsError("Choose a shift")
    today = adm.utc(entry.now).astimezone(INDIA).date()
    admitted = adm.utc(state.admission.admitted_at).astimezone(INDIA).date()
    if not admitted - timedelta(days=1) <= shift_day <= today:
        raise VitalsError("The shift must be during the stay")
    text = {part: sbar.get(part, "").strip() for part in SBAR}
    if not any(text.values()):
        raise VitalsError("Write at least one part of the handover")
    if handover_for(session, admission_id, shift_id, shift_day) is not None:
        raise VitalsError("This shift's handover is already given. Strike it out to give it again")
    row = Handover(admission_id=admission_id, shift_id=shift_id, shift_day=shift_day,
                   given_at=adm.utc(entry.now), given_by_id=entry.actor_id, **text)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.handover.given", now=entry.now,
                 actor_id=entry.actor_id, entity_type="admission", entity_id=admission_id,
                 detail={"handover": row.id})  # fmt: skip
    return row


def strike_handover(session: Session, *, handover_id: str, reason: str,
                    entry: adm.Entry) -> NursingVoid:  # fmt: skip
    return _strike(session, session.get(Handover, handover_id), "handover", reason, entry)


def handovers(session: Session, admission_id: str) -> list[Written]:
    """Newest first, struck ones included."""
    struck = _struck(session, "handover")
    rows = session.scalars(
        select(Handover)
        .where(Handover.admission_id == admission_id)
        .order_by(Handover.shift_day.desc(), Handover.given_at.desc(), Handover.id.desc())
    )
    return [Written(r, struck.get(r.id)) for r in rows]


def handover_for(session: Session, admission_id: str, shift_id: str, day: date) -> Handover | None:
    struck = _struck(session, "handover")
    rows = session.scalars(
        select(Handover).where(
            Handover.admission_id == admission_id, Handover.shift_id == shift_id,
            Handover.shift_day == day,
        )
    )  # fmt: skip
    return next((r for r in rows if r.id not in struck), None)


# ---- the ward handover sheet ---------------------------------------------------------------------


@dataclass(frozen=True)
class SheetRow:
    bed: str
    occupant: board.Occupant
    latest: vitals.Charted | None
    balance: fluids.Balance
    handover: Handover | None


def ward_sheet(session: Session, *, ward_id: str, shift: NursingShift, day: date,
               now: datetime) -> list[SheetRow]:  # fmt: skip
    """Every patient in a bed on the ward: their latest vitals, the chart day's balance and this
    shift's handover."""
    start = fluids.day_start(session)
    chart_day = fluids.chart_day(now, start)
    rows = []
    for ward in board.board(session, as_of=now):
        if ward.ward.id != ward_id:
            continue
        for tile in ward.tiles:
            for o in tile.occupants:
                charted = vitals.chart(session, o.admission_id)
                latest = next((c for c in reversed(charted) if c.struck is None), None)
                rows.append(SheetRow(
                    tile.bed.label, o, latest,
                    fluids.balance(session, o.admission_id, chart_day, start),
                    handover_for(session, o.admission_id, shift.id, day),
                ))  # fmt: skip
    return rows
