"""Dose shorthand (vshms.prescriptions.shorthand, docs/OPD.md)."""

from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vshms.prescriptions.shorthand import (
    Dose,
    Food,
    Frequency,
    ShorthandError,
    Unit,
    amount_text,
    parse,
    words,
)


def english(text: str) -> str:
    return text


def said(typed: str) -> list[str]:
    return words(parse(typed), english)


def test_a_three_part_pattern_reads_morning_afternoon_night() -> None:
    dose = parse("1-0-1 x5d AF")

    assert dose.slots == (1, 0, 1) and dose.days == 5 and dose.food is Food.AFTER
    assert said("1-0-1 x5d AF") == ["morning 1", "night 1", "for 5 days", "after food"]
    assert dose.quantity == 10


def test_a_four_part_pattern_adds_the_evening() -> None:
    assert said("1-1-1-1") == ["morning 1", "afternoon 1", "evening 1", "night 1"]


def test_halves_and_quarters_print_as_glyphs() -> None:
    dose = parse("½-0-1/2 x3d")

    assert dose.slots == (Fraction(1, 2), 0, Fraction(1, 2)) and dose.quantity == 3
    assert said("½-0-1/2") == ["morning ½", "night ½"]
    assert amount_text(Fraction(3, 2)) == "1½" and amount_text(Fraction(1, 3)) == "1/3"


@pytest.mark.parametrize(
    ("typed", "frequency"),
    [("OD", Frequency.OD), ("bd", Frequency.BD), ("BID", Frequency.BD), ("TDS", Frequency.TDS),
     ("tid", Frequency.TDS), ("QID", Frequency.QID), ("HS", Frequency.HS), ("SOS", Frequency.SOS),
     ("PRN", Frequency.SOS), ("STAT", Frequency.STAT)],
)  # fmt: skip
def test_frequency_words_and_their_latin_aliases(typed: str, frequency: Frequency) -> None:
    assert parse(typed).frequency is frequency


def test_sos_and_stat_have_no_daily_amount_or_quantity() -> None:
    assert parse("SOS x5d").per_day is None and parse("SOS x5d").quantity is None
    assert said("STAT") == ["one dose now"]


def test_weeks_count_as_seven_days_and_months_are_left_to_the_doctor() -> None:
    assert parse("BD x2w").days == 14 and parse("BD x2w").quantity == 28
    month = parse("OD x1m")
    assert month.unit is Unit.MONTHS and month.days is None and month.quantity is None
    assert said("OD x1m") == ["once a day", "for 1 month"]


def test_before_food_in_shorthand_and_latin() -> None:
    assert parse("OD BF").food is Food.BEFORE and parse("OD AC").food is Food.BEFORE
    assert parse("OD PC").food is Food.AFTER


def test_what_the_doctor_typed_is_kept_with_spacing_tidied() -> None:
    assert parse("  1-0-1   x5d  AF ").typed == "1-0-1 x5d AF"


def test_the_multiplication_sign_works_like_x() -> None:
    assert parse("TDS " + chr(0xD7) + "5d").days == 5


@pytest.mark.parametrize(
    ("typed", "words_in_message"),
    [("", "Write how"), ("x5d", "Say when"), ("1-0-1 BD", "once"), ("1-0-1 1-1-1", "once"),
     ("0-0-0", "no dose"), ("BD x5d x3d", "duration once"), ("BD x0d", "1 day to 1 year"),
     ("BD x400d", "1 day to 1 year"), ("BD x13m", "1 day to 1 year"), ("OD AF BF", "once"),
     ("1-0-1 daily", "Not understood: DAILY"), ("1-0", "Not understood"),
     ("STAT x3d", "no duration")],
)  # fmt: skip
def test_anything_unclear_is_refused_and_named_not_guessed(
    typed: str, words_in_message: str
) -> None:
    with pytest.raises(ShorthandError, match=words_in_message):
        parse(typed)


slot = st.sampled_from(["0", "1", "2", "½", "1/2", "3"])


@given(
    st.lists(slot, min_size=3, max_size=4), st.integers(1, 60), st.sampled_from(["", "AF", "BF"])
)
def test_a_pattern_reads_back_the_same_numbers_and_quantity_covers_the_course(
    parts: list[str], days: int, food: str
) -> None:
    """Invariant: every part of the pattern is read as typed, and the suggested quantity is the
    smallest whole number of units that covers every dose of the course."""
    if all(p == "0" for p in parts):
        return
    typed = f"{'-'.join(parts)} x{days}d {food}".strip()

    dose = parse(typed)

    expected = tuple(Fraction(1, 2) if p in ("½", "1/2") else Fraction(p) for p in parts)
    assert dose.slots == expected
    assert dose.quantity is not None
    total = sum(expected, Fraction(0)) * days
    assert dose.quantity >= total > dose.quantity - 1


def test_words_go_through_the_translate_function() -> None:
    marked = words(parse("1-0-1 x5d AF"), lambda text: f"<{text}>")

    assert marked == ["<morning> 1", "<night> 1", "<for 5 days>", "<after food>"]


def test_a_dose_can_be_built_directly_for_stored_values() -> None:
    dose = Dose(typed="BD", frequency=Frequency.BD, duration=1, unit=Unit.WEEKS)

    assert words(dose, english) == ["twice a day", "for 1 week"]


@pytest.mark.parametrize("language", ["hi", "bn", "mr"])
def test_every_instruction_piece_is_translated_for_the_printout(language: str) -> None:
    from vshms.i18n import load_translations, translate
    from vshms.prescriptions.shorthand import PIECES

    tables = load_translations()
    missing = [p for p in PIECES.values() if p not in tables[language]]

    assert missing == []
    printed = words(parse("1-0-1 x5d AF"), lambda text: translate(tables, language, text))
    assert len(printed) == 4 and all(piece.isascii() is False for piece in printed)
    assert "5" in printed[2]
