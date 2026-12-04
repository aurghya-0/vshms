from decimal import Decimal

import pytest

from vshms.opd.reception import Reception
from vshms.ui import billing


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1,250.5", "1250.50"), ("₹ 99", "99.00"), ("0.005", "0.01"), ("  7 ", "7.00")],
)
def test_parse_money_reads_what_a_person_types(raw: str, expected: str) -> None:
    assert billing.parse_money(raw) == Decimal(expected)


def test_parse_money_blank_uses_the_default() -> None:
    assert billing.parse_money("", default=Decimal("500")) == Decimal("500")


@pytest.mark.parametrize("raw", ["abc", "12.3.4", "NaN", "Infinity"])
def test_parse_money_rejects_junk(raw: str) -> None:
    with pytest.raises(ValueError, match="Not an amount"):
        billing.parse_money(raw)


def test_build_lines_prices_from_the_rate_list(store: Reception) -> None:
    lines = billing.build_lines(store, [("consult", 1), ("cbc", 2)])

    assert [(line.name, line.qty, line.amount) for line in lines] == [
        ("OPD consultation", 1, Decimal("500.00")),
        ("Complete blood count (CBC)", 2, Decimal("600.00")),
    ]


def test_build_lines_merges_repeated_services(store: Reception) -> None:
    lines = billing.build_lines(store, [("cbc", 1), ("cbc", 2)])

    assert len(lines) == 1
    assert lines[0].qty == 3


def test_build_lines_drops_unknown_services_and_zero_quantities(store: Reception) -> None:
    assert billing.build_lines(store, [("no-such", 1), ("cbc", 0), ("ecg", -4)]) == []


def test_build_lines_caps_quantity(store: Reception) -> None:
    lines = billing.build_lines(store, [("rbs", 5000)])

    assert lines[0].qty == billing.MAX_QTY


def test_totals_use_exact_decimals(store: Reception) -> None:
    lines = billing.build_lines(store, [("consult", 1), ("cbc", 1), ("dressing", 1)])

    sums = billing.totals(lines, Decimal("0"))

    assert (sums.subtotal, sums.discount, sums.net) == (
        Decimal("950.00"),
        Decimal("0"),
        Decimal("950.00"),
    )


def test_discount_never_exceeds_the_subtotal(store: Reception) -> None:
    lines = billing.build_lines(store, [("cbc", 1)])

    assert billing.totals(lines, Decimal("5000")).net == Decimal("0.00")


def test_negative_discount_is_ignored(store: Reception) -> None:
    lines = billing.build_lines(store, [("cbc", 1)])

    sums = billing.totals(lines, Decimal("-50"))

    assert sums.discount == Decimal("0")
    assert sums.net == Decimal("300.00")
