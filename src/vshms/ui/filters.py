"""Template filters for Indian formats: rupee amounts, dates, financial year, invoice numbers.

These are the minimal helpers the first screens need. Task B5 in docs/TASKS.md owns the full
set (with translations) and may move them.
"""

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from vshms.core.clock import INDIA


def inr(value: Decimal | int | str | None, places: int = 2) -> str:
    """Format an amount with lakh/crore grouping: 123456.5 -> '1,23,456.50'. No currency sign."""
    if value is None or value == "":
        return ""
    amount = Decimal(value)
    sign = "-" if amount < 0 else ""
    quantum = Decimal(1).scaleb(-places)
    whole, _, fraction = f"{abs(amount).quantize(quantum, rounding=ROUND_HALF_UP):f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    grouped = ",".join([*groups, tail])
    return f"{sign}{grouped}.{fraction}" if places else f"{sign}{grouped}"


def rupees(value: Decimal | int | str | None, places: int = 2) -> str:
    """An amount in rupees with lakh/crore grouping: 123456 -> '₹1,23,456.00'; a negative amount
    puts the sign first: '-₹1,200.00'."""
    text = inr(value, places)
    if not text:
        return ""
    return f"-₹{text[1:]}" if text.startswith("-") else f"₹{text}"


def dmy(value: date | datetime | None) -> str:
    """DD-MM-YYYY, the date format used on every screen and printout."""
    return "" if value is None else value.strftime("%d-%m-%Y")


def hm(value: datetime | None) -> str:
    """Time of day as 12-hour 'h:mm AM'."""
    return "" if value is None else value.strftime("%I:%M %p").lstrip("0")


def ist(value: datetime | None) -> datetime | None:
    """A stored moment (UTC, with or without its zone) in Indian time, for showing."""
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(INDIA)


def financial_year(value: date | datetime) -> str:
    """Indian financial year (April to March) as 'YY-YY': 3 Dec 2026 -> '26-27'."""
    start = value.year if value.month >= 4 else value.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def financial_year_bounds(value: date | datetime) -> tuple[date, date]:
    """First and last day of the financial year (1 April to 31 March) that contains ``value``."""
    start_year = value.year if value.month >= 4 else value.year - 1
    return date(start_year, 4, 1), date(start_year + 1, 3, 31)


def invoice_number(prefix: str, value: date | datetime, sequence: int) -> str:
    """Per-device invoice number that resets each financial year: 'R1/26-27/00124'."""
    return f"{prefix}/{financial_year(value)}/{sequence:05d}"
