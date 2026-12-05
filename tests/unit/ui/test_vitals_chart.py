"""Trend panel geometry for the vitals chart (pure; synthetic readings)."""

import math
from datetime import datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from vshms.core.clock import INDIA
from vshms.nursing import news2
from vshms.nursing.models import NursingVoid, VitalSigns
from vshms.nursing.vitals import Charted, as_news2
from vshms.ui import vitals_chart as vc

START = datetime(2026, 12, 1, 8, 0, tzinfo=INDIA)


def charted(hours: float, struck: bool = False, **values: object) -> Charted:
    row = VitalSigns(taken_at=START + timedelta(hours=hours), **values)
    void = NursingVoid(reason="x") if struck else None
    return Charted(row, void, news2.score(as_news2(row)), 1)


def test_the_zero_bands_come_from_the_news2_tables() -> None:
    assert vc.zero_band(news2.PULSE) == (51, 90)
    assert vc.zero_band(news2.RESPIRATION) == (12, 20)
    assert vc.zero_band(news2.SPO2_SCALE_1) == (96, math.inf)
    assert vc.zero_band(news2.TEMPERATURE_C10) == (361, 380)


def test_nothing_to_draw_without_readings() -> None:
    assert vc.trends([], unit="F") is None
    assert vc.trends([charted(0, struck=True, pulse=80)], unit="F") is None


def test_only_measures_taken_get_a_panel() -> None:
    found = vc.trends([charted(0, pulse=80), charted(4, pulse=120)], unit="F")

    assert found is not None
    (panel,) = found.panels
    assert (panel.key, panel.latest) == ("pulse", "120")
    assert panel.path.startswith("M") and panel.band is not None


def test_blood_pressure_is_a_range_and_temperature_follows_the_unit() -> None:
    found = vc.trends([charted(0, systolic=120, diastolic=80, temp_c10=370)], unit="F")

    assert found is not None
    temp, bp = found.panels
    assert temp.title == "Temperature °F" and temp.latest == "98.6"
    assert bp.latest == "120/80" and bp.path == "" and bp.points[0].y2 is not None
    assert bp.points[0].tip == "120/80 · 01-12 08:00 AM"


def test_date_labels_mark_each_midnight() -> None:
    found = vc.trends([charted(0, pulse=80), charted(60, pulse=80)], unit="C")

    assert found is not None
    assert [label for _, label in found.x_ticks] == ["02-12", "03-12"]


@given(st.lists(st.tuples(st.floats(0, 240), st.integers(10, 300)), min_size=1, max_size=30))
def test_every_point_lies_inside_the_plot(readings: list[tuple[float, int]]) -> None:
    """Invariant: whatever the readings, every point and tick is drawn inside the plot area,
    and the y ticks cover every value."""
    found = vc.trends([charted(h, pulse=p) for h, p in readings], unit="C")

    assert found is not None
    (panel,) = found.panels
    for point in panel.points:
        assert found.left - 0.1 <= point.x <= found.right + 0.1
        assert found.top - 0.1 <= point.y <= found.bottom + 0.1
    labels = [float(label) for _, label in panel.y_ticks]
    assert min(labels) <= min(p for _, p in readings) and max(labels) >= max(p for _, p in readings)
