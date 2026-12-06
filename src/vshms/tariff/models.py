"""The tariff card and the stay behind an IPD bill made from it (docs/adr/0009).

The card is the hospital's price list, kept like any master: a rate changed today applies to
bills made from today, because a bill copies its rates into its own lines. Rooms and charges are
never deleted, only switched off, so old bills still name them.

A bill made from the card is an ordinary ``Invoice`` (numbered in its own series, paid, listed,
closed and cancelled like an OPD bill); ``StayBill`` adds the stay it was for. Both are
append-only (CLAUDE.md rule 2). Money is whole paise (rule 7).
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.sync_base import SyncBase
from vshms.db import Base


class Unit(StrEnum):
    STAY = "stay"  # once for the whole stay (admission charges)
    DAY = "day"  # for every day of the stay, or each day it was used (O2, monitor)
    USE = "use"  # each time it is done (ECG, nebulisation)


class TariffRoom(SyncBase, Base):
    """A room category on the card: General, Semi-private, Deluxe, ICU."""

    __tablename__ = "tariff_room"

    name: Mapped[str] = mapped_column(String(60))
    # Room rent above a daily limit carries GST, except in ICU and similar (vshms.config).
    icu: Mapped[bool] = mapped_column(Boolean, default=False)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class TariffCharge(SyncBase, Base):
    """One particular on the card. A room charge has a rate per room (``TariffRoomRate``) and is
    put on every bill; an extra has one rate and is added when it was given."""

    __tablename__ = "tariff_charge"

    name: Mapped[str] = mapped_column(String(120))
    unit: Mapped[str] = mapped_column(String(8))
    per_room: Mapped[bool] = mapped_column(Boolean, default=False)
    room_rent: Mapped[bool] = mapped_column(Boolean, default=False)  # the bed: GST may apply
    rate_paise: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None: not set yet
    sort: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class TariffRoomRate(SyncBase, Base):
    __tablename__ = "tariff_room_rate"
    __table_args__ = (UniqueConstraint("charge_id", "room_id"),)

    charge_id: Mapped[str] = mapped_column(ForeignKey("tariff_charge.id"), index=True)
    room_id: Mapped[str] = mapped_column(ForeignKey("tariff_room.id"), index=True)
    rate_paise: Mapped[int | None] = mapped_column(Integer, nullable=True)


@append_only
class StayBill(SyncBase, Base):
    """The stay an IPD bill from the tariff card was made for. Its lines, payments and any
    cancelling are the invoice's own."""

    __tablename__ = "tariff_stay_bill"

    invoice_id: Mapped[str] = mapped_column(ForeignKey("billing_invoice.id"), unique=True)
    # The room of the admission; any later rooms are in StayMove.
    room_id: Mapped[str] = mapped_column(ForeignKey("tariff_room.id"), index=True)
    room_name: Mapped[str] = mapped_column(String(60))  # as it was called on the day
    admitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    discharged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    days: Mapped[int] = mapped_column(Integer)
    gst_paise: Mapped[int] = mapped_column(Integer, default=0)  # on room rent, in the net amount


@append_only
class StayMove(SyncBase, Base):
    """The patient was moved to another room category during a stay billed from the card."""

    __tablename__ = "tariff_stay_move"

    stay_bill_id: Mapped[str] = mapped_column(ForeignKey("tariff_stay_bill.id"), index=True)
    room_id: Mapped[str] = mapped_column(ForeignKey("tariff_room.id"), index=True)
    room_name: Mapped[str] = mapped_column(String(60))  # as it was called on the day
    moved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
