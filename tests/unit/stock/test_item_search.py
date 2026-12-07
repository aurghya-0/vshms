"""Finding the hospital's own medicines by name, composition or code: every typed word must
appear somewhere, in any order, so a composition lists all its brands (the alternatives)."""

from sqlalchemy.orm import Session

from vshms.stock import services
from vshms.stock.models import StoreKind


def add(session: Session, code: str, name: str, composition: str) -> None:
    services.create_item(
        session, code=code, name=name, store_kind=StoreKind.PHARMACY, unit="tablet",
        generic_name=composition, pack_size=10,
    )  # fmt: skip


def found(session: Session, text: str) -> list[str]:
    return [i.name for i in services.search_items(session, text=text)]


def test_a_composition_finds_every_brand_of_it(session: Session) -> None:
    add(session, "M1", "Testolo 650", "Paracetamol (650mg)")
    add(session, "M2", "Tcalpol 650", "Paracetamol (650mg)")
    add(session, "M3", "Tazee 500", "Azithromycin (500mg)")

    assert found(session, "paracetamol") == ["Tcalpol 650", "Testolo 650"]


def test_the_words_of_a_combination_can_be_typed_in_any_order(session: Session) -> None:
    add(session, "M1", "Telmitest AM", "Telmisartan (40mg) + Amlodipine (5mg)")
    add(session, "M2", "Amlotest 5", "Amlodipine (5mg)")

    assert found(session, "amlodipine telmisartan") == ["Telmitest AM"]
    assert found(session, "AMLODIPINE 5mg") == ["Amlotest 5", "Telmitest AM"]


def test_a_word_can_match_the_name_and_another_the_composition(session: Session) -> None:
    add(session, "M1", "Testolo 650", "Paracetamol (650mg)")
    add(session, "M2", "Testolo 500", "Paracetamol (500mg)")

    assert found(session, "testolo 650mg") == ["Testolo 650"]


def test_like_wildcards_typed_are_treated_as_spaces(session: Session) -> None:
    add(session, "M1", "Testolo 650", "Paracetamol (650mg)")

    assert found(session, "%") == []
    assert found(session, "test_olo") == ["Testolo 650"]


def test_a_scanned_barcode_still_finds_its_medicine(session: Session) -> None:
    item = services.create_item(
        session, code="M1", name="Testolo 650", store_kind=StoreKind.PHARMACY, unit="tablet",
        generic_name="Paracetamol (650mg)", barcode="8901234567890",
    )  # fmt: skip

    assert services.search_items(session, text="8901234567890") == [item]


def test_matching_in_memory_follows_the_same_rule() -> None:
    assert services.matches_words(
        "amlodipine telmisartan", "Telmitest AM", "Telmisartan + Amlodipine"
    )
    assert not services.matches_words("amlodipine 10", "Amlotest 5", "Amlodipine (5mg)")
    assert services.matches_words("   ", "anything")
