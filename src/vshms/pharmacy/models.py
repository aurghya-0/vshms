"""Statutory registers produced automatically from dispensing (PLAN.md section 3, compliance)."""

from datetime import date

from sqlalchemy import CheckConstraint, Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.sync_base import SyncBase
from vshms.db import Base
from vshms.stock.models import DrugSchedule


@append_only
class RegisterEntry(SyncBase, Base):
    """One line of the Schedule H1, Schedule X or NDPS register. Never edited or deleted.

    Holds identifying patient data because the register requires it. It is therefore never
    logged, never offered in general search, and every read of it must be audited (a route
    that reads it is added with the audit log, task A2).
    """

    __tablename__ = "pharmacy_register_entry"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_register_qty"),)

    schedule: Mapped[DrugSchedule] = mapped_column(String(8), index=True)
    dispensed_on: Mapped[date] = mapped_column(Date, index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stock_store.id"))
    item_id: Mapped[str] = mapped_column(ForeignKey("stock_item.id"))
    batch_id: Mapped[str] = mapped_column(ForeignKey("stock_batch.id"))
    movement_id: Mapped[str] = mapped_column(ForeignKey("stock_movement.id"), unique=True)
    quantity: Mapped[int] = mapped_column(Integer)
    patient_id: Mapped[str] = mapped_column(String(36))
    patient_name: Mapped[str] = mapped_column(String(120))
    patient_address: Mapped[str] = mapped_column(String(200), default="")
    prescriber_name: Mapped[str] = mapped_column(String(120))
    prescriber_reg_no: Mapped[str] = mapped_column(String(40))
    prescription_ref: Mapped[str] = mapped_column(String(60))
    dispensed_by: Mapped[str] = mapped_column(String(36))
    # NDPS needs a second person to sign off (PLAN.md): never the same user as dispensed_by.
    second_signer: Mapped[str] = mapped_column(String(36), default="")
