"""Vitals charting and the NEWS2 score for each set (docs/NURSING.md, part 1).

A set of vitals is charted against an admission at the time it was taken, which may be earlier
than now (charting after the round is normal) but never in the future, before the admission or
after the discharge. A set charted by mistake is struck out with a reason; the original stays.

The caller commits.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.ipd import admissions as adm
from vshms.nursing import news2
from vshms.nursing.models import NURSING_POLICY_ID as POLICY_ID
from vshms.nursing.models import NursingPolicy, NursingVoid, Spo2Scale, VitalSigns

CLOCK_SKEW = timedelta(minutes=2)
DEFAULT_TEMP_UNIT = "F"  # Indian wards mostly read thermometers in °F; a hospital setting
# Typing guards, not clinical limits: a value outside these is almost surely a slip of the
# keyboard (the NEWS2 bands, not these, say what is worrying).
PLAUSIBLE: dict[str, tuple[int, int]] = {
    "temp_c10": (250, 450),
    "pulse": (10, 300),
    "resp_rate": (2, 80),
    "systolic": (40, 300),
    "diastolic": (20, 200),
    "spo2": (20, 100),
    "pain": (0, 10),
    "sugar_mgdl": (10, 700),
}
NAMES = {
    "temp_c10": "temperature", "pulse": "pulse", "resp_rate": "respiration rate",
    "systolic": "systolic pressure", "diastolic": "diastolic pressure", "spo2": "SpO2",
    "pain": "pain score", "sugar_mgdl": "blood sugar",
}  # fmt: skip


class VitalsError(Exception):
    """Charting was refused; the message says why in plain words."""


@dataclass(frozen=True)
class Reading:
    """What the nurse typed, already in stored units. ``None`` means not taken."""

    temp_c10: int | None = None
    pulse: int | None = None
    resp_rate: int | None = None
    systolic: int | None = None
    diastolic: int | None = None
    spo2: int | None = None
    on_oxygen: bool | None = None
    consciousness: news2.Consciousness | None = None
    pain: int | None = None
    sugar_mgdl: int | None = None


@dataclass(frozen=True)
class Charted:
    row: VitalSigns
    struck: NursingVoid | None
    score: news2.Score
    scale: int


# ---- the temperature unit ------------------------------------------------------------------------


def temp_unit(session: Session) -> str:
    row = session.scalars(select(NursingPolicy).where(NursingPolicy.deleted.is_(False))).first()
    return row.temp_unit if row else DEFAULT_TEMP_UNIT


def change_temp_unit(session: Session, *, unit: str, actor_id: str, now: datetime) -> str:
    if unit not in ("C", "F"):
        raise VitalsError("Choose °C or °F")
    row = session.scalars(select(NursingPolicy).where(NursingPolicy.deleted.is_(False))).first()
    if row is None:
        row = NursingPolicy(id=POLICY_ID)
        session.add(row)
    row.temp_unit = unit
    session.flush()
    audit.record(session, action="nursing.settings.changed", now=now, actor_id=actor_id,
                 entity_type="nursing_policy", entity_id=row.id,
                 detail={"temp_unit": unit})  # fmt: skip
    return unit


def to_c10(value: Decimal, unit: str) -> int:
    """A temperature as typed, in tenths of a degree Celsius (rounded half up)."""
    celsius = value if unit == "C" else (value - 32) * 5 / 9
    return int((celsius * 10).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def from_c10(c10: int, unit: str) -> Decimal:
    """For display: one decimal place in the hospital's unit."""
    celsius = Decimal(c10) / 10
    value = celsius if unit == "C" else celsius * 9 / 5 + 32
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


# ---- the SpO2 scale ------------------------------------------------------------------------------


def _struck(session: Session, kind: str) -> dict[str, NursingVoid]:
    rows = session.scalars(select(NursingVoid).where(NursingVoid.target_kind == kind))
    return {v.target_id: v for v in rows}


def scale_choices(session: Session, admission_id: str) -> list[Spo2Scale]:
    struck = _struck(session, "spo2_scale")
    rows = session.scalars(
        select(Spo2Scale)
        .where(Spo2Scale.admission_id == admission_id)
        .order_by(Spo2Scale.chosen_at)
    )
    return [r for r in rows if r.id not in struck]


def scale_at(choices: list[Spo2Scale], moment: datetime) -> int:
    """The scale in force at ``moment``: the last choice made at or before it, else scale 1."""
    current = 1
    for choice in choices:
        if adm.utc(choice.chosen_at) <= adm.utc(moment):
            current = choice.scale
    return current


def choose_scale(
    session: Session, *, admission_id: str, scale: int, reason: str, entry: adm.Entry
) -> Spo2Scale:
    """Switch the admission's SpO2 scale from now on. The reason names the clinician's decision."""
    live(session, admission_id)
    if scale not in (1, 2):
        raise VitalsError("The SpO2 scale is 1 or 2")
    if scale == scale_at(scale_choices(session, admission_id), entry.now):
        raise VitalsError(f"The patient is already on SpO2 scale {scale}")
    why = " ".join(reason.split())
    if not why:
        raise VitalsError("Say whose decision this is and why")
    row = Spo2Scale(admission_id=admission_id, scale=scale, reason=why,
                    chosen_at=adm.utc(entry.now), chosen_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.spo2_scale.chosen", now=entry.now,
                 actor_id=entry.actor_id, entity_type="admission", entity_id=admission_id,
                 detail={"scale": scale})  # fmt: skip
    return row


# ---- vitals --------------------------------------------------------------------------------------


def live(session: Session, admission_id: str) -> adm.AdmissionState:
    """The admission, or a ``VitalsError`` saying why there is none."""
    try:
        return adm.get(session, admission_id)
    except adm.AdmissionError as error:
        raise VitalsError(str(error)) from error


def check_moment(state: adm.AdmissionState, moment: datetime, now: datetime) -> datetime:
    """The moment in UTC, if it falls within the stay and is not in the future."""
    moment = adm.utc(moment)
    if moment > adm.utc(now) + CLOCK_SKEW:
        raise VitalsError("The time taken cannot be in the future")
    if moment < adm.utc(state.admission.admitted_at):
        raise VitalsError("The time taken is before the admission")
    if state.ends_at is not None and moment > state.ends_at:
        raise VitalsError("The time taken is after the discharge")
    return moment


def _check(reading: Reading) -> None:
    values = {k: getattr(reading, k) for k in PLAUSIBLE}
    if all(v is None for v in values.values()) and reading.on_oxygen is None \
            and reading.consciousness is None:  # fmt: skip
        raise VitalsError("Enter at least one reading")
    for key, value in values.items():
        low, high = PLAUSIBLE[key]
        if value is not None and not low <= value <= high:
            raise VitalsError(f"Check the {NAMES[key]}: it is outside what can be measured")
    if reading.systolic is not None and reading.diastolic is not None \
            and reading.diastolic >= reading.systolic:  # fmt: skip
        raise VitalsError("The diastolic pressure must be lower than the systolic")
    if (reading.systolic is None) != (reading.diastolic is None):
        raise VitalsError("Enter both blood pressure numbers, or neither")


def record(
    session: Session, *, admission_id: str, reading: Reading, taken_at: datetime, entry: adm.Entry
) -> VitalSigns:
    state = live(session, admission_id)
    _check(reading)
    moment = check_moment(state, taken_at, entry.now)
    consciousness = news2.Consciousness(reading.consciousness).value if reading.consciousness \
        else ""  # fmt: skip
    row = VitalSigns(
        admission_id=admission_id, taken_at=moment, temp_c10=reading.temp_c10,
        pulse=reading.pulse, resp_rate=reading.resp_rate, systolic=reading.systolic,
        diastolic=reading.diastolic, spo2=reading.spo2, on_oxygen=reading.on_oxygen,
        consciousness=consciousness, pain=reading.pain, sugar_mgdl=reading.sugar_mgdl,
        entered_at=adm.utc(entry.now), entered_by_id=entry.actor_id,
    )  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="nursing.vitals.charted", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission_id,
                 detail={"vitals": row.id})  # fmt: skip
    return row


def strike(session: Session, *, vitals_id: str, reason: str, entry: adm.Entry) -> NursingVoid:
    """Strike out a set charted by mistake (wrong patient, wrong time, a typing slip)."""
    row = session.get(VitalSigns, vitals_id)
    if row is None or row.id in _struck(session, "vitals"):
        raise VitalsError("No such set of vitals")
    why = " ".join(reason.split())
    if not why:
        raise VitalsError("Say why this is being struck out")
    void = NursingVoid(target_id=row.id, target_kind="vitals", reason=why,
                       voided_at=adm.utc(entry.now), voided_by_id=entry.actor_id)  # fmt: skip
    session.add(void)
    session.flush()
    audit.record(session, action="nursing.vitals.struck", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=row.admission_id,
                 detail={"vitals": row.id})  # fmt: skip
    return void


def as_news2(row: VitalSigns) -> news2.Vitals:
    return news2.Vitals(
        resp_rate=row.resp_rate, spo2=row.spo2, on_oxygen=row.on_oxygen, systolic=row.systolic,
        pulse=row.pulse, temp_c10=row.temp_c10,
        consciousness=news2.Consciousness(row.consciousness) if row.consciousness else None,
    )  # fmt: skip


def chart(session: Session, admission_id: str) -> list[Charted]:
    """Every set for the admission in the order taken, struck ones included, each scored with
    the SpO2 scale in force when it was taken."""
    struck = _struck(session, "vitals")
    choices = scale_choices(session, admission_id)
    rows = session.scalars(
        select(VitalSigns)
        .where(VitalSigns.admission_id == admission_id)
        .order_by(VitalSigns.taken_at, VitalSigns.entered_at)
    )
    result = []
    for row in rows:
        scale = scale_at(choices, row.taken_at)
        result.append(Charted(row, struck.get(row.id), news2.score(as_news2(row), scale=scale),
                              scale))  # fmt: skip
    return result
