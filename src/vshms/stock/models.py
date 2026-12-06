"""Stock models. Quantities are whole base units (a tablet, a ml, a piece); money is integer paise.

Prices are per pack, as printed on the strip or carton (that is the legal MRP); the price of a
loose unit is derived exactly with Decimal and rounded half-up to the paisa. GST rates are basis
points (1200 = 12%).

Class A (append-only): ``StockMovement``, ``Grn`` and ``GrnLine``. Stock on hand is never stored,
it is the sum of movements (PLAN.md section 5.4, class B ledgers), so two devices selling the
same batch offline merge correctly. Class C (mutable masters): ``Store``, ``Supplier``, ``Item``,
``Batch``.
"""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from vshms.core.append_only import append_only
from vshms.core.sync_base import SyncBase
from vshms.db import Base


class StoreKind(StrEnum):
    HOSPITAL = "hospital"  # general store: consumables, surgicals, linen, stationery
    PHARMACY = "pharmacy"  # medicines sold or dispensed to patients


class DrugSchedule(StrEnum):
    """Drugs and Cosmetics Rules 1945 schedule of a medicine; NDPS is the narcotics register."""

    NONE = "none"
    H = "H"
    H1 = "H1"
    X = "X"
    NDPS = "NDPS"


class MovementKind(StrEnum):
    RECEIPT = "receipt"  # goods received from a supplier (GRN)
    ISSUE = "issue"  # hospital store issues to a ward or department
    SALE = "sale"  # pharmacy sale or dispense to a patient
    RETURN_IN = "return_in"  # a patient or ward returns stock
    RETURN_OUT = "return_out"  # stock goes back to the supplier
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"
    ADJUSTMENT = "adjustment"  # stocktake correction, with a reason
    WRITE_OFF = "write_off"  # expired, damaged or lost
    VOID = "void"  # reverses an earlier movement (amends_id points at it)
    OPENING = "opening"  # stock already on the shelves when VSHMS started (stock/opening.py)


class Store(SyncBase, Base):
    __tablename__ = "stock_store"

    code: Mapped[str] = mapped_column(String(12), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[StoreKind] = mapped_column(String(12))
    active: Mapped[bool] = mapped_column(default=True)


class Supplier(SyncBase, Base):
    __tablename__ = "stock_supplier"

    name: Mapped[str] = mapped_column(String(120))
    gstin: Mapped[str] = mapped_column(String(15), default="")
    drug_licence_no: Mapped[str] = mapped_column(String(40), default="")
    phone: Mapped[str] = mapped_column(String(20), default="")
    active: Mapped[bool] = mapped_column(default=True)


class Item(SyncBase, Base):
    __tablename__ = "stock_item"
    __table_args__ = (CheckConstraint("pack_size >= 1", name="ck_item_pack_size"),)

    code: Mapped[str] = mapped_column(String(24), unique=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    # The generic composition ("Amoxicillin 500 mg + Clavulanic acid 125 mg"); ``name`` is what is
    # printed on the box ("Augmentin 625 Duo"). Required for new pharmacy items.
    generic_name: Mapped[str] = mapped_column(String(250), default="")
    # The catalogue entry it was added from ("PMBJP:23"), if any (vshms.masters.catalogue).
    catalogue_code: Mapped[str] = mapped_column(String(48), default="", server_default="")
    store_kind: Mapped[StoreKind] = mapped_column(String(12))  # which kind of store holds it
    unit: Mapped[str] = mapped_column(String(16), default="piece")  # tablet, ml, piece ...
    pack_size: Mapped[int] = mapped_column(Integer, default=1)  # base units in one pack
    barcode: Mapped[str] = mapped_column(String(40), default="", index=True)
    hsn_code: Mapped[str] = mapped_column(String(8), default="")
    # GST is taken from the item master; no rate is built in (CLAUDE.md: don't invent legal
    # values). None means "not set yet": a sale refuses to price an item without a rate.
    gst_rate_bp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schedule: Mapped[DrugSchedule] = mapped_column(String(8), default=DrugSchedule.NONE)
    reorder_level: Mapped[int] = mapped_column(Integer, default=0)  # base units
    active: Mapped[bool] = mapped_column(default=True)

    batches: Mapped[list["Batch"]] = relationship(back_populates="item")


class Batch(SyncBase, Base):
    __tablename__ = "stock_batch"
    __table_args__ = (UniqueConstraint("item_id", "batch_no", name="uq_batch_item_no"),)

    item_id: Mapped[str] = mapped_column(ForeignKey("stock_item.id"), index=True)
    batch_no: Mapped[str] = mapped_column(String(40))
    expiry: Mapped[date] = mapped_column(Date)  # last day the batch may be used
    mrp_paise: Mapped[int] = mapped_column(Integer, default=0)  # per pack; 0 = not priced yet
    purchase_rate_paise: Mapped[int] = mapped_column(Integer, default=0)  # per pack, before GST

    item: Mapped[Item] = relationship(back_populates="batches")


@append_only
class StockMovement(SyncBase, Base):
    """One signed change to one batch in one store. Never updated or deleted."""

    __tablename__ = "stock_movement"
    __table_args__ = (
        CheckConstraint("quantity != 0", name="ck_movement_nonzero"),
        Index("ix_movement_ledger", "store_id", "item_id", "batch_id"),
    )

    store_id: Mapped[str] = mapped_column(ForeignKey("stock_store.id"))
    item_id: Mapped[str] = mapped_column(ForeignKey("stock_item.id"))
    batch_id: Mapped[str] = mapped_column(ForeignKey("stock_batch.id"))
    kind: Mapped[MovementKind] = mapped_column(String(16))
    quantity: Mapped[int] = mapped_column(Integer)  # signed: + adds stock, - removes it
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[str] = mapped_column(String(36))  # user who did it
    reason: Mapped[str] = mapped_column(String(200), default="")
    # What caused it: a GRN id, a dispense id, a transfer group id, a ward name ...
    reference: Mapped[str] = mapped_column(String(60), default="", index=True)
    amends_id: Mapped[str | None] = mapped_column(
        ForeignKey("stock_movement.id"), nullable=True, unique=True
    )
    # A sale's MRP per pack as it was when sold (0: the batch had no MRP yet), so setting or
    # correcting a batch's MRP later never changes a past sale. Empty on other kinds and on
    # sales recorded before this column existed (their batch's MRP could not change then).
    mrp_paise: Mapped[int | None] = mapped_column(Integer, nullable=True)


@append_only
class Grn(SyncBase, Base):
    """Goods received note: one delivery from one supplier into one store."""

    __tablename__ = "stock_grn"

    number: Mapped[str] = mapped_column(String(16), unique=True)  # e.g. G1/26-27/00012
    store_id: Mapped[str] = mapped_column(ForeignKey("stock_store.id"))
    supplier_id: Mapped[str] = mapped_column(ForeignKey("stock_supplier.id"))
    supplier_invoice_no: Mapped[str] = mapped_column(String(40))
    supplier_invoice_date: Mapped[date] = mapped_column(Date)
    received_on: Mapped[date] = mapped_column(Date)
    received_by: Mapped[str] = mapped_column(String(36))
    purchase_order_id: Mapped[str | None] = mapped_column(
        ForeignKey("stock_purchase_order.id", name="fk_grn_purchase_order"),
        nullable=True,
        index=True,
    )

    lines: Mapped[list["GrnLine"]] = relationship(back_populates="grn")


@append_only
class GrnLine(SyncBase, Base):
    __tablename__ = "stock_grn_line"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_grn_line_qty"),
        CheckConstraint("free_quantity >= 0", name="ck_grn_line_free"),
    )

    grn_id: Mapped[str] = mapped_column(ForeignKey("stock_grn.id"), index=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("stock_item.id"))
    batch_id: Mapped[str] = mapped_column(ForeignKey("stock_batch.id"))
    quantity: Mapped[int] = mapped_column(Integer)  # paid units, in base units
    free_quantity: Mapped[int] = mapped_column(Integer, default=0)  # scheme / bonus units
    purchase_rate_paise: Mapped[int] = mapped_column(Integer)  # per pack, before GST
    mrp_paise: Mapped[int] = mapped_column(Integer)  # per pack
    po_line_id: Mapped[str | None] = mapped_column(
        ForeignKey("stock_purchase_order_line.id", name="fk_grn_line_po_line"),
        nullable=True,
        index=True,
    )

    grn: Mapped[Grn] = relationship(back_populates="lines")


class OrderEventKind(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"  # indents only: the store refuses the request
    CANCELLED = "cancelled"  # withdrawn before anything was received or issued
    CLOSED = "closed"  # finished early: the rest will not be delivered or issued


@append_only
class PurchaseOrder(SyncBase, Base):
    """An order to one supplier for one store. Lines never change; its status comes from events
    (approved, cancelled, closed) and from the GRNs received against it."""

    __tablename__ = "stock_purchase_order"

    number: Mapped[str] = mapped_column(String(16), unique=True)  # e.g. P1/26-27/00003
    store_id: Mapped[str] = mapped_column(ForeignKey("stock_store.id"))
    supplier_id: Mapped[str] = mapped_column(ForeignKey("stock_supplier.id"))
    ordered_on: Mapped[date] = mapped_column(Date)
    expected_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36))
    notes: Mapped[str] = mapped_column(String(200), default="")

    lines: Mapped[list["PurchaseOrderLine"]] = relationship(back_populates="order")


@append_only
class PurchaseOrderLine(SyncBase, Base):
    __tablename__ = "stock_purchase_order_line"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_po_line_qty"),
        UniqueConstraint("order_id", "item_id", name="uq_po_line_item"),
    )

    order_id: Mapped[str] = mapped_column(ForeignKey("stock_purchase_order.id"), index=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("stock_item.id"))
    quantity: Mapped[int] = mapped_column(Integer)  # base units ordered
    rate_paise: Mapped[int] = mapped_column(Integer, default=0)  # expected, per pack, before GST

    order: Mapped[PurchaseOrder] = relationship(back_populates="lines")


@append_only
class PurchaseOrderEvent(SyncBase, Base):
    __tablename__ = "stock_purchase_order_event"

    order_id: Mapped[str] = mapped_column(ForeignKey("stock_purchase_order.id"), index=True)
    kind: Mapped[OrderEventKind] = mapped_column(String(12))
    actor_id: Mapped[str] = mapped_column(String(36))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(200), default="")


@append_only
class Indent(SyncBase, Base):
    """A department's request for stock from a store. Lines never change; status comes from
    events and from what has been issued against it."""

    __tablename__ = "stock_indent"

    number: Mapped[str] = mapped_column(String(16), unique=True)  # e.g. I1/26-27/00007
    store_id: Mapped[str] = mapped_column(ForeignKey("stock_store.id"))  # the store asked
    department: Mapped[str] = mapped_column(String(60))
    requested_by: Mapped[str] = mapped_column(String(36))
    requested_on: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(String(200), default="")

    lines: Mapped[list["IndentLine"]] = relationship(back_populates="indent")


@append_only
class IndentLine(SyncBase, Base):
    __tablename__ = "stock_indent_line"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_indent_line_qty"),
        UniqueConstraint("indent_id", "item_id", name="uq_indent_line_item"),
    )

    indent_id: Mapped[str] = mapped_column(ForeignKey("stock_indent.id"), index=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("stock_item.id"))
    quantity: Mapped[int] = mapped_column(Integer)  # base units requested

    indent: Mapped[Indent] = relationship(back_populates="lines")


@append_only
class IndentEvent(SyncBase, Base):
    __tablename__ = "stock_indent_event"

    indent_id: Mapped[str] = mapped_column(ForeignKey("stock_indent.id"), index=True)
    kind: Mapped[OrderEventKind] = mapped_column(String(12))
    actor_id: Mapped[str] = mapped_column(String(36))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(200), default="")
