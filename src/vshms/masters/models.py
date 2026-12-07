"""Reference datasets loaded onto each device (task C5): PIN codes, the generic drug list and
the lab test list. They are plain tables, not ``SyncBase``: every device loads the same files, so
they are not synced (and re-loading is safe, see ``vshms.masters.loader``)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from vshms.db import Base


class Dataset(Base):
    """Where a loaded dataset came from and under what licence. Required to load anything."""

    __tablename__ = "ref_dataset"

    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    source: Mapped[str] = mapped_column(Text)
    licence: Mapped[str] = mapped_column(Text)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    row_count: Mapped[int] = mapped_column(Integer)
    # SHA-256 of the file shipped with the app that was loaded; empty for a file loaded by hand.
    # A new app version with a changed file is loaded again (see vshms.masters.catalogue).
    checksum: Mapped[str] = mapped_column(String(64), default="", server_default="")


class PinCode(Base):
    __tablename__ = "ref_pin_code"
    __table_args__ = (UniqueConstraint("pin", "office", name="uq_pin_office"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pin: Mapped[str] = mapped_column(String(6), index=True)
    office: Mapped[str] = mapped_column(String(120))
    district: Mapped[str] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(60))


class GenericDrug(Base):
    """One medicine in the catalogue: its composition, form, strength and usual pack, and for a
    branded medicine its brand name and maker. ``source`` and ``code`` say where it came from
    (for example PMBJP drug code 23, NLEM 2022 section 2.1.5, or BRAND 1042 in the brand list);
    a row added by hand may leave them empty."""

    __tablename__ = "ref_generic_drug"
    __table_args__ = (
        UniqueConstraint("source", "code", "name", "form", "strength", name="uq_generic_drug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(250), index=True)  # the composition, as published
    form: Mapped[str] = mapped_column(String(60))
    strength: Mapped[str] = mapped_column(String(60))
    category: Mapped[str] = mapped_column(String(120), default="")
    source: Mapped[str] = mapped_column(String(20), default="", server_default="")
    code: Mapped[str] = mapped_column(String(20), default="", server_default="")
    unit: Mapped[str] = mapped_column(String(16), default="", server_default="")  # tablet, ml...
    pack_size: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    pack: Mapped[str] = mapped_column(String(40), default="", server_default="")  # "10's", "60 ml"
    brand: Mapped[str] = mapped_column(String(120), default="", server_default="")  # "Crocin 500"
    maker: Mapped[str] = mapped_column(String(80), default="", server_default="")
    # Brand, composition, form, strength and maker in lower case, punctuation as spaces, with a
    # space before every word: a typed word is matched at the start of a word (" ls").
    search: Mapped[str] = mapped_column(Text, default="", server_default="")


class LabTest(Base):
    """One reference range of one test (a test may have several rows: by sex and age)."""

    __tablename__ = "ref_lab_test"
    __table_args__ = (
        UniqueConstraint("code", "sex", "age_min_days", "age_max_days", name="uq_lab_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(24), index=True)
    name: Mapped[str] = mapped_column(String(120))
    specimen: Mapped[str] = mapped_column(String(40), default="")
    unit: Mapped[str] = mapped_column(String(24), default="")
    sex: Mapped[str] = mapped_column(String(1), default="A")  # A = any, M, F
    age_min_days: Mapped[int] = mapped_column(Integer, default=0)
    age_max_days: Mapped[int] = mapped_column(Integer, default=43800)  # 120 years
    ref_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    ref_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    # The doctor who reviewed this range. Empty means unreviewed: screens must not use it.
    reviewed_by: Mapped[str] = mapped_column(String(120), default="")
