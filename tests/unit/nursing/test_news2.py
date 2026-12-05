"""NEWS2 against the published RCP 2017 chart (pure functions, no database)."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vshms.nursing import news2
from vshms.nursing.news2 import Consciousness, Risk, Vitals

CALM = Vitals(resp_rate=16, spo2=97, on_oxygen=False, systolic=120, pulse=72,
              consciousness=Consciousness.ALERT, temp_c10=370)  # fmt: skip


def with_(**change: object) -> Vitals:
    return Vitals(**{**CALM.__dict__, **change})


# Every edge of Chart 1: (parameter, value, points).
EDGES = [
    ("resp_rate", 8, 3), ("resp_rate", 9, 1), ("resp_rate", 11, 1), ("resp_rate", 12, 0),
    ("resp_rate", 20, 0), ("resp_rate", 21, 2), ("resp_rate", 24, 2), ("resp_rate", 25, 3),
    ("spo2", 91, 3), ("spo2", 92, 2), ("spo2", 93, 2), ("spo2", 94, 1), ("spo2", 95, 1),
    ("spo2", 96, 0),
    ("systolic", 90, 3), ("systolic", 91, 2), ("systolic", 100, 2), ("systolic", 101, 1),
    ("systolic", 110, 1), ("systolic", 111, 0), ("systolic", 219, 0), ("systolic", 220, 3),
    ("pulse", 40, 3), ("pulse", 41, 1), ("pulse", 50, 1), ("pulse", 51, 0), ("pulse", 90, 0),
    ("pulse", 91, 1), ("pulse", 110, 1), ("pulse", 111, 2), ("pulse", 130, 2), ("pulse", 131, 3),
    ("temp_c10", 350, 3), ("temp_c10", 351, 1), ("temp_c10", 360, 1), ("temp_c10", 361, 0),
    ("temp_c10", 380, 0), ("temp_c10", 381, 1), ("temp_c10", 390, 1), ("temp_c10", 391, 2),
]  # fmt: skip


@pytest.mark.parametrize(("parameter", "value", "expected"), EDGES)
def test_each_band_edge_scores_as_the_chart_says(parameter: str, value: int, expected: int) -> None:
    found = news2.score(with_(**{parameter: value}))

    assert found.parts[parameter] == expected


@pytest.mark.parametrize(
    ("spo2", "on_oxygen", "expected"),
    [(83, False, 3), (84, False, 2), (85, False, 2), (86, True, 1), (87, True, 1),
     (88, True, 0), (92, True, 0), (93, False, 0), (99, False, 0), (93, True, 1),
     (94, True, 1), (95, True, 2), (96, True, 2), (97, True, 3)],
)  # fmt: skip
def test_scale_2_for_hypercapnic_respiratory_failure(
    spo2: int, on_oxygen: bool, expected: int
) -> None:
    assert news2.spo2_points(spo2, scale=2, on_oxygen=on_oxygen) == expected


def test_oxygen_and_consciousness() -> None:
    assert news2.score(with_(on_oxygen=True)).parts["on_oxygen"] == 2
    for level in (Consciousness.CONFUSION, Consciousness.VOICE, Consciousness.PAIN,
                  Consciousness.UNRESPONSIVE):  # fmt: skip
        assert news2.score(with_(consciousness=level)).parts["consciousness"] == 3


@pytest.mark.parametrize(
    ("vitals", "total", "risk"),
    [
        (CALM, 0, Risk.LOW),
        (with_(pulse=95, temp_c10=385), 2, Risk.LOW),
        (with_(resp_rate=26), 3, Risk.LOW_MEDIUM),  # a 3 in a single parameter
        (with_(resp_rate=22, pulse=115, temp_c10=385), 5, Risk.MEDIUM),
        (with_(resp_rate=22, pulse=115, systolic=95, temp_c10=385), 7, Risk.HIGH),
    ],
)
def test_the_total_and_the_risk_level(vitals: Vitals, total: int, risk: Risk) -> None:
    found = news2.score(vitals)

    assert (found.total, found.risk) == (total, risk)


def test_an_incomplete_set_has_parts_but_no_total() -> None:
    found = news2.score(Vitals(pulse=135, temp_c10=370))

    assert found.parts == {"pulse": 3, "temp_c10": 0}
    assert found.total is None and found.risk is None
    assert set(found.missing) == {"resp_rate", "spo2", "on_oxygen", "systolic", "consciousness"}


def test_an_unknown_scale_is_refused() -> None:
    with pytest.raises(ValueError, match="1 or 2"):
        news2.spo2_points(95, scale=3, on_oxygen=False)


complete = st.builds(
    Vitals, resp_rate=st.integers(2, 80), spo2=st.integers(20, 100), on_oxygen=st.booleans(),
    systolic=st.integers(40, 300), pulse=st.integers(10, 300),
    consciousness=st.sampled_from(list(Consciousness)), temp_c10=st.integers(250, 450),
)  # fmt: skip


@given(complete, st.sampled_from([1, 2]))
def test_a_complete_set_always_scores_within_the_chart(vitals: Vitals, scale: int) -> None:
    """Invariant: every part is 0-3, the total is their sum (at most 20), and the risk follows
    the total exactly as Chart 2 says."""
    found = news2.score(vitals, scale=scale)

    assert all(0 <= p <= 3 for p in found.parts.values())
    assert found.total == sum(found.parts.values()) <= 20
    expected = (Risk.HIGH if found.total >= 7 else Risk.MEDIUM if found.total >= 5
                else Risk.LOW_MEDIUM if 3 in found.parts.values() else Risk.LOW)  # fmt: skip
    assert found.risk == expected


@given(st.integers(20, 99))
def test_on_scale_1_a_higher_spo2_never_scores_more(spo2: int) -> None:
    """Invariant: on scale 1 the SpO2 points never rise as the saturation rises."""
    assert news2.spo2_points(spo2 + 1, scale=1, on_oxygen=False) <= news2.spo2_points(
        spo2, scale=1, on_oxygen=False
    )
