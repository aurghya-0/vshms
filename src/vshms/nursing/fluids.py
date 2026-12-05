"""Intake and output charting, and the balance for each chart day (docs/NURSING.md, part 3).

A chart day runs from the hospital's start hour (Indian time, a setting; 8 AM unless changed) to
the same hour the next day, so a night's intake and output fall in one day. Entries are
append-only: a mistake is struck out with a reason and drops out of the totals.

The caller commits.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.nursing.models import NURSING_POLICY_ID as POLICY_ID
from vshms.nursing.models import FluidEntry, NursingPolicy, NursingVoid
from vshms.nursing.vitals import DEFAULT_TEMP_UNIT, VitalsError, check_moment, live

DEFAULT_DAY_START = 8  # a common ward convention (8 AM to 8 AM); each hospital can change it
MAX_ML = 5000  # a typing guard for one entry, not a clinical limit


class Kind(StrEnum):
    ORAL = "oral"
    IV = "iv"
    TUBE = "tube"  # feeds and flushes by nasogastric or other tube
    BLOOD = "blood"  # blood and blood products
    URINE = "urine"
    DRAIN = "drain"
    VOMIT = "vomit"
    STOOL = "stool"
    OTHER_OUT = "other_out"  # aspirate, blood loss and the like; the note says what


INTAKE = (Kind.ORAL, Kind.IV, Kind.TUBE, Kind.BLOOD)
OUTPUT = (Kind.URINE, Kind.DRAIN, Kind.VOMIT, Kind.STOOL, Kind.OTHER_OUT)
MAY_BE_UNMEASURED = (Kind.VOMIT, Kind.STOOL)


@dataclass(frozen=True)
class Entry:
    row: FluidEntry
    struck: NursingVoid | None

    @property
    def intake(self) -> bool:
        return Kind(self.row.kind) in INTAKE


@dataclass(frozen=True)
class Balance:
    day: date
    starts: datetime  # Indian time
    ends: datetime
    entries: list[Entry]  # in the order charted, struck ones included
    by_kind: dict[Kind, int] = field(default_factory=dict)  # ml, live entries only
    unmeasured: Counter[Kind] = field(default_factory=Counter)

    @property
    def intake_ml(self) -> int:
        return sum(ml for kind, ml in self.by_kind.items() if kind in INTAKE)

    @property
    def output_ml(self) -> int:
        return sum(ml for kind, ml in self.by_kind.items() if kind in OUTPUT)

    @property
    def net_ml(self) -> int:
        return self.intake_ml - self.output_ml


# ---- the chart day -------------------------------------------------------------------------------


def _policy(session: Session) -> NursingPolicy | None:
    return session.scalars(select(NursingPolicy).where(NursingPolicy.deleted.is_(False))).first()


def day_start(session: Session) -> int:
    row = _policy(session)
    return row.day_start_hour if row else DEFAULT_DAY_START


def change_day_start(session: Session, *, hour: int, actor_id: str, now: datetime) -> int:
    if not 0 <= hour <= 23:
        raise VitalsError("The chart day starts at an hour from 0 to 23")
    row = _policy(session)
    if row is None:
        row = NursingPolicy(id=POLICY_ID, temp_unit=DEFAULT_TEMP_UNIT)
        session.add(row)
    row.day_start_hour = hour
    session.flush()
    audit.record(session, action="nursing.settings.changed", now=now, actor_id=actor_id,
                 entity_type="nursing_policy", entity_id=row.id,
                 detail={"day_start_hour": hour})  # fmt: skip
    return hour


def chart_day(moment: datetime, start_hour: int) -> date:
    """The chart day a moment belongs to: before the start hour it is still the day before."""
    local = adm.utc(moment).astimezone(INDIA)
    return local.date() - timedelta(days=1) if local.hour < start_hour else local.date()


def day_bounds(day: date, start_hour: int) -> tuple[datetime, datetime]:
    starts = datetime.combine(day, time(start_hour), tzinfo=INDIA)
    return starts, starts + timedelta(days=1)


# ---- entries -------------------------------------------------------------------------------------


def record(
    session: Session, *, admission_id: str, kind: Kind, volume_ml: int | None, at: datetime,
    note: str, entry: adm.Entry,
) -> FluidEntry:  # fmt: skip
    state = live(session, admission_id)
    kind = Kind(kind)
    if volume_ml is None and kind not in MAY_BE_UNMEASURED:
        raise VitalsError("Enter the amount in ml")
    if volume_ml is not None and not 1 <= volume_ml <= MAX_ML:
        raise VitalsError(f"Check the amount: one entry is 1 to {MAX_ML} ml")
    moment = check_moment(state, at, entry.now)
    row = FluidEntry(admission_id=admission_id, at=moment, kind=kind.value, volume_ml=volume_ml,
                     note=" ".join(note.split()), entered_at=adm.utc(entry.now),
                     entered_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.fluid.charted", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission_id,
                 detail={"fluid": row.id})  # fmt: skip
    return row


def _struck(session: Session) -> dict[str, NursingVoid]:
    rows = session.scalars(select(NursingVoid).where(NursingVoid.target_kind == "fluid"))
    return {v.target_id: v for v in rows}


def strike(session: Session, *, fluid_id: str, reason: str, entry: adm.Entry) -> NursingVoid:
    row = session.get(FluidEntry, fluid_id)
    if row is None or row.id in _struck(session):
        raise VitalsError("No such entry")
    why = " ".join(reason.split())
    if not why:
        raise VitalsError("Say why this is being struck out")
    void = NursingVoid(target_id=row.id, target_kind="fluid", reason=why,
                       voided_at=adm.utc(entry.now), voided_by_id=entry.actor_id)  # fmt: skip
    session.add(void)
    session.flush()
    audit.record(session, action="nursing.fluid.struck", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=row.admission_id,
                 detail={"fluid": row.id})  # fmt: skip
    return void


def balance(session: Session, admission_id: str, day: date, start_hour: int) -> Balance:
    starts, ends = day_bounds(day, start_hour)
    struck = _struck(session)
    rows = session.scalars(
        select(FluidEntry)
        .where(FluidEntry.admission_id == admission_id)
        .where(FluidEntry.at >= adm.utc(starts), FluidEntry.at < adm.utc(ends))
        .order_by(FluidEntry.at, FluidEntry.entered_at)
    )
    entries = [Entry(r, struck.get(r.id)) for r in rows]
    by_kind: dict[Kind, int] = {}
    unmeasured: Counter[Kind] = Counter()
    for e in entries:
        if e.struck is not None:
            continue
        kind = Kind(e.row.kind)
        if e.row.volume_ml is None:
            unmeasured[kind] += 1
        else:
            by_kind[kind] = by_kind.get(kind, 0) + e.row.volume_ml
    return Balance(day, starts, ends, entries, by_kind, unmeasured)
