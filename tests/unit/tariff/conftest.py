"""A tariff card with synthetic rates (not any real hospital's)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from vshms.tariff import card as tariff

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


def rupees(amount: int) -> int:
    return amount * 100


@pytest.fixture
def card(session: Session) -> tariff.Card:
    """The usual card, General at ₹1,000 a day bed, ₹200 admission, ₹300 nursing; ICU and
    Deluxe at ₹6,000 bed; consultation left blank; O2 at ₹700 a day, ECG ₹250."""
    tariff.start_from_usual(session, actor_id="a", now=NOW)
    current = tariff.card(session)
    rooms = {r.name: r.id for r in current.rooms}
    charges = {c.name: c.id for c in [*current.room_charges, *current.extras]}
    rates = {
        (charges["Admission charges"], rooms["General"]): rupees(200),
        (charges["Bed charges"], rooms["General"]): rupees(1000),
        (charges["Nursing charges"], rooms["General"]): rupees(300),
        (charges["Bed charges"], rooms["Deluxe"]): rupees(6000),
        (charges["Bed charges"], rooms["ICU"]): rupees(6000),
    }
    extras = {charges["O2 charges"]: rupees(700), charges["ECG"]: rupees(250)}
    tariff.save(session, tariff.Changes(rates, extras, frozenset()), actor_id="a", now=NOW)
    session.flush()
    return tariff.card(session)


def ids(current: tariff.Card) -> dict[str, str]:
    return {x.name: x.id for x in [*current.rooms, *current.room_charges, *current.extras]}
