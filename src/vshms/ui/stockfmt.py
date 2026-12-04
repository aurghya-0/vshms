"""Formatting and parsing helpers for the stock screens. Pure functions; no web or database code.

Pack expiry dates are printed as MM/YY, so that is what people type. A month-only expiry means
the last day of that month (the usual reading of a pack date).
"""

import calendar
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

NEAR_DAYS = 90  # what the "near expiry" alert covers
SOON_DAYS = 30  # shown as urgent

_MONTH_YEAR = re.compile(r"^(\d{1,2})\s*[/\-.]\s*(\d{2}|\d{4})$")
_FULL = re.compile(r"^(\d{1,2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{4})$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def parse_expiry(raw: str) -> date:
    """'03/27' or '03/2027' -> 31 March 2027; '15-03-2027' or '2027-03-15' -> that day."""
    text = raw.strip()
    if match := _MONTH_YEAR.match(text):
        month, year = int(match[1]), int(match[2])
        year += 2000 if year < 100 else 0
        if 1 <= month <= 12 and 2000 <= year <= 2099:
            return date(year, month, calendar.monthrange(year, month)[1])
    elif match := _FULL.match(text):
        try:
            return date(int(match[3]), int(match[2]), int(match[1]))
        except ValueError:
            pass
    elif match := _ISO.match(text):
        try:
            return date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            pass
    raise ValueError("Enter the expiry as printed on the pack, for example 03/27")


def expiry_text(expiry: date) -> str:
    """The date as printed on packs: MM/YY."""
    return f"{expiry.month:02d}/{expiry.year % 100:02d}"


@dataclass(frozen=True)
class ExpiryState:
    kind: str  # expired | soon | near | ok
    label: str  # plain words, shown next to the date


def expiry_state(expiry: date, today: date) -> ExpiryState:
    """Where a batch stands today. A batch is usable up to and including its expiry date."""
    days = (expiry - today).days
    if days < 0:
        return ExpiryState("expired", "Expired")
    if days == 0:
        return ExpiryState("soon", "Expires today")
    if days <= SOON_DAYS:
        return ExpiryState("soon", f"{days} day" if days == 1 else f"{days} days")
    if days <= NEAR_DAYS:
        return ExpiryState("near", f"{days} days")
    return ExpiryState("ok", "")


def parse_paise(raw: str, *, default: int | None = None) -> int:
    """Parse an amount typed by a person ('1,250.5') into paise. Blank gives ``default``."""
    cleaned = raw.replace(",", "").replace("₹", "").strip()
    if not cleaned:
        if default is None:
            raise ValueError("Enter an amount")
        return default
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise ValueError("Enter an amount like 125.50") from error
    if not value.is_finite() or value < 0:
        raise ValueError("Enter an amount like 125.50")
    return int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_count(raw: str, *, minimum: int = 1) -> int:
    """A whole number typed by a person; commas and spaces are ignored."""
    cleaned = raw.replace(",", "").strip()
    if not cleaned.isdigit() or int(cleaned) < minimum:
        raise ValueError("Enter a whole number" if minimum == 0 else "Enter a number above zero")
    return int(cleaned)


def paise_to_rupees(paise: int) -> Decimal:
    return (Decimal(paise) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def pack_text(units: int, pack_size: int) -> str:
    """'12 packs + 5' for 125 units in packs of 10; empty when an item is not sold in packs."""
    if pack_size <= 1:
        return ""
    packs, loose = divmod(abs(units), pack_size)
    sign = "-" if units < 0 else ""
    if packs == 0:
        return ""
    return f"{sign}{packs} pack{'s' if packs != 1 else ''}" + (f" + {loose}" if loose else "")
