from datetime import date, timedelta

import pytest
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, TODAY, USER, make_item, receive
from vshms.stock import queries, services
from vshms.stock.models import Store, StoreKind, Supplier


def test_unit_price_is_exact_from_the_pack_mrp_and_rounds_half_up() -> None:
    assert queries.unit_price_paise(3000, 10, 3) == 900  # 30.00 a strip of 10: 3 tablets = 9.00
    assert queries.unit_price_paise(1000, 3, 1) == 333  # 333.33 rounds down
    assert queries.unit_price_paise(1000, 3, 2) == 667  # 666.67 rounds up
    assert queries.unit_price_paise(5, 2, 1) == 3  # 2.5 paise rounds half up


def test_stock_by_batch_lists_earliest_expiry_first_and_hides_empty_batches(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    late = receive(session, pharmacy, supplier, item, quantity=5, batch_no="LATE",
                   expiry=date(2028, 1, 1))  # fmt: skip
    soon = receive(session, pharmacy, supplier, item, quantity=5, batch_no="SOON",
                   expiry=date(2027, 1, 1))  # fmt: skip
    services.write_off(session, store_id=pharmacy.id, batch_id=soon.id, quantity=5, reason="r",
                       actor_id=USER, now=NOW)  # fmt: skip

    assert [b.batch_no for b in queries.stock_by_batch(session, pharmacy.id)] == ["LATE"]
    everything = queries.stock_by_batch(session, pharmacy.id, include_empty=True)
    assert [(b.batch_no, b.on_hand) for b in everything] == [("SOON", 0), ("LATE", 5)]
    assert queries.stock_by_batch(session, pharmacy.id, item.id)[0].batch_id == late.id


def test_stock_is_kept_per_store(session: Session, pharmacy: Store, supplier: Supplier) -> None:
    other = services.create_store(session, code="PH2", name="Second", kind=StoreKind.PHARMACY)
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=7)

    assert queries.on_hand(session, pharmacy.id) == 7
    assert queries.on_hand(session, other.id) == 0


@pytest.mark.parametrize(
    ("expiry_offset_days", "listed"),
    [(-1, False), (0, True), (89, True), (90, True), (91, False)],
)
def test_near_expiry_window_includes_today_and_the_last_day_but_not_expired_stock(
    session: Session, pharmacy: Store, supplier: Supplier, expiry_offset_days: int, listed: bool
) -> None:
    item = make_item(session)
    expiry = TODAY + timedelta(days=expiry_offset_days)
    # receive on a day that keeps the batch valid at receipt, then look from TODAY
    receive(session, pharmacy, supplier, item, quantity=5, expiry=expiry,
            today=min(TODAY, expiry))  # fmt: skip

    near = queries.near_expiry(session, pharmacy.id, today=TODAY, within_days=90)

    assert bool(near) is listed


def test_expired_lists_stock_past_its_last_day_of_use(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=5, expiry=date(2026, 12, 4))

    assert queries.expired(session, pharmacy.id, today=date(2026, 12, 4)) == []
    assert [b.on_hand for b in queries.expired(session, pharmacy.id, today=date(2026, 12, 5))] == [
        5
    ]


def test_reorder_report_lists_items_at_or_under_their_level_biggest_gap_first(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    low = make_item(session, "LOW", reorder_level=50)
    exact = make_item(session, "EXACT", reorder_level=20)
    fine = make_item(session, "FINE", reorder_level=10)
    make_item(session, "NEVER", reorder_level=30)  # never received: nothing on hand
    make_item(session, "NOLEVEL", reorder_level=0)  # no level set: never reported
    receive(session, pharmacy, supplier, low, quantity=10, batch_no="L1")
    receive(session, pharmacy, supplier, exact, quantity=20, batch_no="E1")
    receive(session, pharmacy, supplier, fine, quantity=11, batch_no="F1")

    report = queries.reorder_report(session, pharmacy.id, today=TODAY)

    assert [(r.item_name, r.on_hand, r.shortfall) for r in report] == [
        ("Item LOW", 10, 40),
        ("Item NEVER", 0, 30),
        ("Item EXACT", 20, 0),
    ]


def test_expired_stock_does_not_count_towards_the_reorder_level(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, "ORS", reorder_level=10)
    receive(session, pharmacy, supplier, item, quantity=100, expiry=date(2026, 12, 5))

    assert queries.reorder_report(session, pharmacy.id, today=date(2026, 12, 5)) == []
    assert [
        r.on_hand for r in queries.reorder_report(session, pharmacy.id, today=date(2026, 12, 6))
    ] == [0]


def test_stock_value_is_at_purchase_rate_and_can_skip_expired_batches(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session, pack_size=10)
    receive(session, pharmacy, supplier, item, quantity=25, batch_no="A", rate_paise=2000)
    receive(session, pharmacy, supplier, item, quantity=10, batch_no="B", rate_paise=3000,
            expiry=date(2026, 12, 5))  # fmt: skip

    assert queries.stock_value_paise(session, pharmacy.id) == 5000 + 3000  # 2.5*20.00 + 1*30.00
    assert queries.stock_value_paise(session, pharmacy.id, today=date(2026, 12, 6)) == 5000


def test_negative_stock_report_is_empty_when_all_is_well(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    receive(session, pharmacy, supplier, make_item(session), quantity=5)

    assert queries.negative_stock(session, pharmacy.id) == []


def test_movement_history_reads_as_a_stock_card_newest_first_and_can_filter(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    from datetime import UTC, datetime

    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=10)
    services.write_off(session, store_id=pharmacy.id, batch_id=batch.id, quantity=1, reason="r",
                       actor_id=USER, now=datetime(2026, 12, 4, 12, 0, tzinfo=UTC))  # fmt: skip
    other = make_item(session, "OTHER")
    receive(session, pharmacy, supplier, other, quantity=3, batch_no="O1")

    card = queries.movement_history(session, pharmacy.id, item_id=item.id, batch_id=batch.id)

    assert [m.quantity for m in card] == [-1, 10]
    assert len(queries.movement_history(session, pharmacy.id)) == 3
    assert len(queries.movement_history(session, pharmacy.id, limit=1)) == 1


def test_the_lookup_shows_the_batch_a_sale_takes_next_with_its_expiry_and_mrp(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=5, batch_no="LATE",
            expiry=date(2028, 1, 1), mrp_paise=4000)  # fmt: skip
    soon = receive(session, pharmacy, supplier, item, quantity=5, batch_no="SOON",
                   expiry=date(2027, 1, 1), mrp_paise=3500)  # fmt: skip

    before = queries.next_batch_by_item(session, pharmacy.id, [item.id], today=TODAY)
    services.write_off(session, store_id=pharmacy.id, batch_id=soon.id, quantity=5, reason="r",
                       actor_id=USER, now=NOW)  # fmt: skip
    after = queries.next_batch_by_item(session, pharmacy.id, [item.id], today=TODAY)

    assert before[item.id] == queries.NextBatch("SOON", date(2027, 1, 1), 3500)
    assert after[item.id] == queries.NextBatch("LATE", date(2028, 1, 1), 4000)


def test_the_lookup_skips_expired_batches_and_items_with_nothing_usable(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    expired = make_item(session, "OLDSYR")
    none_at_all = make_item(session, "NEVER")
    receive(session, pharmacy, supplier, expired, quantity=5, batch_no="OLD",
            expiry=TODAY - timedelta(days=1), today=TODAY - timedelta(days=30))  # fmt: skip

    found = queries.next_batch_by_item(
        session, pharmacy.id, [expired.id, none_at_all.id], today=TODAY
    )

    assert found == {}
    assert queries.next_batch_by_item(session, pharmacy.id, [], today=TODAY) == {}
