from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, TODAY, USER, make_item, receive
from vshms.core.append_only import AppendOnlyError
from vshms.stock import indents, queries, services
from vshms.stock.errors import InsufficientStock, StockError
from vshms.stock.indents import IndentLineInput, IndentStatus
from vshms.stock.models import Indent, MovementKind, StockMovement, Store, StoreKind, Supplier


def _indent(session: Session, store: Store, *lines: IndentLineInput, department: str = "Ward 2"):  # type: ignore[no-untyped-def]
    return indents.create_indent(
        session, store_id=store.id, department=department, lines=list(lines), device_code="1",
        requested_by="nurse-1", today=TODAY,
    )  # fmt: skip


def _approved(session: Session, store: Store, *lines: IndentLineInput):  # type: ignore[no-untyped-def]
    indent = _indent(session, store, *lines)
    indents.approve_indent(session, indent_id=indent.id, actor_id="storekeeper", now=NOW)
    return indent


def _issue(session: Session, indent: Indent, item_id: str, quantity: int):  # type: ignore[no-untyped-def]
    return indents.issue_against_indent(
        session, indent_id=indent.id, quantities={item_id: quantity}, issuer_id="storekeeper",
        today=TODAY, now=NOW,
    )  # fmt: skip


@pytest.fixture
def stocked(session: Session, hospital_store: Store, supplier: Supplier):  # type: ignore[no-untyped-def]
    item = make_item(session, "GLOVE", kind=StoreKind.HOSPITAL)
    receive(session, hospital_store, supplier, item, quantity=100)
    return item


def test_an_indent_gets_a_number_and_waits_for_approval(
    session: Session, hospital_store: Store, stocked
) -> None:  # type: ignore[no-untyped-def]
    indent = _indent(session, hospital_store, IndentLineInput(stocked.id, 40))

    assert indent.number == "I1/26-27/00001"
    assert indent.department == "Ward 2"
    assert indents.indent_status(session, indent.id) is IndentStatus.PENDING_APPROVAL
    with pytest.raises(StockError, match="nothing can be issued"):
        _issue(session, indent, stocked.id, 1)


@pytest.mark.parametrize(
    ("department", "lines", "message"),
    [
        (" ", [("A", 1)], "department"),
        ("Ward 2", [], "at least one item"),
        ("Ward 2", [("A", 1), ("A", 2)], "once"),
        ("Ward 2", [("A", 0)], "positive"),
        ("Ward 2", [("nope", 1)], "Unknown or inactive item"),
    ],
)
def test_a_bad_indent_is_refused(
    session: Session,
    hospital_store: Store,
    stocked,
    department,
    lines,
    message,  # type: ignore[no-untyped-def]
) -> None:
    built = [IndentLineInput(stocked.id if i == "A" else i, q) for i, q in lines]

    with pytest.raises(StockError, match=message):
        _indent(session, hospital_store, *built, department=department)


def test_an_indent_must_be_for_an_active_store_and_items_of_that_kind(
    session: Session, hospital_store: Store, pharmacy: Store, stocked
) -> None:  # type: ignore[no-untyped-def]
    medicine = make_item(session, "MED")

    with pytest.raises(StockError, match="not stocked"):
        _indent(session, hospital_store, IndentLineInput(medicine.id, 1))
    with pytest.raises(StockError, match="inactive store"):
        indents.create_indent(
            session, store_id="x", department="W", lines=[IndentLineInput(stocked.id, 1)],
            device_code="1", requested_by="n", today=TODAY,
        )  # fmt: skip


def test_issuing_against_an_indent_draws_fefo_and_tracks_part_then_full_issue(
    session: Session, hospital_store: Store, stocked, supplier: Supplier
) -> None:  # type: ignore[no-untyped-def]
    receive(session, hospital_store, supplier, stocked, quantity=10, batch_no="SOON",
            expiry=date(2027, 1, 31))  # fmt: skip
    indent = _approved(session, hospital_store, IndentLineInput(stocked.id, 40))

    first = _issue(session, indent, stocked.id, 15)

    assert [(a.batch_no, a.quantity) for a in first[stocked.id]] == [("SOON", 10), ("B1", 5)]
    assert indents.indent_status(session, indent.id) is IndentStatus.PART_ISSUED
    (line,) = indents.line_statuses(session, indent.id)
    assert (line.requested, line.issued, line.pending) == (40, 15, 25)
    _issue(session, indent, stocked.id, 25)
    assert indents.indent_status(session, indent.id) is IndentStatus.ISSUED
    assert queries.on_hand(session, hospital_store.id, stocked.id) == 70
    movement = session.scalars(
        select(StockMovement).where(StockMovement.kind == MovementKind.ISSUE)
    ).first()
    assert movement is not None
    assert "Indent I1/26-27/00001 to Ward 2" in movement.reason


def test_issuing_more_than_the_indent_needs_or_an_unlisted_item_is_refused(
    session: Session, hospital_store: Store, stocked
) -> None:  # type: ignore[no-untyped-def]
    other = make_item(session, "MASK", kind=StoreKind.HOSPITAL)
    indent = _approved(session, hospital_store, IndentLineInput(stocked.id, 10))

    with pytest.raises(StockError, match="Only 10 still needed"):
        _issue(session, indent, stocked.id, 11)
    with pytest.raises(StockError, match="not on the indent"):
        _issue(session, indent, other.id, 1)
    with pytest.raises(StockError, match="positive"):
        _issue(session, indent, stocked.id, 0)
    with pytest.raises(StockError, match="Nothing to issue"):
        indents.issue_against_indent(
            session, indent_id=indent.id, quantities={}, issuer_id="s", today=TODAY, now=NOW
        )
    with pytest.raises(StockError, match="Unknown indent"):
        indents.issue_against_indent(
            session, indent_id="x", quantities={"a": 1}, issuer_id="s", today=TODAY, now=NOW
        )


def test_when_the_store_cannot_cover_a_line_nothing_is_issued_after_rollback(
    session: Session, hospital_store: Store, supplier: Supplier
) -> None:
    plenty = make_item(session, "PLENTY", kind=StoreKind.HOSPITAL)
    scarce = make_item(session, "SCARCE", kind=StoreKind.HOSPITAL)
    receive(session, hospital_store, supplier, plenty, quantity=50, batch_no="P")
    receive(session, hospital_store, supplier, scarce, quantity=2, batch_no="S")
    indent = _approved(
        session, hospital_store, IndentLineInput(plenty.id, 10), IndentLineInput(scarce.id, 5)
    )
    session.commit()

    with pytest.raises(InsufficientStock):
        indents.issue_against_indent(
            session, indent_id=indent.id, quantities={plenty.id: 10, scarce.id: 5},
            issuer_id="s", today=TODAY, now=NOW,
        )  # fmt: skip
    session.rollback()

    assert queries.on_hand(session, hospital_store.id, plenty.id) == 50
    assert indents.indent_status(session, indent.id) is IndentStatus.APPROVED


def test_voiding_an_issue_puts_the_quantity_back_on_the_indent(
    session: Session, hospital_store: Store, stocked
) -> None:  # type: ignore[no-untyped-def]
    indent = _approved(session, hospital_store, IndentLineInput(stocked.id, 10))
    allocation = _issue(session, indent, stocked.id, 10)[stocked.id][0]
    assert indents.indent_status(session, indent.id) is IndentStatus.ISSUED

    services.void_movement(
        session, movement_id=allocation.movement_id, reason="wrong ward", actor_id=USER, now=NOW
    )

    (line,) = indents.line_statuses(session, indent.id)
    assert (line.issued, line.pending) == (0, 10)
    assert indents.indent_status(session, indent.id) is IndentStatus.APPROVED
    assert queries.on_hand(session, hospital_store.id, stocked.id) == 100


def test_reject_needs_a_reason_and_only_applies_to_a_waiting_indent(
    session: Session, hospital_store: Store, stocked
) -> None:  # type: ignore[no-untyped-def]
    indent = _indent(session, hospital_store, IndentLineInput(stocked.id, 10))
    args = {"indent_id": indent.id, "actor_id": "storekeeper", "now": NOW}

    with pytest.raises(StockError, match="reason"):
        indents.reject_indent(session, reason=" ", **args)
    indents.reject_indent(session, reason="not in the budget this month", **args)

    assert indents.indent_status(session, indent.id) is IndentStatus.REJECTED
    with pytest.raises(StockError, match="waiting for approval"):
        indents.approve_indent(session, **args)
    with pytest.raises(StockError, match="waiting for approval"):
        indents.reject_indent(session, reason="again", **args)
    with pytest.raises(StockError, match="rejected"):
        _issue(session, indent, stocked.id, 1)


def test_cancel_before_issue_and_close_after_part_issue(
    session: Session, hospital_store: Store, stocked
) -> None:  # type: ignore[no-untyped-def]
    cancelled = _indent(session, hospital_store, IndentLineInput(stocked.id, 10))
    part = _approved(session, hospital_store, IndentLineInput(stocked.id, 10))
    with pytest.raises(StockError, match="part-issued"):
        indents.close_indent(session, indent_id=part.id, reason="r", actor_id=USER, now=NOW)

    with pytest.raises(StockError, match="reason"):
        indents.cancel_indent(session, indent_id=cancelled.id, reason="", actor_id=USER, now=NOW)
    indents.cancel_indent(session, indent_id=cancelled.id, reason="no longer needed",
                          actor_id=USER, now=NOW)  # fmt: skip
    _issue(session, part, stocked.id, 4)
    with pytest.raises(StockError, match="close it instead"):
        indents.cancel_indent(session, indent_id=part.id, reason="r", actor_id=USER, now=NOW)
    with pytest.raises(StockError, match="reason"):
        indents.close_indent(session, indent_id=part.id, reason=" ", actor_id=USER, now=NOW)
    indents.close_indent(session, indent_id=part.id, reason="ward discharged", actor_id=USER,
                         now=NOW)  # fmt: skip

    assert indents.indent_status(session, cancelled.id) is IndentStatus.CANCELLED
    assert indents.indent_status(session, part.id) is IndentStatus.CLOSED
    with pytest.raises(StockError, match="closed"):
        _issue(session, part, stocked.id, 1)


def test_indents_cannot_be_edited(session: Session, hospital_store: Store, stocked) -> None:  # type: ignore[no-untyped-def]
    indent = _indent(session, hospital_store, IndentLineInput(stocked.id, 10))
    session.commit()

    indent.department = "ICU"

    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()


def test_a_pharmacy_store_can_fill_a_ward_indent_too(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    receive(session, pharmacy, supplier, item, quantity=30)
    indent = _approved(session, pharmacy, IndentLineInput(item.id, 12))

    _issue(session, indent, item.id, 12)

    assert queries.on_hand(session, pharmacy.id, item.id) == 18
