"""The drug chart and the medication administration record (docs/NURSING.md, part 5).

Until doctor's orders arrive (M10), a nurse transcribes the doctor's written order into the drug
chart: drug, dose, route, how often, start and an optional planned end, and who prescribed it.
Doses fall due at the hospital's standard dose times (Settings → Nursing) or every N hours from
the start. Each dose is charted given, held, refused or missed; one not charted within the
hospital's window shows as overdue, but nothing is charted on the nurse's behalf. Charting is a
record only: it moves no stock and adds no charge (medicines reach the bill through the pharmacy
issue against the admission).

Orders, stops and doses are append-only. A stopped order has no doses after its stop; an order or
dose charted by mistake is struck out with a reason. The caller commits.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.nursing.models import NURSING_POLICY_ID as POLICY_ID
from vshms.nursing.models import DoseRecord, DrugOrder, DrugOrderStop, NursingPolicy, NursingVoid
from vshms.nursing.vitals import DEFAULT_TEMP_UNIT, VitalsError, check_moment, live

DEFAULT_WINDOW = 60  # minutes; each hospital sets its own
MAX_AHEAD = timedelta(days=7)  # an order may start up to a week ahead (a typing guard)
MAX_DOSES_SHOWN = 48  # every-N-hours doses in one chart day, a guard for N = 1


class Frequency(StrEnum):
    OD = "OD"  # once a day
    BD = "BD"  # twice a day
    TDS = "TDS"  # three times a day
    QID = "QID"  # four times a day
    HS = "HS"  # at bedtime
    EVERY = "QH"  # every N hours from the start
    SOS = "SOS"  # when needed
    STAT = "STAT"  # once, at the start


# How many standard times each timed frequency has.
TIMED: dict[Frequency, int] = {
    Frequency.OD: 1, Frequency.BD: 2, Frequency.TDS: 3, Frequency.QID: 4, Frequency.HS: 1,
}  # fmt: skip


class Route(StrEnum):
    ORAL = "oral"
    IV = "iv"
    IM = "im"
    SC = "sc"
    SL = "sl"  # under the tongue
    PR = "pr"  # rectal
    INHALED = "inhaled"  # inhaler or nebuliser
    TOPICAL = "topical"
    EYE = "eye"
    EAR = "ear"
    NASAL = "nasal"
    OTHER = "other"  # the instructions say how


class Outcome(StrEnum):
    GIVEN = "given"
    HELD = "held"  # not given on purpose: nil by mouth, low BP, the doctor said so
    REFUSED = "refused"
    MISSED = "missed"


class State(StrEnum):
    """A scheduled dose not yet charted."""

    LATER = "later"
    DUE = "due"
    OVERDUE = "overdue"


@dataclass(frozen=True)
class Order:
    row: DrugOrder
    stop: DrugOrderStop | None
    struck: NursingVoid | None

    @property
    def ends(self) -> datetime | None:
        """When doses stop falling due: the stop, or the planned end, whichever is first."""
        ends = [adm.utc(m) for m in (self.row.end_at, self.stop and self.stop.stopped_at) if m]
        return min(ends) if ends else None

    def active(self, moment: datetime) -> bool:
        ends = self.ends
        return self.struck is None and (ends is None or adm.utc(moment) < ends)


@dataclass(frozen=True)
class Charted:
    row: DoseRecord
    struck: NursingVoid | None


@dataclass(frozen=True)
class Slot:
    """One scheduled dose in the chart day: charted, or its state now."""

    due: datetime  # UTC
    charted: Charted | None
    state: State | None  # None once charted


@dataclass(frozen=True)
class OrderDay:
    order: Order
    slots: list[Slot]
    other: list[Charted] = field(default_factory=list)  # SOS and STAT doses charted in the day


# ---- the hospital's dose times -------------------------------------------------------------------


def _policy(session: Session) -> NursingPolicy | None:
    return session.scalars(select(NursingPolicy).where(NursingPolicy.deleted.is_(False))).first()


def _encode(times: dict[Frequency, tuple[int, ...]]) -> str:
    return ";".join(f"{f.value}={','.join(str(m) for m in times[f])}" for f in TIMED if f in times)


def _decode(text: str) -> dict[Frequency, tuple[int, ...]]:
    found: dict[Frequency, tuple[int, ...]] = {}
    for part in filter(None, text.split(";")):
        code, _, minutes = part.partition("=")
        found[Frequency(code)] = tuple(int(m) for m in minutes.split(",") if m)
    return found


def dose_times(session: Session) -> dict[Frequency, tuple[int, ...]]:
    row = _policy(session)
    return _decode(row.dose_times) if row else {}


def window(session: Session) -> int:
    row = _policy(session)
    return row.dose_window_min if row else DEFAULT_WINDOW


def ready(session: Session) -> bool:
    """The drug chart is offered once every timed frequency has its times."""
    return set(TIMED) <= set(dose_times(session))


def set_dose_times(
    session: Session, *, times: dict[Frequency, list[int]], window_min: int, actor_id: str,
    now: datetime,
) -> None:  # fmt: skip
    """Save the standard times (minutes after midnight) for every timed frequency."""
    clean: dict[Frequency, tuple[int, ...]] = {}
    for frequency, count in TIMED.items():
        minutes = sorted(set(times.get(frequency, [])))
        if len(minutes) != count or any(not 0 <= m < 24 * 60 for m in minutes):
            word = "time" if count == 1 else "different times"
            raise VitalsError(f"{frequency.value} needs {count} {word}")
        clean[frequency] = tuple(minutes)
    if not 5 <= window_min <= 360:
        raise VitalsError("A dose shows as overdue 5 to 360 minutes after its time")
    row = _policy(session)
    if row is None:
        row = NursingPolicy(id=POLICY_ID, temp_unit=DEFAULT_TEMP_UNIT)
        session.add(row)
    row.dose_times = _encode(clean)
    row.dose_window_min = window_min
    session.flush()
    audit.record(session, action="nursing.settings.changed", now=now, actor_id=actor_id,
                 entity_type="nursing_policy", entity_id=row.id,
                 detail={"dose_times": row.dose_times, "dose_window_min": window_min})  # fmt: skip


# ---- orders --------------------------------------------------------------------------------------


def _struck(session: Session, kind: str) -> dict[str, NursingVoid]:
    rows = session.scalars(select(NursingVoid).where(NursingVoid.target_kind == kind))
    return {v.target_id: v for v in rows}


def _words(text: str) -> str:
    return " ".join(text.split())


def transcribe(
    session: Session, *, admission_id: str, drug: str, dose: str, route: str, frequency: str,
    every_hours: int | None, start_at: datetime, end_at: datetime | None, prescriber: str,
    instructions: str, entry: adm.Entry, item_id: str = "",
) -> DrugOrder:  # fmt: skip
    state = live(session, admission_id)
    if not ready(session):
        raise VitalsError("Set the dose times in Settings → Nursing first")
    name, amount, doctor = _words(drug), _words(dose), _words(prescriber)
    if not name:
        raise VitalsError("Enter the drug")
    if not amount:
        raise VitalsError("Enter the dose, like 500 mg or 1 tablet")
    if not doctor:
        raise VitalsError("Enter the doctor who wrote the order")
    try:
        how = Route(route)
        often = Frequency(frequency)
    except ValueError as error:
        raise VitalsError("Choose the route and how often") from error
    if often == Frequency.EVERY:
        if every_hours is None or not 1 <= every_hours <= 72:
            raise VitalsError("Every how many hours? 1 to 72")
    else:
        every_hours = None
    start = adm.utc(start_at)
    if start > adm.utc(entry.now) + MAX_AHEAD:
        raise VitalsError("The start is more than a week ahead")
    if start < adm.utc(state.admission.admitted_at):
        raise VitalsError("The start is before the admission")
    if state.ends_at is not None and start > state.ends_at:
        raise VitalsError("The start is after the discharge")
    end = adm.utc(end_at) if end_at else None
    if end is not None and end <= start:
        raise VitalsError("The planned end must be after the start")
    times = ",".join(str(m) for m in dose_times(session).get(often, ()))
    row = DrugOrder(
        admission_id=admission_id, item_id=item_id, drug=name[:160], dose=amount[:60],
        route=how.value, frequency=often.value, every_hours=every_hours, times=times,
        start_at=start, end_at=end, prescriber=doctor[:80], instructions=_words(instructions),
        entered_at=adm.utc(entry.now), entered_by_id=entry.actor_id,
    )  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.drug.transcribed", now=entry.now,
                 actor_id=entry.actor_id, entity_type="admission", entity_id=admission_id,
                 detail={"order": row.id, "frequency": row.frequency})  # fmt: skip
    return row


def orders(session: Session, admission_id: str) -> list[Order]:
    stops = {s.order_id: s for s in session.scalars(select(DrugOrderStop))}
    struck = _struck(session, "drug_order")
    rows = session.scalars(
        select(DrugOrder)
        .where(DrugOrder.admission_id == admission_id)
        .order_by(DrugOrder.start_at, DrugOrder.entered_at)
    )
    return [Order(r, stops.get(r.id), struck.get(r.id)) for r in rows]


def _order(session: Session, order_id: str) -> Order:
    row = session.get(DrugOrder, order_id)
    if row is None:
        raise VitalsError("No such order")
    found = next((o for o in orders(session, row.admission_id) if o.row.id == order_id), None)
    assert found is not None  # noqa: S101 - the row was just loaded
    if found.struck is not None:
        raise VitalsError("That order was struck out")
    return found


def stop(session: Session, *, order_id: str, reason: str, entry: adm.Entry) -> DrugOrderStop:
    """Stop an order from now on, on the doctor's word."""
    order = _order(session, order_id)
    if order.stop is not None:
        raise VitalsError("That order is already stopped")
    why = _words(reason)
    if not why:
        raise VitalsError("Say who stopped it and why")
    row = DrugOrderStop(order_id=order_id, stopped_at=adm.utc(entry.now), reason=why,
                        stopped_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.drug.stopped", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=order.row.admission_id,
                 detail={"order": order_id})  # fmt: skip
    return row


def _strike(session: Session, target_id: str, kind: str, reason: str,
            entry: adm.Entry) -> NursingVoid:  # fmt: skip
    why = _words(reason)
    if not why:
        raise VitalsError("Say why this is being struck out")
    void = NursingVoid(target_id=target_id, target_kind=kind, reason=why,
                       voided_at=adm.utc(entry.now), voided_by_id=entry.actor_id)  # fmt: skip
    session.add(void)
    session.flush()
    return void


def strike_order(session: Session, *, order_id: str, reason: str, entry: adm.Entry) -> NursingVoid:
    """Strike out an order transcribed by mistake: none of its doses fall due any more."""
    order = _order(session, order_id)
    void = _strike(session, order_id, "drug_order", reason, entry)
    audit.record(session, action="nursing.drug.struck", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=order.row.admission_id,
                 detail={"order": order_id})  # fmt: skip
    return void


# ---- when doses fall due -------------------------------------------------------------------------


def scheduled(order: Order, starts: datetime, ends: datetime) -> list[datetime]:
    """The order's scheduled doses (UTC) from ``starts`` up to ``ends``. SOS has none; STAT has
    one, at the start; a stopped or planned end cuts the rest."""
    row = order.row
    first, last = adm.utc(row.start_at), order.ends
    low = max(adm.utc(starts), first)
    high = min(adm.utc(ends), last) if last else adm.utc(ends)
    frequency = Frequency(row.frequency)
    if order.struck is not None or frequency == Frequency.SOS:
        return []
    if frequency == Frequency.STAT:
        return [first] if adm.utc(starts) <= first < adm.utc(ends) else []
    if low >= high:
        return []
    if frequency == Frequency.EVERY:
        step = timedelta(hours=row.every_hours or 24)
        skip = max(0, -(-(low - first) // step))  # doses before ``low`` are not in range
        moment, found = first + skip * step, list[datetime]()
        while moment < high and len(found) < MAX_DOSES_SHOWN:
            found.append(moment)
            moment += step
        return found
    minutes = [int(m) for m in row.times.split(",") if m]
    found = list[datetime]()
    day = low.astimezone(INDIA).date() - timedelta(days=1)
    while day <= high.astimezone(INDIA).date():
        for minute in minutes:
            moment = datetime.combine(day, time(minute // 60, minute % 60), tzinfo=INDIA)
            if low <= moment < high:
                found.append(adm.utc(moment))
        day += timedelta(days=1)
    return sorted(found)


# ---- charting doses ------------------------------------------------------------------------------


def chart_dose(
    session: Session, *, order_id: str, outcome: str, at: datetime, reason: str,
    entry: adm.Entry, due_at: datetime | None = None,
) -> DoseRecord:  # fmt: skip
    """Chart one dose. A scheduled dose names its ``due_at``; an SOS dose has none."""
    order = _order(session, order_id)
    state = live(session, order.row.admission_id)
    try:
        result = Outcome(outcome)
    except ValueError as error:
        raise VitalsError("Choose given, held, refused or missed") from error
    why = _words(reason)
    if result != Outcome.GIVEN and not why:
        raise VitalsError("Say why the dose was not given")
    moment = check_moment(state, at, entry.now)
    if due_at is None:
        if Frequency(order.row.frequency) != Frequency.SOS:
            raise VitalsError("Choose which dose this is")
        if moment < adm.utc(order.row.start_at) or not order.active(moment):
            raise VitalsError("The order was not running at that time")
    else:
        due = adm.utc(due_at)
        if due not in scheduled(order, due, due + timedelta(seconds=1)):
            raise VitalsError("No dose of this order falls due at that time")
        if any(c.struck is None for c in _charted(session, [order_id]).get(due, [])):
            raise VitalsError("That dose is already charted")
    row = DoseRecord(order_id=order_id, due_at=adm.utc(due_at) if due_at else None,
                     outcome=result.value, at=moment, reason=why, entered_at=adm.utc(entry.now),
                     entered_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.dose.charted", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=order.row.admission_id,
                 detail={"order": order_id, "dose": row.id, "outcome": result.value})  # fmt: skip
    return row


def strike_dose(session: Session, *, dose_id: str, reason: str, entry: adm.Entry) -> NursingVoid:
    row = session.get(DoseRecord, dose_id)
    if row is None or row.id in _struck(session, "dose"):
        raise VitalsError("No such dose")
    order = session.get(DrugOrder, row.order_id)
    void = _strike(session, dose_id, "dose", reason, entry)
    audit.record(session, action="nursing.dose.struck", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=order.admission_id if order else "",
                 detail={"dose": dose_id})  # fmt: skip
    return void


def _charted(session: Session, order_ids: list[str]) -> dict[datetime | None, list[Charted]]:
    """Doses charted for these orders, keyed by due time (None for SOS), in charting order."""
    struck = _struck(session, "dose")
    found: dict[datetime | None, list[Charted]] = {}
    rows = session.scalars(
        select(DoseRecord).where(DoseRecord.order_id.in_(order_ids)).order_by(DoseRecord.at)
    )
    for r in rows:
        key = adm.utc(r.due_at) if r.due_at else None
        found.setdefault(key, []).append(Charted(r, struck.get(r.id)))
    return found


def mar(
    session: Session, admission_id: str, *, day: date, start_hour: int, now: datetime,
) -> list[OrderDay]:  # fmt: skip
    """The chart day's doses for every order that ran in it, with each dose's state now."""
    starts = datetime.combine(day, time(start_hour), tzinfo=INDIA)
    ends = starts + timedelta(days=1)
    late = timedelta(minutes=window(session))
    moment = adm.utc(now)
    result = []
    for order in orders(session, admission_id):
        first = adm.utc(order.row.start_at)
        if first >= adm.utc(ends) or (order.ends is not None and order.ends < adm.utc(starts)):
            continue
        records = _charted(session, [order.row.id])
        slots = []
        for due in scheduled(order, starts, ends):
            shown = records.pop(due, [])
            live_one = next((c for c in reversed(shown) if c.struck is None), None)
            state = None if live_one else (
                State.OVERDUE if moment > due + late else State.DUE if moment >= due
                else State.LATER)  # fmt: skip
            slots.append(Slot(due, live_one, state))
        other = [c for c in records.get(None, [])
                 if adm.utc(starts) <= adm.utc(c.row.at) < adm.utc(ends)]  # fmt: skip
        result.append(OrderDay(order, slots, other))
    return result


def struck_doses(session: Session, admission_id: str) -> list[Charted]:
    """Doses struck out, for the record shown under the chart."""
    ids = [o.row.id for o in orders(session, admission_id)]
    return [c for rows in _charted(session, ids).values() for c in rows if c.struck is not None]
