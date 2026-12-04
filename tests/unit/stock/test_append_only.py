import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import make_item, receive
from vshms.core.append_only import AppendOnlyError
from vshms.stock.models import Grn, StockMovement, Store, Supplier


def _movement(session: Session, pharmacy: Store, supplier: Supplier) -> StockMovement:
    receive(session, pharmacy, supplier, make_item(session), quantity=50)
    return session.scalars(select(StockMovement)).one()


def test_a_stock_movement_cannot_be_edited(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    movement = _movement(session, pharmacy, supplier)

    movement.quantity = 999

    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()


def test_a_stock_movement_cannot_be_deleted(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    movement = _movement(session, pharmacy, supplier)

    session.delete(movement)

    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()


def test_a_goods_received_note_cannot_be_edited(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    _movement(session, pharmacy, supplier)
    grn = session.scalars(select(Grn)).one()

    grn.supplier_invoice_no = "CHANGED"

    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()


def test_loading_and_flushing_untouched_rows_is_allowed(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    movement = _movement(session, pharmacy, supplier)

    movement.quantity = movement.quantity  # assigned the same value: not a change
    session.flush()

    assert session.scalars(select(StockMovement)).one().quantity == 50
