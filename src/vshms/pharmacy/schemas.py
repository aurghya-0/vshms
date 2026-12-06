"""Request and response shapes for the pharmacy JSON API."""

from datetime import date

from pydantic import BaseModel, Field


class DispenseLineIn(BaseModel):
    item_id: str
    quantity: int = Field(gt=0)


class PatientIn(BaseModel):
    patient_id: str = Field(min_length=1, max_length=36)
    name: str = Field(min_length=1, max_length=120)
    address: str = Field(default="", max_length=200)


class PrescriberIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    registration_no: str = Field(min_length=1, max_length=40)


class DispenseIn(BaseModel):
    store_id: str
    lines: list[DispenseLineIn] = Field(min_length=1)
    patient: PatientIn | None = None
    prescriber: PrescriberIn | None = None
    prescription_ref: str = Field(default="", max_length=60)
    second_signer_id: str = Field(default="", max_length=36)


class DispensedLineOut(BaseModel):
    item_id: str
    item_name: str
    batch_id: str
    batch_no: str
    expiry: date
    quantity: int
    mrp_paise_per_pack: int  # 0: not priced
    pack_size: int
    amount_paise: int
    gst_rate_bp: int | None  # None on a line whose batch has no MRP yet (no amount)
    movement_id: str


class DispenseOut(BaseModel):
    dispense_id: str
    total_paise: int
    lines: list[DispensedLineOut]


class SaleReturnIn(BaseModel):
    sale_movement_id: str
    quantity: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=200)
