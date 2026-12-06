"""Read-only stock questions: on hand, near expiry, reorder, valuation, history.

All of them derive from the movement ledger, so they agree with each other by construction.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.stock.models import Batch, Item, StockMovement


@dataclass(frozen=True)
class BatchStock:
    item_id: str
    item_name: str
    batch_id: str
    batch_no: str
    expiry: date
    on_hand: int
    mrp_paise: int
    purchase_rate_paise: int
    pack_size: int
    unit: str = ""
    generic_name: str = ""  # the composition, shown under the medicine name


@dataclass(frozen=True)
class NextBatch:
    """The batch a sale will take from first (earliest expiry with usable stock)."""

    batch_no: str
    expiry: date
    mrp_paise: int  # 0 = not priced yet


@dataclass(frozen=True)
class ReorderRow:
    item_id: str
    item_name: str
    on_hand: int
    reorder_level: int
    shortfall: int


def unit_price_paise(pack_paise: int, pack_size: int, quantity: int) -> int:
    """Price of ``quantity`` loose units from a pack price, rounded half-up to the paisa."""
    amount = Decimal(pack_paise) * quantity / pack_size
    return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def on_hand(session: Session, store_id: str, item_id: str | None = None) -> int:
    """Units in the store, across all batches (expired ones included: they are still there)."""
    query = select(func.coalesce(func.sum(StockMovement.quantity), 0)).where(
        StockMovement.store_id == store_id
    )
    if item_id is not None:
        query = query.where(StockMovement.item_id == item_id)
    return int(session.scalar(query) or 0)


def stock_by_batch(
    session: Session, store_id: str, item_id: str | None = None, *, include_empty: bool = False
) -> list[BatchStock]:
    """Every batch held in the store with its quantity, earliest expiry first."""
    total = func.sum(StockMovement.quantity)
    query = (
        select(Batch, Item, total)
        .join(StockMovement, StockMovement.batch_id == Batch.id)
        .join(Item, Item.id == Batch.item_id)
        .where(StockMovement.store_id == store_id)
        .group_by(Batch.id, Item.id)
        .order_by(Batch.expiry, Item.name, Batch.batch_no)
    )
    if item_id is not None:
        query = query.where(Batch.item_id == item_id)
    if not include_empty:
        query = query.having(total != 0)
    return [
        BatchStock(
            item.id,
            item.name,
            batch.id,
            batch.batch_no,
            batch.expiry,
            int(qty),
            batch.mrp_paise,
            batch.purchase_rate_paise,
            item.pack_size,
            item.unit,
            item.generic_name,
        )
        for batch, item, qty in session.execute(query).all()
    ]


def near_expiry(
    session: Session, store_id: str, *, today: date, within_days: int = 90
) -> list[BatchStock]:
    """Batches with stock that are still usable but expire within ``within_days`` (inclusive)."""
    limit = today + timedelta(days=within_days)
    return [b for b in stock_by_batch(session, store_id) if today <= b.expiry <= limit]


def expired(session: Session, store_id: str, *, today: date) -> list[BatchStock]:
    """Batches that still show stock but are past their last day of use: write these off."""
    return [b for b in stock_by_batch(session, store_id) if b.expiry < today and b.on_hand > 0]


def negative_stock(session: Session, store_id: str) -> list[BatchStock]:
    """Batches below zero. Impossible locally; can appear after two offline devices merge."""
    return [b for b in stock_by_batch(session, store_id) if b.on_hand < 0]


def reorder_report(session: Session, store_id: str, *, today: date) -> list[ReorderRow]:
    """Active items with a reorder level whose usable stock is at or under it, biggest gap first.

    Expired stock does not count: it cannot be sold, so it does not cover demand.
    """
    usable = func.coalesce(func.sum(StockMovement.quantity).filter(Batch.expiry >= today), 0)
    rows = session.execute(
        select(Item, usable)
        .outerjoin(
            StockMovement, (StockMovement.item_id == Item.id) & (StockMovement.store_id == store_id)
        )
        .outerjoin(Batch, Batch.id == StockMovement.batch_id)
        .where(Item.active.is_(True), Item.reorder_level > 0)
        .group_by(Item.id)
    ).all()
    report = [
        ReorderRow(item.id, item.name, int(qty), item.reorder_level, item.reorder_level - int(qty))
        for item, qty in rows
        if int(qty) <= item.reorder_level
    ]
    return sorted(report, key=lambda r: (-r.shortfall, r.item_name))


def stock_value_paise(session: Session, store_id: str, *, today: date | None = None) -> int:
    """Value of stock at purchase rate. Pass ``today`` to leave out expired batches."""
    total = Decimal(0)
    for row in stock_by_batch(session, store_id):
        if row.on_hand <= 0 or (today is not None and row.expiry < today):
            continue
        total += Decimal(row.purchase_rate_paise) * row.on_hand / row.pack_size
    return int(total.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def movement_history(
    session: Session,
    store_id: str,
    *,
    item_id: str | None = None,
    batch_id: str | None = None,
    limit: int = 200,
) -> list[StockMovement]:
    """Newest first. A batch's history reads as its stock card."""
    query = select(StockMovement).where(StockMovement.store_id == store_id)
    if item_id is not None:
        query = query.where(StockMovement.item_id == item_id)
    if batch_id is not None:
        query = query.where(StockMovement.batch_id == batch_id)
    query = query.order_by(StockMovement.occurred_at.desc(), StockMovement.id.desc()).limit(limit)
    return list(session.scalars(query))


def usable_on_hand(session: Session, store_id: str, item_id: str, *, today: date) -> int:
    """Units that can be sold today: in stock and not past their last day of use."""
    total = session.scalar(
        select(func.coalesce(func.sum(StockMovement.quantity), 0))
        .join(Batch, Batch.id == StockMovement.batch_id)
        .where(
            StockMovement.store_id == store_id,
            StockMovement.item_id == item_id,
            Batch.expiry >= today,
        )
    )
    return int(total or 0)


def usable_by_item(
    session: Session, store_id: str, item_ids: list[str], *, today: date
) -> dict[str, int]:
    """``usable_on_hand`` for many items in one query (items with none are 0)."""
    if not item_ids:
        return {}
    rows = session.execute(
        select(StockMovement.item_id, func.sum(StockMovement.quantity))
        .join(Batch, Batch.id == StockMovement.batch_id)
        .where(
            StockMovement.store_id == store_id,
            StockMovement.item_id.in_(item_ids),
            Batch.expiry >= today,
        )
        .group_by(StockMovement.item_id)
    )
    found = {item_id: int(total or 0) for item_id, total in rows}
    return {item_id: found.get(item_id, 0) for item_id in item_ids}


def next_batch_by_item(
    session: Session, store_id: str, item_ids: list[str], *, today: date
) -> dict[str, NextBatch]:
    """For each item, the batch FEFO sells next in this store; items with no usable stock are
    left out. Shown in the counter's lookup list, so the price and expiry are the ones charged."""
    if not item_ids:
        return {}
    rows = session.execute(
        select(Batch.item_id, Batch.batch_no, Batch.expiry, Batch.mrp_paise)
        .join(StockMovement, StockMovement.batch_id == Batch.id)
        .where(
            StockMovement.store_id == store_id,
            Batch.item_id.in_(item_ids),
            Batch.expiry >= today,
        )
        .group_by(Batch.id, Batch.item_id, Batch.batch_no, Batch.expiry, Batch.mrp_paise)
        .having(func.sum(StockMovement.quantity) > 0)
        .order_by(Batch.expiry, Batch.batch_no)  # the order the counter takes them in
    )
    found: dict[str, NextBatch] = {}
    for item_id, batch_no, expiry, mrp_paise in rows:
        found.setdefault(item_id, NextBatch(batch_no, expiry, mrp_paise))
    return found


def latest_mrp_paise(session: Session, item_id: str, *, today: date) -> int | None:
    """MRP per pack of the batch that FEFO would sell next anywhere, for price hints."""
    return session.scalar(
        select(Batch.mrp_paise)
        .where(Batch.item_id == item_id, Batch.expiry >= today)
        .order_by(Batch.expiry, Batch.id)
        .limit(1)
    )


def batch_on_hand_total(session: Session, store_id: str, batch_id: str) -> int:
    """Units of one batch in one store."""
    total = session.scalar(
        select(func.coalesce(func.sum(StockMovement.quantity), 0)).where(
            StockMovement.store_id == store_id, StockMovement.batch_id == batch_id
        )
    )
    return int(total or 0)
