"""Stock services: receiving goods and every change to the movement ledger.

Layering (CLAUDE.md rule 6): these take a ``Session`` and plain values, never a ``Request``.
Time is passed in (``now``, ``today``) so tests can cover expiry days and 31 March -> 1 April.
Services flush but the caller commits, so a sale and its register entries land in one transaction.

Stock on hand is the sum of movements. Every service that removes stock locks the batch rows
(``FOR UPDATE`` on PostgreSQL) and then checks the total after writing, so two sessions selling
the last strip cannot both succeed: the loser gets ``InsufficientStock`` and rolls back.
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.ids import uuid7
from vshms.stock.errors import InsufficientStock, StockError
from vshms.stock.models import (
    Batch,
    DrugSchedule,
    Grn,
    GrnLine,
    Item,
    MovementKind,
    StockMovement,
    Store,
    StoreKind,
    Supplier,
)
from vshms.stock.numbers import grn_number
from vshms.stock.purchasing import check_receipt


@dataclass(frozen=True)
class GrnLineInput:
    item_id: str
    batch_no: str
    expiry: date
    quantity: int
    mrp_paise: int
    purchase_rate_paise: int
    free_quantity: int = 0


@dataclass(frozen=True)
class Allocation:
    """Part of a request filled from one batch."""

    batch_id: str
    batch_no: str
    expiry: date
    quantity: int
    movement_id: str


# ---------------------------------------------------------------- masters


def create_store(session: Session, *, code: str, name: str, kind: StoreKind) -> Store:
    if not code.strip() or not name.strip():
        raise StockError("A store needs a code and a name")
    store = Store(code=code.strip().upper(), name=name.strip(), kind=kind)
    session.add(store)
    session.flush()
    return store


def create_supplier(
    session: Session, *, name: str, gstin: str = "", drug_licence_no: str = "", phone: str = ""
) -> Supplier:
    if not name.strip():
        raise StockError("A supplier needs a name")
    supplier = Supplier(
        name=name.strip(),
        gstin=gstin.strip().upper(),
        drug_licence_no=drug_licence_no.strip(),
        phone=phone.strip(),
    )
    session.add(supplier)
    session.flush()
    return supplier


def create_item(
    session: Session,
    *,
    code: str,
    name: str,
    store_kind: StoreKind,
    unit: str = "piece",
    pack_size: int = 1,
    generic_name: str = "",
    catalogue_code: str = "",
    barcode: str = "",
    hsn_code: str = "",
    gst_rate_bp: int | None = None,
    schedule: DrugSchedule = DrugSchedule.NONE,
    reorder_level: int = 0,
) -> Item:
    if not code.strip() or not name.strip():
        raise StockError("An item needs a code and a name")
    if pack_size < 1:
        raise StockError("Pack size must be at least 1")
    if reorder_level < 0:
        raise StockError("Reorder level cannot be negative")
    if gst_rate_bp is not None and not 0 <= gst_rate_bp <= 10_000:
        raise StockError("GST rate must be between 0% and 100%")
    if schedule != DrugSchedule.NONE and store_kind != StoreKind.PHARMACY:
        raise StockError("Scheduled drugs belong in a pharmacy store")
    if store_kind == StoreKind.PHARMACY and not generic_name.strip():
        # Owner's decision (05-12-2026): every new pharmacy medicine names what is in it, so
        # the same drug under two brand names can be found and substituted.
        raise StockError("A pharmacy medicine needs its generic composition")
    item = Item(
        code=code.strip().upper(),
        name=name.strip(),
        store_kind=store_kind,
        unit=unit,
        pack_size=pack_size,
        generic_name=generic_name.strip(),
        catalogue_code=catalogue_code.strip(),
        barcode=barcode.strip(),
        hsn_code=hsn_code.strip(),
        gst_rate_bp=gst_rate_bp,
        schedule=schedule,
        reorder_level=reorder_level,
    )
    session.add(item)
    session.flush()
    return item


def set_item_tax(
    session: Session,
    *,
    item_id: str,
    gst_rate_bp: int | None,
    hsn_code: str,
    actor_id: str,
    now: datetime,
) -> Item:
    """Change a medicine's GST rate and HSN code (stock.masters: administrator, pharmacist).

    Only future sales use the new rate: every sale line keeps the rate it was priced at. The
    old and new values are audited.
    """
    item = session.get(Item, item_id)
    if item is None or item.deleted:
        raise StockError("Unknown item")
    if gst_rate_bp is not None and not 0 <= gst_rate_bp <= 10_000:
        raise StockError("GST rate must be between 0% and 100%")
    hsn = hsn_code.strip()
    if len(hsn) > 8 or (hsn and not hsn.isdigit()):
        raise StockError("HSN code is up to 8 digits")
    gst_before, hsn_before = item.gst_rate_bp, item.hsn_code
    item.gst_rate_bp = gst_rate_bp
    item.hsn_code = hsn
    session.flush()
    audit.record(
        session, action="stock.item_tax_changed", now=now, actor_id=actor_id,
        entity_type="stock_item", entity_id=item.id,
        detail={"gst_before_bp": gst_before, "gst_after_bp": gst_rate_bp,
                "hsn_before": hsn_before, "hsn_after": hsn},
    )  # fmt: skip
    return item


def list_stores(session: Session, *, pharmacy_first: bool = False) -> list[Store]:
    """Active stores by code; screens pass ``pharmacy_first`` to default to the pharmacy."""
    query = select(Store).where(Store.active.is_(True))
    order = (Store.kind.desc(), Store.code) if pharmacy_first else (Store.code,)
    return list(session.scalars(query.order_by(*order)))


def list_suppliers(session: Session) -> list[Supplier]:
    return list(
        session.scalars(select(Supplier).where(Supplier.active.is_(True)).order_by(Supplier.name))
    )


def search_items(
    session: Session, *, text: str = "", store_kind: StoreKind | None = None, limit: int = 50
) -> list[Item]:
    """Active items where every typed word is in the name, the composition or the code, in
    any order ("amlodipine telmisartan" finds "Telmisartan (40mg) + Amlodipine (5mg)"), or
    whose barcode is exactly ``text``. Searching a composition lists the alternatives."""
    query = select(Item).where(Item.active.is_(True))
    if store_kind is not None:
        query = query.where(Item.store_kind == store_kind)
    needle = text.strip()
    words = typed_words(needle)
    if words:
        columns = (Item.name, Item.generic_name, Item.code)
        every_word = and_(*(or_(*(c.ilike(f"%{w}%") for c in columns)) for w in words))
        query = query.where(every_word | (Item.barcode == needle))
    elif needle:
        query = query.where(Item.barcode == needle)
    return list(session.scalars(query.order_by(Item.name).limit(min(limit, 200))))


def typed_words(text: str) -> list[str]:
    """The words of a search, without the characters LIKE treats specially."""
    return text.replace("%", " ").replace("_", " ").lower().split()


def matches_words(text: str, *fields: str) -> bool:
    """Whether every typed word is in one of ``fields`` (the in-memory twin of search_items)."""
    haystack = " ".join(fields).lower()
    return all(word in haystack for word in typed_words(text))


def items_like(
    session: Session, text: str, *, store_kind: StoreKind | None = None, limit: int = 5
) -> list[Item]:
    """The hospital's own medicines matching ``text``, names starting with it first: what a
    search box lists above the catalogue."""
    found = search_items(session, text=text, store_kind=store_kind, limit=50)
    typed = text.strip().lower()
    return sorted(found, key=lambda i: (not i.name.lower().startswith(typed), i.name))[:limit]


def catalogue_codes_in_use(session: Session) -> set[str]:
    """Catalogue entries the hospital has already added as medicines ("BRAND:1042")."""
    return set(session.scalars(select(Item.catalogue_code).where(Item.catalogue_code != "")))


# ---------------------------------------------------------------- ledger primitives


def batch_on_hand(session: Session, store_id: str, batch_id: str) -> int:
    total = session.scalar(
        select(func.coalesce(func.sum(StockMovement.quantity), 0)).where(
            StockMovement.store_id == store_id, StockMovement.batch_id == batch_id
        )
    )
    return int(total or 0)


def _lock_batches(session: Session, batch_ids: list[str]) -> None:
    """Serialise concurrent writers on PostgreSQL; SQLite already allows one writer at a time."""
    session.execute(select(Batch.id).where(Batch.id.in_(batch_ids)).with_for_update())


def _get_store(session: Session, store_id: str) -> Store:
    store = session.get(Store, store_id)
    if store is None or not store.active:
        raise StockError("Unknown or inactive store")
    return store


def _get_item(session: Session, item_id: str, store: Store) -> Item:
    item = session.get(Item, item_id)
    if item is None or not item.active:
        raise StockError("Unknown or inactive item")
    if item.store_kind != store.kind:
        raise StockError(f"{item.name} is not stocked in a {store.kind} store")
    return item


def record_movement(
    session: Session,
    *,
    store_id: str,
    batch_id: str,
    kind: MovementKind,
    quantity: int,
    actor_id: str,
    now: datetime,
    reason: str = "",
    reference: str = "",
    amends_id: str | None = None,
) -> StockMovement:
    """Append one signed movement. Refuses to take a batch below zero in this store."""
    if quantity == 0:
        raise StockError("Quantity cannot be zero")
    batch = session.get(Batch, batch_id)
    if batch is None:
        raise StockError("Unknown batch")
    store = _get_store(session, store_id)
    _get_item(session, batch.item_id, store)
    if quantity < 0:
        _lock_batches(session, [batch_id])
    movement = StockMovement(
        store_id=store_id,
        item_id=batch.item_id,
        batch_id=batch_id,
        kind=kind,
        quantity=quantity,
        occurred_at=now,
        actor_id=actor_id,
        reason=reason,
        reference=reference,
        amends_id=amends_id,
        mrp_paise=batch.mrp_paise if kind == MovementKind.SALE else None,
    )
    session.add(movement)
    session.flush()
    if quantity < 0 and batch_on_hand(session, store_id, batch_id) < 0:
        raise InsufficientStock(f"Not enough stock of {batch.item.name}, batch {batch.batch_no}")
    return movement


# ---------------------------------------------------------------- receiving goods


def get_or_create_batch(
    session: Session, *, item_id: str, batch_no: str, expiry: date, mrp_paise: int, rate_paise: int
) -> Batch:
    """The batch for this item and batch number; a repeat delivery must agree on expiry."""
    batch_no = batch_no.strip().upper()
    batch = session.scalar(
        select(Batch).where(Batch.item_id == item_id, Batch.batch_no == batch_no)
    )
    if batch is None:
        batch = Batch(
            item_id=item_id,
            batch_no=batch_no,
            expiry=expiry,
            mrp_paise=mrp_paise,
            purchase_rate_paise=rate_paise,
        )
        session.add(batch)
        session.flush()
        return batch
    if batch.expiry != expiry:
        raise StockError(f"Batch {batch_no} already exists with a different expiry date")
    if mrp_paise and not batch.mrp_paise:
        batch.mrp_paise = mrp_paise  # the first MRP for a batch received without one
    elif mrp_paise and batch.mrp_paise != mrp_paise:
        raise StockError(
            f"Batch {batch_no} already exists with a different MRP; correct it on the stock "
            "card first if the old one was wrong"
        )
    return batch


MAX_PRICE_REASON = 200


def set_batch_mrp(
    session: Session, *, batch_id: str, mrp_paise: int, reason: str, actor_id: str, now: datetime
) -> bool:
    """Give a batch its MRP (per pack), or correct one. Past sales keep the MRP they were sold at
    (``StockMovement.mrp_paise``) and IPD bills keep their own amounts, so only later sales use
    it. Changing an MRP that was already set needs a reason. Returns False when nothing changed."""
    batch = session.get(Batch, batch_id)
    if batch is None:
        raise StockError("Unknown batch")
    if mrp_paise <= 0:
        raise StockError("Type an MRP above 0")
    why = " ".join(reason.split())
    if len(why) > MAX_PRICE_REASON:
        raise StockError(f"Keep the reason under {MAX_PRICE_REASON} characters")
    if batch.mrp_paise == mrp_paise:
        return False
    if batch.mrp_paise and not why:
        raise StockError("Say why the MRP is being changed")
    before = batch.mrp_paise
    batch.mrp_paise = mrp_paise
    session.flush()
    audit.record(
        session, action="stock.batch_mrp_set", now=now, actor_id=actor_id,
        entity_type="stock_batch", entity_id=batch.id,
        detail={"from_paise": before, "to_paise": mrp_paise, "reason": why},
    )  # fmt: skip
    return True


def receive_goods(
    session: Session,
    *,
    store_id: str,
    supplier_id: str,
    supplier_invoice_no: str,
    supplier_invoice_date: date,
    lines: list[GrnLineInput],
    device_code: str,
    actor_id: str,
    today: date,
    now: datetime,
    purchase_order_id: str | None = None,
) -> Grn:
    """Post a goods received note: one GRN, its lines, and a RECEIPT movement per line.

    Pass ``purchase_order_id`` to receive against an approved order: the order must be for this
    store and supplier, every item must be on it, and paid quantities (free units do not count)
    cannot exceed what is still due.
    """
    store = _get_store(session, store_id)
    if session.get(Supplier, supplier_id) is None:
        raise StockError("Unknown supplier")
    if not supplier_invoice_no.strip():
        raise StockError("The supplier's invoice number is required")
    if not lines:
        raise StockError("A goods received note needs at least one line")
    if supplier_invoice_date > today:
        raise StockError("The supplier's invoice date is in the future")

    po_lines = {}
    if purchase_order_id is not None:
        paid: dict[str, int] = {}
        for line in lines:
            paid[line.item_id] = paid.get(line.item_id, 0) + line.quantity
        po_lines = check_receipt(
            session,
            order_id=purchase_order_id,
            store_id=store.id,
            supplier_id=supplier_id,
            paid_by_item=paid,
        )
    grn = Grn(
        purchase_order_id=purchase_order_id,
        number=grn_number(session, device_code, today),
        store_id=store.id,
        supplier_id=supplier_id,
        supplier_invoice_no=supplier_invoice_no.strip(),
        supplier_invoice_date=supplier_invoice_date,
        received_on=today,
        received_by=actor_id,
    )
    session.add(grn)
    session.flush()
    for line in lines:
        po_line = po_lines.get(line.item_id)
        _post_grn_line(
            session,
            store,
            grn,
            line,
            today=today,
            now=now,
            actor_id=actor_id,
            po_line_id=po_line.id if po_line else None,
        )
    return grn


def _post_grn_line(
    session: Session,
    store: Store,
    grn: Grn,
    line: GrnLineInput,
    *,
    today: date,
    now: datetime,
    actor_id: str,
    po_line_id: str | None = None,
) -> None:
    item = _get_item(session, line.item_id, store)
    if line.quantity <= 0 or line.free_quantity < 0:
        raise StockError(f"{item.name}: quantity must be positive")
    if line.mrp_paise < 0 or line.purchase_rate_paise < 0:
        raise StockError(f"{item.name}: prices cannot be negative")
    if not line.batch_no.strip():
        raise StockError(f"{item.name}: batch number is required")
    if line.expiry < today:
        raise StockError(f"{item.name}: batch {line.batch_no} is already expired")
    batch = get_or_create_batch(
        session,
        item_id=item.id,
        batch_no=line.batch_no,
        expiry=line.expiry,
        mrp_paise=line.mrp_paise,
        rate_paise=line.purchase_rate_paise,
    )
    session.add(
        GrnLine(
            grn_id=grn.id,
            item_id=item.id,
            batch_id=batch.id,
            quantity=line.quantity,
            free_quantity=line.free_quantity,
            purchase_rate_paise=line.purchase_rate_paise,
            mrp_paise=line.mrp_paise,
            po_line_id=po_line_id,
        )
    )
    record_movement(
        session,
        store_id=store.id,
        batch_id=batch.id,
        kind=MovementKind.RECEIPT,
        quantity=line.quantity + line.free_quantity,
        actor_id=actor_id,
        now=now,
        reference=grn.id,
    )


# ---------------------------------------------------------------- FEFO drawing


def usable_batches(
    session: Session, store_id: str, item_id: str, today: date
) -> list[tuple[Batch, int]]:
    """Batches of the item with stock in the store that are not expired, earliest expiry first."""
    on_hand = func.sum(StockMovement.quantity)
    rows = session.execute(
        select(Batch, on_hand)
        .join(StockMovement, StockMovement.batch_id == Batch.id)
        .where(
            StockMovement.store_id == store_id,
            Batch.item_id == item_id,
            Batch.expiry >= today,  # an expiry date is the last day of use
        )
        .group_by(Batch.id)
        .having(on_hand > 0)
        .order_by(Batch.expiry, Batch.created_at, Batch.id)
    ).all()
    return [(batch, int(qty)) for batch, qty in rows]


def draw_fefo(
    session: Session,
    *,
    store_id: str,
    item_id: str,
    quantity: int,
    kind: MovementKind,
    actor_id: str,
    today: date,
    now: datetime,
    reference: str = "",
    reason: str = "",
) -> list[Allocation]:
    """Take ``quantity`` units out of the store, earliest-expiring usable batch first."""
    if quantity <= 0:
        raise StockError("Quantity must be positive")
    if kind not in {MovementKind.ISSUE, MovementKind.SALE, MovementKind.RETURN_OUT}:
        raise StockError(f"{kind} does not draw stock by FEFO")
    store = _get_store(session, store_id)
    item = _get_item(session, item_id, store)
    batches = usable_batches(session, store_id, item_id, today)
    available = sum(qty for _, qty in batches)
    if available < quantity:
        raise InsufficientStock(f"Only {available} {item.unit} of {item.name} in stock")
    remaining = quantity
    allocations: list[Allocation] = []
    for batch, qty in batches:
        take = min(qty, remaining)
        movement = record_movement(
            session,
            store_id=store_id,
            batch_id=batch.id,
            kind=kind,
            quantity=-take,
            actor_id=actor_id,
            now=now,
            reference=reference,
            reason=reason,
        )
        allocations.append(Allocation(batch.id, batch.batch_no, batch.expiry, take, movement.id))
        remaining -= take
        if remaining == 0:
            break
    return allocations


def issue_to_department(
    session: Session,
    *,
    store_id: str,
    item_id: str,
    quantity: int,
    department: str,
    actor_id: str,
    today: date,
    now: datetime,
) -> list[Allocation]:
    """Hospital store issues stock to a ward or department (FEFO)."""
    if not department.strip():
        raise StockError("Say which department the stock is issued to")
    return draw_fefo(
        session,
        store_id=store_id,
        item_id=item_id,
        quantity=quantity,
        kind=MovementKind.ISSUE,
        actor_id=actor_id,
        today=today,
        now=now,
        reference=department.strip(),
    )


def return_to_supplier(
    session: Session,
    *,
    store_id: str,
    item_id: str,
    quantity: int,
    supplier_id: str,
    reason: str,
    actor_id: str,
    today: date,
    now: datetime,
) -> list[Allocation]:
    """Send stock back to the supplier (expired, damaged, wrong item). A reason is required."""
    if not reason.strip():
        raise StockError("A reason is required for a return to the supplier")
    if session.get(Supplier, supplier_id) is None:
        raise StockError("Unknown supplier")
    return draw_fefo(
        session,
        store_id=store_id,
        item_id=item_id,
        quantity=quantity,
        kind=MovementKind.RETURN_OUT,
        actor_id=actor_id,
        today=today,
        now=now,
        reference=supplier_id,
        reason=reason.strip(),
    )


# ---------------------------------------------------------------- batch-specific changes


def return_from_ward(
    session: Session,
    *,
    store_id: str,
    batch_id: str,
    quantity: int,
    reason: str,
    actor_id: str,
    now: datetime,
) -> StockMovement:
    """Unused stock comes back from a ward or patient into the batch it left."""
    if quantity <= 0:
        raise StockError("Quantity must be positive")
    if not reason.strip():
        raise StockError("A reason is required for a return")
    return record_movement(
        session,
        store_id=store_id,
        batch_id=batch_id,
        kind=MovementKind.RETURN_IN,
        quantity=quantity,
        actor_id=actor_id,
        now=now,
        reason=reason.strip(),
    )


def adjust_to_count(
    session: Session,
    *,
    store_id: str,
    batch_id: str,
    counted: int,
    reason: str,
    actor_id: str,
    now: datetime,
) -> StockMovement | None:
    """Stocktake: record the difference between the book figure and the physical count."""
    if counted < 0:
        raise StockError("A count cannot be negative")
    if not reason.strip():
        raise StockError("A reason is required for a stock adjustment")
    difference = counted - batch_on_hand(session, store_id, batch_id)
    if difference == 0:
        return None
    movement = record_movement(
        session,
        store_id=store_id,
        batch_id=batch_id,
        kind=MovementKind.ADJUSTMENT,
        quantity=difference,
        actor_id=actor_id,
        now=now,
        reason=reason.strip(),
    )
    audit.record(
        session, action="stock.adjusted", now=now, actor_id=actor_id,
        entity_type="stock_movement", entity_id=movement.id,
        detail={"store": store_id, "batch": batch_id, "quantity": difference},
    )  # fmt: skip
    return movement


def write_off(
    session: Session,
    *,
    store_id: str,
    batch_id: str,
    quantity: int,
    reason: str,
    actor_id: str,
    now: datetime,
) -> StockMovement:
    """Remove expired, damaged or lost stock from the books."""
    if quantity <= 0:
        raise StockError("Quantity must be positive")
    if not reason.strip():
        raise StockError("A reason is required for a write-off")
    movement = record_movement(
        session,
        store_id=store_id,
        batch_id=batch_id,
        kind=MovementKind.WRITE_OFF,
        quantity=-quantity,
        actor_id=actor_id,
        now=now,
        reason=reason.strip(),
    )
    audit.record(
        session, action="stock.written_off", now=now, actor_id=actor_id,
        entity_type="stock_movement", entity_id=movement.id,
        detail={"store": store_id, "batch": batch_id, "quantity": -quantity},
    )  # fmt: skip
    return movement


def transfer(
    session: Session,
    *,
    from_store_id: str,
    to_store_id: str,
    batch_id: str,
    quantity: int,
    actor_id: str,
    now: datetime,
) -> tuple[StockMovement, StockMovement]:
    """Move stock of one batch between two stores (for example main store to pharmacy)."""
    if quantity <= 0:
        raise StockError("Quantity must be positive")
    if from_store_id == to_store_id:
        raise StockError("Choose two different stores")
    group = uuid7()
    out = record_movement(
        session,
        store_id=from_store_id,
        batch_id=batch_id,
        kind=MovementKind.TRANSFER_OUT,
        quantity=-quantity,
        actor_id=actor_id,
        now=now,
        reference=group,
    )
    into = record_movement(
        session,
        store_id=to_store_id,
        batch_id=batch_id,
        kind=MovementKind.TRANSFER_IN,
        quantity=quantity,
        actor_id=actor_id,
        now=now,
        reference=group,
    )
    return out, into


def void_movement(
    session: Session, *, movement_id: str, reason: str, actor_id: str, now: datetime
) -> StockMovement:
    """Correct a mistake by adding the opposite movement; the original row stays as it was."""
    if not reason.strip():
        raise StockError("A reason is required to void a movement")
    original = session.get(StockMovement, movement_id)
    if original is None:
        raise StockError("Unknown movement")
    if original.kind == MovementKind.VOID:
        raise StockError("A void cannot itself be voided; record a new movement instead")
    if session.scalar(select(StockMovement.id).where(StockMovement.amends_id == movement_id)):
        raise StockError("This movement has already been voided")
    voided = record_movement(
        session,
        store_id=original.store_id,
        batch_id=original.batch_id,
        kind=MovementKind.VOID,
        quantity=-original.quantity,
        actor_id=actor_id,
        now=now,
        reason=reason.strip(),
        reference=original.reference,
        amends_id=original.id,
    )
    audit.record(
        session, action="stock.voided", now=now, actor_id=actor_id,
        entity_type="stock_movement", entity_id=voided.id,
        detail={"amends": original.id, "quantity": voided.quantity},
    )  # fmt: skip
    return voided
