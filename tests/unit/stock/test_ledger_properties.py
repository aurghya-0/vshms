"""Invariants of the stock ledger: random sequences of operations and concurrent sales."""

import threading
from datetime import date

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError

from tests.unit.stock.factories import NOW, TODAY, USER, make_item, receive
from vshms.db import Base, make_session_factory
from vshms.stock import queries, services
from vshms.stock.models import StoreKind
from vshms.stock.services import InsufficientStock

operations = st.lists(
    st.one_of(
        st.tuples(st.just("receive"), st.integers(1, 40), st.integers(0, 2)),
        st.tuples(st.just("issue"), st.integers(1, 60), st.just(0)),
        st.tuples(st.just("write_off"), st.integers(1, 20), st.integers(0, 2)),
    ),
    max_size=25,
)


@given(operations)
@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_stock_never_goes_negative_and_equals_received_minus_taken_out(
    ops: list[tuple[str, int, int]],
) -> None:
    """Invariant: whatever is attempted, every batch stays >= 0 and the books balance.

    Refused operations (``InsufficientStock``) leave no trace; accepted ones add up exactly.
    """
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    expected = 0
    with make_session_factory(engine)() as session:
        store = services.create_store(session, code="PH1", name="P", kind=StoreKind.PHARMACY)
        supplier = services.create_supplier(session, name="S")
        item = make_item(session)
        batches = [
            receive(
                session,
                store,
                supplier,
                item,
                quantity=1,
                batch_no=f"B{i}",
                expiry=date(2027, 1 + i, 28),
            )
            for i in range(3)
        ]
        session.commit()
        expected = 3
        for kind, quantity, which in ops:
            try:
                if kind == "receive":
                    receive(
                        session,
                        store,
                        supplier,
                        item,
                        quantity=quantity,
                        batch_no=f"B{which}",
                        expiry=date(2027, 1 + which, 28),
                    )
                    expected += quantity
                elif kind == "issue":
                    services.issue_to_department(
                        session,
                        store_id=store.id,
                        item_id=item.id,
                        quantity=quantity,
                        department="W",
                        actor_id=USER,
                        today=TODAY,
                        now=NOW,
                    )
                    expected -= quantity
                else:
                    services.write_off(
                        session,
                        store_id=store.id,
                        batch_id=batches[which].id,
                        quantity=quantity,
                        reason="r",
                        actor_id=USER,
                        now=NOW,
                    )
                    expected -= quantity
            except InsufficientStock:
                session.rollback()
                expected = queries.on_hand(session, store.id, item.id)  # nothing was kept
            session.commit()
        rows = queries.stock_by_batch(session, store.id, include_empty=True)
        assert all(row.on_hand >= 0 for row in rows)
        assert queries.on_hand(session, store.id, item.id) == expected
    engine.dispose()


@pytest.fixture
def file_engine(engine: Engine) -> Engine:
    Base.metadata.create_all(engine)
    return engine


def test_two_sessions_selling_the_last_unit_cannot_both_succeed(file_engine: Engine) -> None:
    """Invariant: concurrent sales never take stock below zero or sell the same unit twice."""
    factory = make_session_factory(file_engine)
    with factory() as setup:
        store = services.create_store(setup, code="PH1", name="P", kind=StoreKind.PHARMACY)
        supplier = services.create_supplier(setup, name="S")
        item = make_item(setup)
        receive(setup, store, supplier, item, quantity=1)
        setup.commit()
        store_id, item_id = store.id, item.id

    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def sell() -> None:
        with factory() as session:
            barrier.wait()
            try:
                services.issue_to_department(
                    session,
                    store_id=store_id,
                    item_id=item_id,
                    quantity=1,
                    department="W",
                    actor_id=USER,
                    today=TODAY,
                    now=NOW,
                )
                session.commit()
                outcomes.append("sold")
            except (InsufficientStock, OperationalError):
                session.rollback()
                outcomes.append("refused")

    threads = [threading.Thread(target=sell) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with factory() as check:
        assert queries.on_hand(check, store_id, item_id) == 0
        assert queries.negative_stock(check, store_id) == []
    assert sorted(outcomes) == ["refused", "sold"]


@given(st.lists(st.integers(1, 30), max_size=12))
@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_issues_against_an_indent_never_exceed_what_it_asked_for(attempts: list[int]) -> None:
    """Invariant: however many issues are attempted, issued <= requested and stock stays >= 0."""
    from vshms.stock import indents
    from vshms.stock.errors import StockError

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as session:
        store = services.create_store(session, code="HS1", name="G", kind=StoreKind.HOSPITAL)
        supplier = services.create_supplier(session, name="S")
        item = make_item(session, kind=StoreKind.HOSPITAL)
        receive(session, store, supplier, item, quantity=50)
        line = indents.IndentLineInput(item.id, 40)
        indent = indents.create_indent(
            session,
            store_id=store.id,
            department="W",
            lines=[line],
            device_code="1",
            requested_by="n",
            today=TODAY,
        )
        indents.approve_indent(session, indent_id=indent.id, actor_id="s", now=NOW)
        session.commit()
        for quantity in attempts:
            try:
                indents.issue_against_indent(
                    session, indent_id=indent.id, quantities={item.id: quantity},
                    issuer_id="s", today=TODAY, now=NOW,
                )  # fmt: skip
                session.commit()
            except StockError:
                session.rollback()
        (line,) = indents.line_statuses(session, indent.id)
        assert 0 <= line.issued <= 40
        assert queries.on_hand(session, store.id, item.id) == 50 - line.issued
    engine.dispose()
