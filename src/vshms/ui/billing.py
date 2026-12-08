"""Billing maths for an OPD bill. Pure functions over Decimal; no web or database code."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from vshms.opd.reception import BillLine, Reception

MAX_QTY = 99
PAYMENT_MODES: tuple[str, ...] = ("Cash", "UPI", "Card")
TWO_PLACES = Decimal("0.01")


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    discount: Decimal
    net: Decimal


def parse_money(raw: str, default: Decimal = Decimal(0)) -> Decimal:
    """Parse an amount typed by a person ('1,250.5'). Blank gives the default; junk raises."""
    cleaned = raw.replace(",", "").replace("₹", "").strip()
    if not cleaned:
        return default
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise ValueError(f"Not an amount: {raw!r}") from error
    if not value.is_finite():
        raise ValueError(f"Not an amount: {raw!r}")
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def build_lines(
    store: Reception, items: list[tuple[str, int]], free: frozenset[str] = frozenset()
) -> list[BillLine]:
    """Turn (service id, quantity) pairs into priced lines; repeats merge, unknowns drop.
    Services in ``free`` are charged at nothing (a free revisit's consultation)."""
    merged: dict[str, int] = {}
    for service_id, qty in items:
        merged[service_id] = min(MAX_QTY, merged.get(service_id, 0) + max(qty, 0))
    lines: list[BillLine] = []
    for service_id, qty in merged.items():
        service = store.service(service_id)
        if service is None or qty < 1:
            continue
        rate = Decimal(0) if service_id in free else service.rate
        lines.append(
            BillLine(
                service_id=service.service_id,
                name=service.name,
                department=service.department,
                qty=qty,
                rate=rate,
                amount=(rate * qty).quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
                free=service_id in free,
            )
        )
    return lines


def totals(lines: list[BillLine], discount: Decimal) -> Totals:
    """Subtotal, discount (never more than the subtotal, never negative) and net amount."""
    subtotal = sum((line.amount for line in lines), Decimal(0))
    applied = min(max(discount, Decimal(0)), subtotal)
    return Totals(subtotal=subtotal, discount=applied, net=subtotal - applied)
