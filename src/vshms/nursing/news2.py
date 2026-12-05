"""The National Early Warning Score 2 (NEWS2), worked out from one set of vitals.

Source: Royal College of Physicians, *National Early Warning Score (NEWS) 2: Standardising the
assessment of acute-illness severity in the NHS*, London, December 2017, Chart 1 (the NEWS2
scoring system) and Chart 2 (the clinical response thresholds). Every band below is copied from
that chart. TODO(compliance): verify against the published chart with the clinical reviewer
before any hospital relies on it.

The score flags a patient who may be getting worse; it does not decide treatment. A set with any
of the seven parameters missing has no total (NEWS2 is only defined for a complete set), but the
parts that were recorded are still scored and shown.

Pure functions: no database, no clock.
"""

from dataclasses import dataclass
from enum import StrEnum

# (upper bound inclusive, points), checked in order; the last band has no upper bound (None).
type Bands = tuple[tuple[int | None, int], ...]

RESPIRATION: Bands = ((8, 3), (11, 1), (20, 0), (24, 2), (None, 3))  # breaths per minute
SPO2_SCALE_1: Bands = ((91, 3), (93, 2), (95, 1), (None, 0))  # %
SPO2_SCALE_2_LOW: Bands = ((83, 3), (85, 2), (87, 1), (None, 0))  # %, up to 92 or on air
SPO2_SCALE_2_ON_OXYGEN: Bands = ((92, 0), (94, 1), (96, 2), (None, 3))  # %, from 93 on oxygen
SYSTOLIC: Bands = ((90, 3), (100, 2), (110, 1), (219, 0), (None, 3))  # mmHg
PULSE: Bands = ((40, 3), (50, 1), (90, 0), (110, 1), (130, 2), (None, 3))  # beats per minute
TEMPERATURE_C10: Bands = ((350, 3), (360, 1), (380, 0), (390, 1), (None, 2))  # tenths of °C
ON_OXYGEN_POINTS = 2
NOT_ALERT_POINTS = 3  # new confusion, or responds only to voice or pain, or unresponsive

PARAMETERS = ("resp_rate", "spo2", "on_oxygen", "systolic", "pulse", "consciousness", "temp_c10")


class Consciousness(StrEnum):
    """ACVPU: alert, new confusion, responds to voice, responds to pain, unresponsive."""

    ALERT = "alert"
    CONFUSION = "confusion"
    VOICE = "voice"
    PAIN = "pain"
    UNRESPONSIVE = "unresponsive"


class Risk(StrEnum):
    """Chart 2 of the RCP document."""

    LOW = "low"  # aggregate 0-4
    LOW_MEDIUM = "low_medium"  # a score of 3 in any single parameter
    MEDIUM = "medium"  # aggregate 5-6: the key threshold for an urgent response
    HIGH = "high"  # aggregate 7 or more


@dataclass(frozen=True)
class Vitals:
    """One set of observations. ``None`` means not recorded."""

    resp_rate: int | None = None
    spo2: int | None = None
    on_oxygen: bool | None = None
    systolic: int | None = None
    pulse: int | None = None
    consciousness: Consciousness | None = None
    temp_c10: int | None = None


@dataclass(frozen=True)
class Score:
    parts: dict[str, int]  # parameter -> points, for those recorded
    missing: tuple[str, ...]

    @property
    def total(self) -> int | None:
        return None if self.missing else sum(self.parts.values())

    @property
    def risk(self) -> Risk | None:
        total = self.total
        if total is None:
            return None
        if total >= 7:
            return Risk.HIGH
        if total >= 5:
            return Risk.MEDIUM
        if 3 in self.parts.values():
            return Risk.LOW_MEDIUM
        return Risk.LOW


def points(value: int, bands: Bands) -> int:
    for upper, score in bands:
        if upper is None or value <= upper:
            return score
    raise AssertionError("the last band has no upper bound")  # pragma: no cover


def spo2_points(spo2: int, *, scale: int, on_oxygen: bool | None) -> int:
    """Scale 1 for most patients. Scale 2 only for a patient with hypercapnic respiratory failure,
    chosen by a clinician: 88-92% scores 0, and above 92% scores only when on oxygen."""
    if scale == 1:
        return points(spo2, SPO2_SCALE_1)
    if scale != 2:
        raise ValueError("The SpO2 scale is 1 or 2")
    if spo2 <= 92 or not on_oxygen:
        return points(spo2, SPO2_SCALE_2_LOW)
    return points(spo2, SPO2_SCALE_2_ON_OXYGEN)


def score(vitals: Vitals, *, scale: int = 1) -> Score:
    parts: dict[str, int] = {}
    if vitals.resp_rate is not None:
        parts["resp_rate"] = points(vitals.resp_rate, RESPIRATION)
    if vitals.spo2 is not None:
        parts["spo2"] = spo2_points(vitals.spo2, scale=scale, on_oxygen=vitals.on_oxygen)
    if vitals.on_oxygen is not None:
        parts["on_oxygen"] = ON_OXYGEN_POINTS if vitals.on_oxygen else 0
    if vitals.systolic is not None:
        parts["systolic"] = points(vitals.systolic, SYSTOLIC)
    if vitals.pulse is not None:
        parts["pulse"] = points(vitals.pulse, PULSE)
    if vitals.consciousness is not None:
        alert = Consciousness(vitals.consciousness) == Consciousness.ALERT
        parts["consciousness"] = 0 if alert else NOT_ALERT_POINTS
    if vitals.temp_c10 is not None:
        parts["temp_c10"] = points(vitals.temp_c10, TEMPERATURE_C10)
    return Score(parts, tuple(p for p in PARAMETERS if p not in parts))
