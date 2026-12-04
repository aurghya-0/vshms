"""Charges on an inpatient's account (docs/IPD.md, part 3).

Two kinds of line:

* **Daily lines** (bed, nursing, doctor's visit) are worked out from the stay by
  ``sync_daily_charges``, using the hospital's way of counting bed days. The same call serves both
  billing modes: a running bill calls it every day (and whenever the stay changes); a bill made at
  discharge calls it once, on the discharge day. It only adds what is missing and reverses what
  no longer applies, so calling it again changes nothing. A day already charged keeps the rate it
  was charged at.
* **Other lines** (services from the rate list, consumables, anything else) are added by a person.
  A mistake is cancelled with a reversing line and a reason; nothing is edited or deleted.
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.billing.models import ServiceRate
from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd.beddays import BedDay, CountRule, Policy, Span, bed_days
from vshms.ipd.models import (
    DAILY_KINDS,
    Bed,
    BedCategory,
    BillingMode,
    ChargeKind,
    IpdCharge,
    IpdPolicy,
)

MAX_QTY = 999
MAX_RATE_PAISE = 10_000_000 * 100  # one crore: anything above is a typing mistake
DAILY_NAMES = {
    ChargeKind.BED: "Bed charges",
    ChargeKind.NURSING: "Nursing charges",
    ChargeKind.VISIT: "Doctor's visit",
}


class ChargeError(Exception):
    """A charge was refused; the message says why in plain words."""


# ---- the hospital's policy --------------------------------------------------------------------


@dataclass(frozen=True)
class IpdSettings:
    policy: Policy
    billing_mode: BillingMode


def settings(session: Session) -> IpdSettings:
    row = session.scalars(select(IpdPolicy).where(IpdPolicy.deleted.is_(False))).first()
    if row is None:
        return IpdSettings(Policy(), BillingMode.AT_DISCHARGE)
    policy = Policy(CountRule(row.count_rule), row.cutoff_hour, row.grace_hours)
    return IpdSettings(policy, BillingMode(row.billing_mode))


def change_settings(
    session: Session, *, policy: Policy, billing_mode: BillingMode, actor_id: str, now: datetime
) -> IpdSettings:
    """Change how bed days are counted and the usual billing mode. Days already charged are not
    recounted; open running bills follow the new rule from their next update."""
    if not 0 <= policy.cutoff_hour <= 23:
        raise ChargeError("The cut-off hour is between 0 and 23")
    if not 0 <= policy.grace_hours <= 23:
        raise ChargeError("The grace period is between 0 and 23 hours")
    row = session.scalars(select(IpdPolicy).where(IpdPolicy.deleted.is_(False))).first()
    if row is None:
        row = IpdPolicy()
        session.add(row)
    row.count_rule = CountRule(policy.rule).value
    row.cutoff_hour = policy.cutoff_hour
    row.grace_hours = policy.grace_hours
    row.billing_mode = BillingMode(billing_mode).value
    session.flush()
    audit.record(session, action="ipd.settings.changed", now=now, actor_id=actor_id,
                 entity_type="ipd_policy", entity_id=row.id,
                 detail={"rule": row.count_rule, "cutoff": row.cutoff_hour,
                         "grace": row.grace_hours, "mode": row.billing_mode})  # fmt: skip
    return settings(session)


# ---- reading ----------------------------------------------------------------------------------


def lines(session: Session, admission_id: str) -> list[IpdCharge]:
    return list(
        session.scalars(
            select(IpdCharge)
            .where(IpdCharge.admission_id == admission_id)
            .order_by(IpdCharge.charge_date, IpdCharge.kind, IpdCharge.entered_at)
        )
    )


def total_paise(session: Session, admission_id: str) -> int:
    return session.scalar(
        select(func.coalesce(func.sum(IpdCharge.amount_paise), 0)).where(
            IpdCharge.admission_id == admission_id
        )
    ) or 0  # fmt: skip


def _standing(session: Session, admission_id: str) -> list[IpdCharge]:
    """Lines that are not reversals and have not been reversed."""
    every = lines(session, admission_id)
    reversed_ids = {c.reverses_id for c in every if c.reverses_id}
    return [c for c in every if c.reverses_id is None and c.id not in reversed_ids]


# ---- daily lines ------------------------------------------------------------------------------


def _spans(
    session: Session, state: adm.AdmissionState
) -> tuple[list[Span], dict[str, BedCategory]]:
    spans, used = [], {}
    for stay in state.stays:
        bed = session.get(Bed, stay.bed_id)
        category = session.get(BedCategory, bed.category_id) if bed else None
        if category is None:
            raise ChargeError("A bed in this stay has no category")
        used[category.id] = category
        spans.append(Span(category.id, category.bed_rate_paise, stay.start, stay.end))
    return spans, used


def expected_days(session: Session, admission_id: str, *, as_of: datetime) -> list[BedDay]:
    """The bed days the stay comes to now, under the hospital's rule."""
    state = adm.get(session, admission_id)
    spans, _ = _spans(session, state)
    return bed_days(spans, policy=settings(session).policy, as_of=adm.utc(as_of))


@dataclass(frozen=True)
class SyncResult:
    added: int
    reversed: int


def _rate(category: BedCategory, kind: ChargeKind) -> int:
    return {
        ChargeKind.BED: category.bed_rate_paise,
        ChargeKind.NURSING: category.nursing_rate_paise,
        ChargeKind.VISIT: category.visit_rate_paise,
    }[kind]


@dataclass(frozen=True)
class DailyPlan:
    """What ``sync_daily_charges`` would do now: lines to reverse and lines to add."""

    to_reverse: list[IpdCharge]
    to_add: list[tuple[str, date, BedCategory, int]]  # (kind, date, category, rate)

    @property
    def pending_paise(self) -> int:
        """The change to the account if the plan were carried out."""
        return sum(rate for *_, rate in self.to_add) - sum(c.amount_paise for c in self.to_reverse)


def plan_daily(session: Session, *, admission_id: str, as_of: datetime) -> DailyPlan:
    """Work out, without writing anything, how the daily lines differ from the stay."""
    try:
        state = adm.get(session, admission_id)
    except adm.AdmissionError:
        state = None  # cancelled: every automatic line goes
    wanted: dict[tuple[str, date], tuple[BedCategory, int]] = {}
    if state is not None:
        spans, categories = _spans(session, state)
        for day in bed_days(spans, policy=settings(session).policy, as_of=adm.utc(as_of)):
            category = categories[day.category_id]
            for kind in DAILY_KINDS:
                rate = _rate(category, kind)
                if rate > 0:
                    wanted[(kind.value, day.on)] = (category, rate)
    standing = {(c.kind, c.charge_date): c for c in _standing(session, admission_id) if c.automatic}
    to_reverse = [
        line
        for key, line in standing.items()
        if (target := wanted.get(key)) is None or target[0].id != line.category_id
    ]
    to_add = [
        (code, on, category, rate)
        for (code, on), (category, rate) in sorted(
            wanted.items(), key=lambda kv: (kv[0][1], kv[0][0])
        )
        if (posted := standing.get((code, on))) is None or posted.category_id != category.id
    ]  # a day already charged in the same category keeps the rate of that day
    return DailyPlan(to_reverse, to_add)


def sync_daily_charges(session: Session, *, admission_id: str, entry: adm.Entry) -> SyncResult:
    """Bring the bed, nursing and visit lines in line with the stay as it stands at
    ``entry.now``: add days not yet charged, reverse days that no longer apply (a discharge
    entered earlier, a cancelled admission, a different category after a transfer was undone).
    Calling it again with nothing changed adds and reverses nothing."""
    plan = plan_daily(session, admission_id=admission_id, as_of=entry.now)
    for line in plan.to_reverse:
        _reverse(session, line, "The stay changed", entry)
    for code, on, category, rate in plan.to_add:
        name = DAILY_NAMES[ChargeKind(code)]
        session.add(IpdCharge(
            admission_id=admission_id, kind=code, charge_date=on,
            description=f"{name}: {category.name}"[:120], category_id=category.id, qty=1,
            rate_paise=rate, amount_paise=rate, automatic=True, entered_at=adm.utc(entry.now),
            entered_by_id=entry.actor_id,
        ))  # fmt: skip
    session.flush()
    added, reversed_count = len(plan.to_add), len(plan.to_reverse)
    if added or reversed_count:
        audit.record(session, action="ipd.charges.synced", now=entry.now,
                     actor_id=entry.actor_id, entity_type="admission", entity_id=admission_id,
                     detail={"added": added, "reversed": reversed_count})  # fmt: skip
    return SyncResult(added, reversed_count)


# ---- other lines ------------------------------------------------------------------------------


def _stay_dates(state: adm.AdmissionState, now: datetime) -> tuple[date, date]:
    first = adm.utc(state.admission.admitted_at).astimezone(INDIA).date()
    end = state.ends_at or adm.utc(now)
    return first, end.astimezone(INDIA).date()


def add_charge(
    session: Session, *, admission_id: str, kind: ChargeKind, description: str, qty: int,
    rate_paise: int, charge_date: date, entry: adm.Entry, service_code: str = "",
) -> IpdCharge:  # fmt: skip
    """A line typed in by a person: a procedure, a consumable, an ambulance trip..."""
    try:
        state = adm.get(session, admission_id)
    except adm.AdmissionError as error:
        raise ChargeError(str(error)) from error
    kind = ChargeKind(kind)
    if kind in DAILY_KINDS:
        raise ChargeError("Bed, nursing and visit charges come from the stay itself")
    text = " ".join(description.split())
    if not text:
        raise ChargeError("Say what the charge is for")
    if len(text) > 120:
        raise ChargeError("Keep the description under 120 letters")
    if not 1 <= qty <= MAX_QTY:
        raise ChargeError(f"The quantity is between 1 and {MAX_QTY}")
    if not 0 <= rate_paise <= MAX_RATE_PAISE:
        raise ChargeError("The rate looks wrong")
    first, last = _stay_dates(state, entry.now)
    if not first <= charge_date <= last:
        raise ChargeError("The date must be during the stay")
    line = IpdCharge(
        admission_id=admission_id, kind=kind.value, charge_date=charge_date, description=text,
        service_code=service_code, qty=qty, rate_paise=rate_paise, amount_paise=qty * rate_paise,
        automatic=False, entered_at=adm.utc(entry.now), entered_by_id=entry.actor_id,
    )  # fmt: skip
    session.add(line)
    session.flush()
    audit.record(session, action="ipd.charge.added", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission_id,
                 detail={"charge": line.id, "amount_paise": line.amount_paise})  # fmt: skip
    return line


def add_service(
    session: Session, *, admission_id: str, service_code: str, qty: int, charge_date: date,
    entry: adm.Entry,
) -> IpdCharge:  # fmt: skip
    """A service from the rate list, at today's rate."""
    service = session.scalars(
        select(ServiceRate).where(ServiceRate.code == service_code, ServiceRate.active.is_(True))
    ).first()
    if service is None:
        raise ChargeError("No such service in the rate list")
    return add_charge(session, admission_id=admission_id, kind=ChargeKind.SERVICE,
                      description=service.name, qty=qty, rate_paise=service.rate_paise,
                      charge_date=charge_date, entry=entry, service_code=service.code)  # fmt: skip


def _reverse(session: Session, line: IpdCharge, reason: str, entry: adm.Entry) -> IpdCharge:
    reversal = IpdCharge(
        admission_id=line.admission_id, kind=line.kind, charge_date=line.charge_date,
        description=line.description, service_code=line.service_code,
        category_id=line.category_id, qty=-line.qty, rate_paise=line.rate_paise,
        amount_paise=-line.amount_paise, automatic=line.automatic, reverses_id=line.id,
        reason=reason, entered_at=adm.utc(entry.now), entered_by_id=entry.actor_id,
    )  # fmt: skip
    session.add(reversal)
    session.flush()
    return reversal


def reverse_charge(session: Session, *, charge_id: str, reason: str, entry: adm.Entry) -> IpdCharge:
    """Cancel a line typed in by mistake. The line stays; a reversing line cancels it."""
    line = session.get(IpdCharge, charge_id)
    if line is None:
        raise ChargeError("No such charge")
    if line.reverses_id is not None:
        raise ChargeError("This line is itself a reversal")
    if line.automatic:
        raise ChargeError("Bed, nursing and visit charges follow the stay: correct the stay")
    if line not in _standing(session, line.admission_id):
        raise ChargeError("This charge has already been reversed")
    why = " ".join(reason.split())
    if not why:
        raise ChargeError("Say why the charge is being reversed")
    reversal = _reverse(session, line, why, entry)
    audit.record(session, action="ipd.charge.reversed", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=line.admission_id,
                 detail={"charge": line.id})  # fmt: skip
    return reversal
