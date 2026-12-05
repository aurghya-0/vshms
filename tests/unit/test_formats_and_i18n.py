"""Indian number, date and financial-year formats, and the translation catalogues (task B5)."""

import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from babel.messages.extract import extract_from_dir
from babel.messages.pofile import read_po
from babel.numbers import format_decimal
from hypothesis import given
from hypothesis import strategies as st

from vshms import i18n
from vshms.ui import filters

# ---- rupees with lakh/crore grouping -----------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        (0, "₹0.00"),
        (5, "₹5.00"),
        (999, "₹999.00"),
        (1000, "₹1,000.00"),
        (100000, "₹1,00,000.00"),
        (123456, "₹1,23,456.00"),
        (Decimal("123456.5"), "₹1,23,456.50"),
        (10_000_000, "₹1,00,00,000.00"),
        (Decimal("1234567890.12"), "₹1,23,45,67,890.12"),
        (-1200, "-₹1,200.00"),
        (Decimal("-0.005"), "-₹0.01"),  # rounds half up, away from zero
        (Decimal("0.004"), "₹0.00"),
        ("2500", "₹2,500.00"),
    ],
)
def test_rupees_use_lakh_and_crore_grouping(amount: Decimal | int | str, expected: str) -> None:
    assert filters.rupees(amount) == expected


def test_a_missing_amount_shows_nothing_not_zero() -> None:
    assert filters.rupees(None) == "" and filters.rupees("") == ""


@given(st.decimals(min_value=Decimal("-1e12"), max_value=Decimal("1e12"), places=2))
def test_grouping_matches_babels_indian_locale(amount: Decimal) -> None:
    """Invariant: our grouping equals Babel's own en_IN pattern for any two-decimal amount."""
    expected = format_decimal(amount, format="#,##,##0.00", locale="en_IN")
    assert filters.inr(amount) == expected


@given(st.decimals(min_value=Decimal("-1e9"), max_value=Decimal("1e9"), places=2))
def test_formatted_amounts_read_back_to_the_same_value(amount: Decimal) -> None:
    text = filters.inr(amount).replace(",", "")

    assert Decimal(text) == amount


# ---- dates and the financial year --------------------------------------------------------------


def test_dates_show_day_month_year() -> None:
    assert filters.dmy(date(2026, 12, 4)) == "04-12-2026"
    assert filters.dmy(datetime(2026, 3, 1, 23, 59)) == "01-03-2026"
    assert filters.dmy(None) == ""


@pytest.mark.parametrize(
    ("day", "year"),
    [
        (date(2026, 3, 31), "25-26"),  # the last day of the old year
        (date(2026, 4, 1), "26-27"),  # the first day of the new one
        (date(2026, 12, 4), "26-27"),
        (date(2027, 1, 1), "26-27"),
        (date(1999, 12, 31), "99-00"),  # century rollover
        (date(2000, 3, 31), "99-00"),
        (datetime(2026, 3, 31, 23, 59, 59), "25-26"),
    ],
)
def test_the_financial_year_runs_april_to_march(day: date, year: str) -> None:
    assert filters.financial_year(day) == year


def test_financial_year_bounds_for_both_sides_of_the_boundary() -> None:
    assert filters.financial_year_bounds(date(2026, 3, 31)) == (date(2025, 4, 1), date(2026, 3, 31))
    assert filters.financial_year_bounds(date(2026, 4, 1)) == (date(2026, 4, 1), date(2027, 3, 31))


@given(st.dates(min_value=date(1950, 1, 1), max_value=date(2100, 12, 31)))
def test_every_date_falls_inside_its_own_financial_year_and_labels_agree(day: date) -> None:
    """Invariant: the bounds contain the date, span exactly a year, and match the label."""
    start, end = filters.financial_year_bounds(day)

    assert start <= day <= end
    assert (start.month, start.day, end.month, end.day) == (4, 1, 3, 31)
    assert end.year == start.year + 1
    assert filters.financial_year(day) == f"{start.year % 100:02d}-{end.year % 100:02d}"


# ---- the translation catalogues ----------------------------------------------------------------

SRC = Path(i18n.__file__).parent
POT = SRC / "locale" / "messages.pot"
SHELL_AND_LOGIN = [
    "templates/base.html",
    "templates/auth/login.html",
    "templates/auth/first.html",
    "templates/connect.html",
    "templates/errors/denied.html",
    "templates/errors/module_off.html",
    "templates/errors/session.html",
]


def extracted(only: list[str] | None = None) -> set[str]:
    method_map = [("**.py", "python"), ("**/templates/**.html", "jinja2")]
    options = {"**/templates/**.html": {"extensions": "jinja2.ext.i18n"}}
    found = set()
    for filename, _line, message, _comments, _context in extract_from_dir(
        SRC, method_map, options, keywords={"_": None, "t": (2,)}
    ):
        if isinstance(message, str) and (only is None or filename.replace("\\", "/") in only):
            found.add(message)
    return found


def catalogue_ids(path: Path) -> set[str]:
    with path.open("rb") as handle:
        return {str(m.id) for m in read_po(handle) if m.id}


def test_the_template_catalogue_is_up_to_date_with_the_source() -> None:
    """Run the extract command from babel.cfg and update the catalogues if this fails."""
    assert extracted() == catalogue_ids(POT)


@pytest.mark.parametrize("language", ["hi", "bn", "mr"])
def test_every_shell_login_and_error_string_is_translated(language: str) -> None:
    tables = i18n.load_translations()

    shell = extracted(SHELL_AND_LOGIN)
    untranslated = {m for m in shell if m not in tables[language]}

    assert len(shell) > 40, "the extraction found the shell strings"
    assert not untranslated, sorted(untranslated)


def test_translations_keep_the_same_placeholders_as_the_english() -> None:
    placeholder = re.compile(r"%\([a-z_]+\)[sd]")
    for language in ("hi", "bn", "mr"):
        for english, text in i18n.load_translations()[language].items():
            assert sorted(placeholder.findall(text)) == sorted(placeholder.findall(english)), (
                language,
                english,
            )


def test_an_unknown_text_or_language_falls_back_to_the_english_text() -> None:
    tables = i18n.load_translations()

    assert i18n.translate(tables, "hi", "Not a real message") == "Not a real message"
    assert i18n.translate(tables, "fr", "Sign in") == "Sign in"
    assert i18n.translate(tables, "en", "Sign in") == "Sign in"
    assert i18n.translate(tables, "hi", "Sign in") == "साइन इन"


def test_fuzzy_and_empty_entries_are_not_used(tmp_path: Path) -> None:
    folder = tmp_path / "hi" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    (folder / "messages.po").write_text(
        'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=utf-8\\n"\n\n'
        'msgid "One"\nmsgstr "एक"\n\n'
        '#, fuzzy\nmsgid "Two"\nmsgstr "दो (unreviewed)"\n\n'
        'msgid "Three"\nmsgstr ""\n',
        encoding="utf-8",
    )

    table = i18n.load_translations(tmp_path)["hi"]

    assert table == {"One": "एक"}
