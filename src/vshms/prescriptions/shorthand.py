"""Dose shorthand on OPD prescriptions (docs/OPD.md): what a doctor types, and the plain words
printed for the patient.

``1-0-1 x5d AF`` means one in the morning and one at night, for 5 days, after food. A pattern of
three numbers is morning-afternoon-night; four is morning-afternoon-evening-night. Instead of a
pattern a doctor may write a frequency (OD, BD, TDS, QID, HS, SOS, STAT). Anything not understood
is refused, naming the part, rather than guessed: a misread dose is a clinical error.

The words are built from short pieces ("morning", "for 5 days", "after food") so each language
only translates pieces, never whole sentences; the printout lays them out with separators.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction


class Frequency(StrEnum):
    OD = "OD"  # once a day
    BD = "BD"  # twice a day
    TDS = "TDS"  # three times a day
    QID = "QID"  # four times a day
    HS = "HS"  # at bedtime
    SOS = "SOS"  # when needed
    STAT = "STAT"  # once, now


class Food(StrEnum):
    NONE = ""
    AFTER = "AF"
    BEFORE = "BF"


class Unit(StrEnum):
    DAYS = "d"
    WEEKS = "w"
    MONTHS = "m"


ALIASES: dict[str, Frequency] = {
    "OD": Frequency.OD, "QD": Frequency.OD, "BD": Frequency.BD, "BID": Frequency.BD,
    "TDS": Frequency.TDS, "TID": Frequency.TDS, "QID": Frequency.QID, "QDS": Frequency.QID,
    "HS": Frequency.HS, "SOS": Frequency.SOS, "PRN": Frequency.SOS, "STAT": Frequency.STAT,
}  # fmt: skip
FOOD: dict[str, Food] = {
    "AF": Food.AFTER, "PC": Food.AFTER, "BF": Food.BEFORE, "AC": Food.BEFORE,
}  # fmt: skip
# Doses per day for a frequency, used to suggest a quantity. SOS and STAT have none.
PER_DAY: dict[Frequency, int] = {
    Frequency.OD: 1, Frequency.BD: 2, Frequency.TDS: 3, Frequency.QID: 4, Frequency.HS: 1,
}  # fmt: skip

_AMOUNT = r"(?:\d{1,2}(?:/\d)?|½|¼|¾)"
_PATTERN = re.compile(rf"^{_AMOUNT}(?:-{_AMOUNT}){{2,3}}$")
_DURATION = re.compile(r"^X?(\d{1,3})(D|W|M)$")
_GLYPHS = {"½": Fraction(1, 2), "¼": Fraction(1, 4), "¾": Fraction(3, 4)}
MAX_DAYS = 365


class ShorthandError(Exception):
    """The shorthand could not be read; the message names the part, in plain words."""


@dataclass(frozen=True)
class Dose:
    typed: str  # as the doctor wrote it, kept on the record
    slots: tuple[Fraction, ...] = ()  # the pattern: morning, afternoon, [evening,] night
    frequency: Frequency | None = None
    duration: int | None = None
    unit: Unit = Unit.DAYS
    food: Food = Food.NONE

    @property
    def per_day(self) -> Fraction | None:
        """How many units a day, when that is fixed (not for SOS or STAT)."""
        if self.slots:
            return sum(self.slots, Fraction(0))
        if self.frequency in PER_DAY:
            return Fraction(PER_DAY[self.frequency])
        return None

    @property
    def days(self) -> int | None:
        """The course in days, when it is given in days or weeks. A month is left as a month:
        28, 30 or 31 days is the doctor's call, not ours."""
        if self.duration is None or self.unit == Unit.MONTHS:
            return None
        return self.duration * (7 if self.unit == Unit.WEEKS else 1)

    @property
    def quantity(self) -> int | None:
        """Units for the whole course, rounded up, when it can be worked out; a suggestion only."""
        if self.per_day is None or self.days is None:
            return None
        total = self.per_day * self.days
        return int(total) if total.denominator == 1 else int(total) + 1


def _amount(text: str) -> Fraction:
    if text in _GLYPHS:
        return _GLYPHS[text]
    return Fraction(text)


def parse(typed: str) -> Dose:
    """Read a doctor's shorthand. Raises ``ShorthandError`` naming what was not understood."""
    words = typed.upper().replace(chr(0xD7), "X").split()  # the multiplication sign, as in x5d
    if not words:
        raise ShorthandError("Write how to take it, for example 1-0-1 x5d AF")
    slots: tuple[Fraction, ...] = ()
    frequency: Frequency | None = None
    duration: int | None = None
    unit = Unit.DAYS
    food = Food.NONE
    for word in words:
        if _PATTERN.match(word):
            if slots or frequency:
                raise ShorthandError(f"Give the times once: {word} repeats them")
            slots = tuple(_amount(part) for part in word.split("-"))
            if not any(slots):
                raise ShorthandError(f"{word} gives no dose at any time of day")
        elif word in ALIASES:
            if slots or frequency:
                raise ShorthandError(f"Give the times once: {word} repeats them")
            frequency = ALIASES[word]
        elif (match := _DURATION.match(word)) is not None:
            if duration is not None:
                raise ShorthandError(f"Give the duration once: {word} repeats it")
            duration, unit = int(match.group(1)), Unit(match.group(2).lower())
            days = duration * {"d": 1, "w": 7, "m": 30}[unit.value]
            if duration == 0 or days > MAX_DAYS:
                raise ShorthandError(f"Check the duration {word}: 1 day to 1 year")
        elif word in FOOD:
            if food is not Food.NONE:
                raise ShorthandError(f"Give before or after food once: {word} repeats it")
            food = FOOD[word]
        else:
            raise ShorthandError(f"Not understood: {word}. Use for example 1-0-1, BD, x5d, AF")
    if not slots and frequency is None:
        raise ShorthandError("Say when to take it: a pattern such as 1-0-1, or OD, BD, TDS, SOS")
    if frequency is Frequency.STAT and duration is not None:
        raise ShorthandError("STAT is a single dose now; it has no duration")
    return Dose(typed=" ".join(typed.split()), slots=slots, frequency=frequency,
                duration=duration, unit=unit, food=food)  # fmt: skip


# ---- the plain words --------------------------------------------------------------------------
# Every piece is an English msgid translated through the catalogue (vshms.i18n), so the printout
# can show the same instructions in the patient's language. The pieces are marked for extraction
# with ``_`` below; ``words`` receives the translate function to use.

SLOT_NAMES_3 = ("morning", "afternoon", "night")
SLOT_NAMES_4 = ("morning", "afternoon", "evening", "night")


def _(text: str) -> str:  # marks a piece for message extraction; translated in ``words``
    return text


PIECES = {
    "morning": _("morning"), "afternoon": _("afternoon"), "evening": _("evening"),
    "night": _("night"),
    Frequency.OD: _("once a day"), Frequency.BD: _("twice a day"),
    Frequency.TDS: _("three times a day"), Frequency.QID: _("four times a day"),
    Frequency.HS: _("at bedtime"), Frequency.SOS: _("only when needed"),
    Frequency.STAT: _("one dose now"),
    Food.AFTER: _("after food"), Food.BEFORE: _("before food"),
    Unit.DAYS: _("for %(n)d days"), Unit.WEEKS: _("for %(n)d weeks"),
    Unit.MONTHS: _("for %(n)d months"),
    "one_day": _("for 1 day"), "one_week": _("for 1 week"), "one_month": _("for 1 month"),
}  # fmt: skip


def amount_text(value: Fraction) -> str:
    """1, 2, ½, 1½: how an amount prints (the same in every language here)."""
    whole, part = divmod(value, 1)
    glyph = {Fraction(1, 2): "½", Fraction(1, 4): "¼", Fraction(3, 4): "¾"}.get(part)
    if part and glyph is None:
        return str(value)  # an unusual fraction such as 1/3 prints as typed
    head = str(whole) if whole or not part else ""
    return f"{head}{glyph or ''}"


def words(dose: Dose, translate: Callable[[str], str]) -> list[str]:
    """The instructions as short pieces, in the order printed: when, how long, food."""
    out: list[str] = []
    if dose.slots:
        names = SLOT_NAMES_3 if len(dose.slots) == 3 else SLOT_NAMES_4
        out += [f"{translate(PIECES[name])} {amount_text(n)}"
                for name, n in zip(names, dose.slots, strict=True) if n]  # fmt: skip
    elif dose.frequency is not None:
        out.append(translate(PIECES[dose.frequency]))
    if dose.duration is not None:
        if dose.duration == 1:
            key = {Unit.DAYS: "one_day", Unit.WEEKS: "one_week", Unit.MONTHS: "one_month"}
            out.append(translate(PIECES[key[dose.unit]]))
        else:
            out.append(translate(PIECES[dose.unit]) % {"n": dose.duration})
    if dose.food is not Food.NONE:
        out.append(translate(PIECES[dose.food]))
    return out
