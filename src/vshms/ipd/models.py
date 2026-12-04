"""Wards and beds (docs/IPD.md, part 1). Admissions and bed stays come in part 2.

A **bed category** (general ward, semi-private, private, ICU) sets the daily charges for every
bed in it: the bed itself, nursing, and the doctor's visit. A **ward** groups beds; the room a
bed is in is a plain label on the bed, because a small hospital rarely needs more.

These are master records, so they are edited in place and never deleted: a bed that is not in
use is taken out of service. A charge copies the rate when it is made, so changing a rate later
never changes a past bill.
"""

from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.sync_base import SyncBase
from vshms.db import Base


class BedCategory(SyncBase, Base):
    __tablename__ = "ipd_bed_category"

    name: Mapped[str] = mapped_column(String(60))
    # ICU and similar beds are treated differently for GST on room rent (docs/IPD.md).
    icu: Mapped[bool] = mapped_column(Boolean, default=False)
    bed_rate_paise: Mapped[int] = mapped_column(Integer)
    nursing_rate_paise: Mapped[int] = mapped_column(Integer, default=0)
    visit_rate_paise: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Ward(SyncBase, Base):
    __tablename__ = "ipd_ward"

    name: Mapped[str] = mapped_column(String(60))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Bed(SyncBase, Base):
    __tablename__ = "ipd_bed"

    ward_id: Mapped[str] = mapped_column(ForeignKey("ipd_ward.id"), index=True)
    label: Mapped[str] = mapped_column(String(16))  # what is painted on the bed: 'G-01'
    room: Mapped[str] = mapped_column(String(16), default="")
    category_id: Mapped[str] = mapped_column(ForeignKey("ipd_bed_category.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)  # False: out of service
