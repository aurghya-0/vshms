"""Trend panels for the vitals chart, drawn as inline SVG on the server (docs/NURSING.md part 2).

Small multiples: one measure per panel, all on the same time axis so a moment lines up down
the page (never two scales on one plot). Blood pressure is one range mark per set, from
diastolic to systolic. The neutral band behind a panel is the range that scores 0 in NEWS2,
taken from ``vshms.nursing.news2`` so there is one source for it. Struck-out sets are not drawn.

Only geometry here; the template draws it. Pure: no database, no clock.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.nursing import news2
from vshms.nursing.vitals import Charted, from_c10

WIDTH, HEIGHT = 320, 132
LEFT, RIGHT, TOP, BOTTOM = 36, 10, 10, 24  # plot margins: y labels left, date labels below
MIN_SPAN = timedelta(hours=6)

type Band = tuple[float, float]
# One value per set (or a high and low pair for a range), None when not taken.
type Reader = Callable[[Charted], tuple[float, float | None] | None]


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    y2: float | None  # the other end of a range mark (diastolic)
    tip: str  # the tooltip: value first, then the time


@dataclass(frozen=True)
class Panel:
    key: str
    title: str
    latest: str  # the last value, for the panel heading
    points: list[Point]
    path: str  # the line through the points ('' for a range panel)
    y_ticks: list[tuple[float, str]]
    band: Band | None  # top and bottom y of the NEWS2 zero band


@dataclass(frozen=True)
class Trends:
    panels: list[Panel]
    x_ticks: list[tuple[float, str]]
    width: int = WIDTH
    height: int = HEIGHT
    left: int = LEFT
    right: int = WIDTH - RIGHT
    top: int = TOP
    bottom: int = HEIGHT - BOTTOM


def zero_band(bands: news2.Bands) -> Band | None:
    """The values scoring 0 in a NEWS2 band table, as (low, high); ``inf`` when open-ended."""
    low = -math.inf
    for upper, points in bands:
        high = math.inf if upper is None else float(upper)
        if points == 0:
            return (low, high)
        low = high + 1
    return None


def nice_ticks(low: float, high: float, count: int = 4) -> list[float]:
    """Round values from at or below ``low`` to at or above ``high``, about ``count`` steps."""
    if high <= low:
        high = low + 1
    raw = (high - low) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw)
    ticks = [round(math.floor(low / step) * step, 6)]
    while ticks[-1] < high:  # the last tick reaches the highest value
        ticks.append(round(ticks[-1] + step, 6))
    return ticks


def _text(value: float) -> str:
    return f"{value:g}"


def _x_ticks(
    start: datetime, end: datetime, x: Callable[[datetime], float]
) -> list[tuple[float, str]]:
    """Indian midnights inside the span, thinned to at most six labels."""
    day = start.astimezone(INDIA).replace(hour=0, minute=0, second=0, microsecond=0)
    days = []
    while (day := day + timedelta(days=1)) <= end:
        days.append(day)
    if not days:
        return [(x(start), start.astimezone(INDIA).strftime("%d-%m"))]
    every = math.ceil(len(days) / 6)
    return [(x(d), d.strftime("%d-%m")) for d in days[::every]]


def _one(value: float | int | None) -> tuple[float, float | None] | None:
    return None if value is None else (float(value), None)


def _readers(unit: str) -> list[tuple[str, str, Reader, Band | None]]:
    temp_band = zero_band(news2.TEMPERATURE_C10)
    shown_band = None if temp_band is None else (
        float(from_c10(int(temp_band[0]), unit)), float(from_c10(int(temp_band[1]), unit))
    )  # fmt: skip

    def temperature(c: Charted) -> tuple[float, float | None] | None:
        c10 = c.row.temp_c10
        return None if c10 is None else (float(from_c10(c10, unit)), None)

    def pressure(c: Charted) -> tuple[float, float | None] | None:
        high, low = c.row.systolic, c.row.diastolic
        return None if high is None else (float(high), None if low is None else float(low))

    return [
        ("temp", "Temperature °C" if unit == "C" else "Temperature °F", temperature, shown_band),
        ("pulse", "Pulse /min", lambda c: _one(c.row.pulse), zero_band(news2.PULSE)),
        ("resp", "Respiration /min", lambda c: _one(c.row.resp_rate),
         zero_band(news2.RESPIRATION)),
        ("bp", "Blood pressure mmHg", pressure, None),
        ("spo2", "SpO2 %", lambda c: _one(c.row.spo2), zero_band(news2.SPO2_SCALE_1)),
        ("news2", "NEWS2", lambda c: _one(c.score.total), None),
    ]  # fmt: skip


def trends(charted: list[Charted], *, unit: str) -> Trends | None:
    rows = [c for c in charted if c.struck is None]
    if not rows:
        return None
    start = min(adm.utc(c.row.taken_at) for c in rows)
    end = max(max(adm.utc(c.row.taken_at) for c in rows), start + MIN_SPAN)
    span = (end - start).total_seconds()

    def x(moment: datetime) -> float:
        return LEFT + (WIDTH - LEFT - RIGHT) * (adm.utc(moment) - start).total_seconds() / span

    panels = [_panel(key, title, rows, read, band, x) for key, title, read, band in _readers(unit)]
    return Trends([p for p in panels if p.points], _x_ticks(start, end, x))


def _panel(key: str, title: str, rows: list[Charted], read: Reader, band: Band | None,
           x: Callable[[datetime], float]) -> Panel:  # fmt: skip
    found = [(c, v) for c in rows if (v := read(c)) is not None]
    if not found:
        return Panel(key, title, "", [], "", [], None)
    values = [v[0] for _, v in found] + [v[1] for _, v in found if v[1] is not None]
    low, high = min(values), max(values)
    if band is not None:  # keep the normal range in view, but not its open ends
        low = min(low, band[0]) if math.isfinite(band[0]) else low
        high = max(high, band[1]) if math.isfinite(band[1]) else high
    ticks = nice_ticks(low, high)
    bottom_v, top_v = ticks[0], ticks[-1]

    def y(v: float) -> float:
        share = (v - bottom_v) / (top_v - bottom_v)
        return round(HEIGHT - BOTTOM - (HEIGHT - BOTTOM - TOP) * share, 1)

    def shown(v: tuple[float, float | None]) -> str:
        return _text(v[0]) if v[1] is None else f"{_text(v[0])}/{_text(v[1])}"

    points = [
        Point(round(x(c.row.taken_at), 1), y(v[0]), None if v[1] is None else y(v[1]),
              f"{shown(v)} · {adm.utc(c.row.taken_at).astimezone(INDIA):%d-%m %I:%M %p}")
        for c, v in found
    ]  # fmt: skip
    path = "" if key == "bp" else "M" + " L".join(f"{p.x},{p.y}" for p in points)
    shade = None if band is None else (y(min(band[1], top_v)), y(max(band[0], bottom_v)))
    return Panel(key, title, shown(found[-1][1]), points, path,
                 [(y(t), _text(t)) for t in ticks], shade)  # fmt: skip
