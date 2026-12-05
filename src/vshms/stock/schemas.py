"""Request and response shapes for the stock JSON API. Money is integer paise, quantities are
whole base units, dates are ISO 8601."""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from vshms.stock.models import DrugSchedule, MovementKind, StoreKind

Reason = Field(min_length=1, max_length=200)


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---- masters


class StoreIn(BaseModel):
    code: str = Field(min_length=1, max_length=12)
    name: str = Field(min_length=1, max_length=80)
    kind: StoreKind


class StoreOut(_Out):
    id: str
    code: str
    name: str
    kind: StoreKind


class SupplierIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    gstin: str = Field(default="", max_length=15)
    drug_licence_no: str = Field(default="", max_length=40)
    phone: str = Field(default="", max_length=20)


class SupplierOut(_Out):
    id: str
    name: str
    gstin: str
    drug_licence_no: str
    phone: str


class ItemIn(BaseModel):
    code: str = Field(min_length=1, max_length=24)
    name: str = Field(min_length=1, max_length=120)
    store_kind: StoreKind
    unit: str = Field(default="piece", max_length=16)
    pack_size: int = Field(default=1, ge=1)
    generic_name: str = Field(default="", max_length=250)
    catalogue_code: str = Field(default="", max_length=48)
    barcode: str = Field(default="", max_length=40)
    hsn_code: str = Field(default="", max_length=8)
    gst_rate_bp: int | None = Field(default=None, ge=0, le=10_000)
    schedule: DrugSchedule = DrugSchedule.NONE
    reorder_level: int = Field(default=0, ge=0)


class ItemOut(_Out):
    id: str
    code: str
    name: str
    generic_name: str
    catalogue_code: str
    store_kind: StoreKind
    unit: str
    pack_size: int
    barcode: str
    hsn_code: str
    gst_rate_bp: int | None
    schedule: DrugSchedule
    reorder_level: int


# ---- stock reads


class BatchStockOut(BaseModel):
    item_id: str
    item_name: str
    batch_id: str
    batch_no: str
    expiry: date
    on_hand: int
    mrp_paise: int
    purchase_rate_paise: int
    pack_size: int


class ReorderOut(BaseModel):
    item_id: str
    item_name: str
    on_hand: int
    reorder_level: int
    shortfall: int


class SuggestionOut(BaseModel):
    item_id: str
    item_name: str
    on_hand: int
    on_order: int
    reorder_level: int
    suggested_quantity: int


class ValuationOut(BaseModel):
    value_paise: int


class MovementOut(_Out):
    id: str
    store_id: str
    item_id: str
    batch_id: str
    kind: MovementKind
    quantity: int
    occurred_at: datetime
    actor_id: str
    reason: str
    reference: str
    amends_id: str | None


# ---- receiving goods


class GrnLineIn(BaseModel):
    item_id: str
    batch_no: str = Field(min_length=1, max_length=40)
    expiry: date
    quantity: int = Field(gt=0)
    free_quantity: int = Field(default=0, ge=0)
    mrp_paise: int = Field(ge=0)
    purchase_rate_paise: int = Field(ge=0)


class GrnIn(BaseModel):
    store_id: str
    supplier_id: str
    supplier_invoice_no: str = Field(min_length=1, max_length=40)
    supplier_invoice_date: date
    purchase_order_id: str | None = None
    lines: list[GrnLineIn] = Field(min_length=1)


class GrnOut(BaseModel):
    id: str
    number: str
    store_id: str
    supplier_id: str
    purchase_order_id: str | None
    lines: int


# ---- ledger actions


class AllocationOut(BaseModel):
    batch_id: str
    batch_no: str
    expiry: date
    quantity: int
    movement_id: str


class IssueIn(BaseModel):
    store_id: str
    item_id: str
    quantity: int = Field(gt=0)
    department: str = Field(min_length=1, max_length=60)


class SupplierReturnIn(BaseModel):
    store_id: str
    item_id: str
    supplier_id: str
    quantity: int = Field(gt=0)
    reason: str = Reason


class WardReturnIn(BaseModel):
    store_id: str
    batch_id: str
    quantity: int = Field(gt=0)
    reason: str = Reason


class TransferIn(BaseModel):
    from_store_id: str
    to_store_id: str
    batch_id: str
    quantity: int = Field(gt=0)


class TransferOut(BaseModel):
    out_movement_id: str
    in_movement_id: str


class AdjustmentIn(BaseModel):
    store_id: str
    batch_id: str
    counted: int = Field(ge=0)
    reason: str = Reason


class WriteOffIn(BaseModel):
    store_id: str
    batch_id: str
    quantity: int = Field(gt=0)
    reason: str = Reason


class VoidIn(BaseModel):
    reason: str = Reason


class ReasonIn(BaseModel):
    reason: str = Reason


# ---- purchase orders


class PoLineIn(BaseModel):
    item_id: str
    quantity: int = Field(gt=0)
    rate_paise: int = Field(default=0, ge=0)


class PoIn(BaseModel):
    store_id: str
    supplier_id: str
    expected_on: date | None = None
    notes: str = Field(default="", max_length=200)
    lines: list[PoLineIn] = Field(min_length=1)


class OrderLineOut(BaseModel):
    line_id: str
    item_id: str
    ordered: int
    done: int  # received (orders) or issued (indents)
    pending: int


class PoOut(BaseModel):
    id: str
    number: str
    store_id: str
    supplier_id: str
    ordered_on: date
    expected_on: date | None
    status: str
    lines: list[OrderLineOut]


# ---- indents


class IndentLineIn(BaseModel):
    item_id: str
    quantity: int = Field(gt=0)


class IndentIn(BaseModel):
    store_id: str
    department: str = Field(min_length=1, max_length=60)
    notes: str = Field(default="", max_length=200)
    lines: list[IndentLineIn] = Field(min_length=1)


class IndentOut(BaseModel):
    id: str
    number: str
    store_id: str
    department: str
    requested_on: date
    status: str
    lines: list[OrderLineOut]


class IndentIssueIn(BaseModel):
    quantities: dict[str, int] = Field(min_length=1)  # item id -> units to issue


class IndentIssueOut(BaseModel):
    issued: dict[str, list[AllocationOut]]
