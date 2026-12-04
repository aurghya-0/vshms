from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vshms.ui import stockfmt

TODAY = date(2026, 12, 4)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("03/27", date(2027, 3, 31)),
        ("3/27", date(2027, 3, 31)),
        ("02/2028", date(2028, 2, 29)),  # leap year: last day of February
        ("02-26", date(2026, 2, 28)),
        ("15-03-2027", date(2027, 3, 15)),
        ("2027-03-15", date(2027, 3, 15)),
    ],
)
def test_expiry_is_read_the_way_packs_print_it(typed: str, expected: date) -> None:
    assert stockfmt.parse_expiry(typed) == expected


@pytest.mark.parametrize(
    "typed", ["", "13/27", "00/27", "31-02-2027", "2027-13-01", "abc", "3/1927"]
)
def test_bad_expiry_is_refused_with_an_example(typed: str) -> None:
    with pytest.raises(ValueError, match="03/27"):
        stockfmt.parse_expiry(typed)


def test_expiry_prints_as_month_and_two_digit_year() -> None:
    assert stockfmt.expiry_text(date(2027, 3, 31)) == "03/27"


@pytest.mark.parametrize(
    ("expiry", "kind", "label"),
    [
        (date(2026, 12, 3), "expired", "Expired"),
        (date(2026, 12, 4), "soon", "Expires today"),  # usable through its expiry date
        (date(2026, 12, 5), "soon", "1 day"),
        (date(2027, 1, 3), "soon", "30 days"),
        (date(2027, 1, 4), "near", "31 days"),
        (date(2027, 3, 4), "near", "90 days"),
        (date(2027, 3, 5), "ok", ""),
    ],
)
def test_expiry_state_names_the_state_in_words(expiry: date, kind: str, label: str) -> None:
    state = stockfmt.expiry_state(expiry, TODAY)

    assert (state.kind, state.label) == (kind, label)


def test_expiry_state_across_the_financial_year_boundary() -> None:
    assert stockfmt.expiry_state(date(2026, 4, 1), date(2026, 3, 31)).kind == "soon"


@pytest.mark.parametrize(
    ("typed", "paise"),
    [("125", 12500), ("1,250.5", 125050), ("₹ 99.99", 9999), ("0.005", 1), ("0", 0)],
)
def test_amounts_become_paise(typed: str, paise: int) -> None:
    assert stockfmt.parse_paise(typed) == paise


def test_blank_amount_uses_the_default_or_is_refused() -> None:
    assert stockfmt.parse_paise("", default=0) == 0
    with pytest.raises(ValueError, match="Enter an amount"):
        stockfmt.parse_paise(" ")


@pytest.mark.parametrize("typed", ["abc", "-5", "NaN", "Infinity"])
def test_bad_amounts_are_refused(typed: str) -> None:
    with pytest.raises(ValueError, match=r"125\.50"):
        stockfmt.parse_paise(typed)


def test_counts_must_be_whole_numbers_above_the_minimum() -> None:
    assert stockfmt.parse_count("1,200") == 1200
    assert stockfmt.parse_count("0", minimum=0) == 0
    with pytest.raises(ValueError, match="above zero"):
        stockfmt.parse_count("0")
    with pytest.raises(ValueError, match="whole number"):
        stockfmt.parse_count("-1", minimum=0)
    with pytest.raises(ValueError):
        stockfmt.parse_count("2.5")


@pytest.mark.parametrize(
    ("units", "size", "text"),
    [
        (125, 10, "12 packs + 5"),
        (10, 10, "1 pack"),
        (7, 10, ""),
        (100, 1, ""),
        (-25, 10, "-2 packs + 5"),
    ],
)
def test_pack_text(units: int, size: int, text: str) -> None:
    assert stockfmt.pack_text(units, size) == text


@given(st.integers(min_value=0, max_value=10**9))
def test_paise_round_trip_through_rupees(paise: int) -> None:
    """Invariant: showing paise as rupees and typing them back gives the same paise."""
    assert stockfmt.parse_paise(str(stockfmt.paise_to_rupees(paise))) == paise


def test_paise_to_rupees_is_a_two_place_decimal() -> None:
    assert stockfmt.paise_to_rupees(12345) == Decimal("123.45")
