"""The tariff card (synthetic data only)."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.tariff.conftest import NOW, ids, rupees
from vshms.core.audit import AuditEvent
from vshms.tariff import card as tariff
from vshms.tariff.models import Unit


def test_the_usual_card_has_rooms_and_particulars_but_no_rates(session: Session) -> None:
    tariff.start_from_usual(session, actor_id="a", now=NOW)

    current = tariff.card(session)
    assert [r.name for r in current.rooms] == ["General", "Semi-private", "Deluxe", "ICU"]
    assert [r.icu for r in current.rooms] == [False, False, False, True]
    assert current.room_charges[0].name == "Admission charges"
    assert current.room_charges[0].unit == Unit.STAY
    assert [c.name for c in current.room_charges if c.room_rent] == ["Bed charges"]
    assert "ECG" in [c.name for c in current.extras]
    assert current.rates == {} and all(c.rate_paise is None for c in current.extras)


def test_the_usual_card_is_only_for_an_empty_card(session: Session) -> None:
    tariff.start_from_usual(session, actor_id="a", now=NOW)

    with pytest.raises(tariff.TariffError, match="already has entries"):
        tariff.start_from_usual(session, actor_id="a", now=NOW)


def test_saving_rates_stores_them_and_is_audited(session: Session, card: tariff.Card) -> None:
    named = ids(card)

    assert card.rate(named["Bed charges"], named["General"]) == rupees(1000)
    assert card.rate(named["Consultation"], named["General"]) is None
    assert next(c for c in card.extras if c.name == "ECG").rate_paise == rupees(250)
    events = session.scalars(select(AuditEvent.action)).all()
    assert "tariff.rates_changed" in events


def test_changing_a_rate_and_clearing_another(session: Session, card: tariff.Card) -> None:
    named = ids(card)
    bed, general = named["Bed charges"], named["General"]

    changed = tariff.save(
        session,
        tariff.Changes({(bed, general): rupees(1200), (named["Nursing charges"], general): None},
                       {named["ECG"]: None}, frozenset()),
        actor_id="a", now=NOW,
    )  # fmt: skip

    after = tariff.card(session)
    assert changed == 3
    assert after.rate(bed, general) == rupees(1200)
    assert after.rate(named["Nursing charges"], general) is None
    assert next(c for c in after.extras if c.name == "ECG").rate_paise is None


def test_switching_off_hides_a_room_and_a_charge_but_keeps_them(
    session: Session, card: tariff.Card
) -> None:
    named = ids(card)

    tariff.save(session, tariff.Changes({}, {}, frozenset({named["Deluxe"], named["ECG"]})),
                actor_id="a", now=NOW)  # fmt: skip

    shown = tariff.card(session)
    kept = tariff.card(session, include_off=True)
    assert "Deluxe" not in [r.name for r in shown.rooms]
    assert "ECG" not in [c.name for c in shown.extras]
    assert "Deluxe" in [r.name for r in kept.rooms] and "ECG" in [c.name for c in kept.extras]


def test_a_rate_beyond_a_crore_is_refused(session: Session, card: tariff.Card) -> None:
    named = ids(card)

    with pytest.raises(tariff.TariffError, match="between"):
        tariff.save(session, tariff.Changes({}, {named["ECG"]: rupees(20_000_000)}, frozenset()),
                    actor_id="a", now=NOW)  # fmt: skip


@pytest.mark.parametrize(
    ("name", "unit", "per_room", "problem"),
    [("", "use", False, "Type a name"), ("ECG", "use", False, "already on the card"),
     ("Dressing", "stay", False, "belongs with the room charges"),
     ("Dressing", "week", False, "how it is charged")],
)  # fmt: skip
def test_adding_a_charge_explains_problems(
    session: Session, card: tariff.Card, name: str, unit: str, per_room: bool, problem: str
) -> None:
    with pytest.raises(tariff.TariffError, match=problem):
        tariff.add_charge(session, name=name, unit=unit, per_room=per_room, actor_id="a", now=NOW)


def test_adding_a_room_and_a_charge(session: Session, card: tariff.Card) -> None:
    tariff.add_room(session, name="  Private  room ", icu=False, actor_id="a", now=NOW)
    tariff.add_charge(session, name="Dressing", unit="use", per_room=False, actor_id="a", now=NOW)

    after = tariff.card(session)
    assert after.rooms[-1].name == "Private room"
    assert after.extras[-1].name == "Dressing"
    with pytest.raises(tariff.TariffError, match="already a room"):
        tariff.add_room(session, name="general", icu=False, actor_id="a", now=NOW)


CARD_CSV = """Particular,Charged,General,Semi-private,ICU,Rate
Admission charges,once a stay,300,300,300,
Bed charges,per day,"1,200",2000,4500/-,
Monitor charges,per day,,,,650
Dressing,each time,,,,150
"""


def test_importing_a_card_adds_rooms_and_particulars_with_their_rates(session: Session) -> None:
    named = tariff.import_csv(session, CARD_CSV.encode(), actor_id="a", now=NOW)

    current = tariff.card(session)
    rooms = {r.name: r for r in current.rooms}
    charges = {c.name: c for c in [*current.room_charges, *current.extras]}
    assert named == 4
    assert list(rooms) == ["General", "Semi-private", "ICU"] and rooms["ICU"].icu
    assert current.rate(charges["Bed charges"].id, rooms["General"].id) == rupees(1200)
    assert current.rate(charges["Bed charges"].id, rooms["ICU"].id) == rupees(4500)
    assert charges["Bed charges"].room_rent and charges["Admission charges"].unit == Unit.STAY
    assert not charges["Dressing"].per_room and charges["Dressing"].rate_paise == rupees(150)


def test_importing_onto_the_usual_card_fills_its_rates(session: Session) -> None:
    tariff.start_from_usual(session, actor_id="a", now=NOW)

    tariff.import_csv(session, b"Particular,Charged,General,Rate\nECG,each time,,300\n"
                      b"Bed charges,per day,900,\n", actor_id="a", now=NOW)  # fmt: skip

    current = tariff.card(session)
    named = ids(current)
    assert len(current.rooms) == 4  # General was already there
    assert current.rate(named["Bed charges"], named["General"]) == rupees(900)
    assert next(c for c in current.extras if c.name == "ECG").rate_paise == rupees(300)


@pytest.mark.parametrize(
    ("text", "problem"),
    [("Name,Rate\nECG,300\n", "first two columns"),
     ("Particular,Charged,Rate\nECG,weekly,300\n", "Line 2: charged 'weekly'"),
     ("Particular,Charged,Rate\nECG,each time,three\n", r"Line 2 \(ECG\): 'three'"),
     ("Particular,Charged,Rate\n", "no particulars")],
)  # fmt: skip
def test_a_file_that_cannot_be_read_is_explained(session: Session, text: str, problem: str) -> None:
    with pytest.raises(tariff.TariffError, match=problem):
        tariff.import_csv(session, text.encode(), actor_id="a", now=NOW)
