from decimal import Decimal

import pytest

from vshms.ui.words import number_in_words, rupees_in_words


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("950", "Rupees Nine Hundred Fifty Only"),
        ("27", "Rupees Twenty-Seven Only"),
        ("1360", "Rupees One Thousand Three Hundred Sixty Only"),
        ("18640", "Rupees Eighteen Thousand Six Hundred Forty Only"),
        ("100000", "Rupees One Lakh Only"),
        ("123456", "Rupees One Lakh Twenty-Three Thousand Four Hundred Fifty-Six Only"),
        ("10000000", "Rupees One Crore Only"),
        (
            "12345678",
            "Rupees One Crore Twenty-Three Lakh Forty-Five Thousand Six Hundred Seventy-Eight Only",
        ),
        ("0", "Rupees Zero Only"),
        ("12.50", "Rupees Twelve and Fifty Paise Only"),
        ("0.05", "Rupees Zero and Five Paise Only"),
        ("19.999", "Rupees Twenty Only"),  # rounds to the paisa first
    ],
)
def test_amounts_are_written_the_indian_way(amount: str, expected: str) -> None:
    assert rupees_in_words(Decimal(amount)) == expected


def test_a_number_above_a_hundred_crore_repeats_crore() -> None:
    assert number_in_words(1_500_000_000) == "One Hundred Fifty Crore"


def test_a_round_thousand_has_no_stray_words() -> None:
    assert number_in_words(2_000) == "Two Thousand"
    assert number_in_words(300_000) == "Three Lakh"


def test_negative_amounts_are_refused() -> None:
    with pytest.raises(ValueError, match="Negative"):
        number_in_words(-1)
