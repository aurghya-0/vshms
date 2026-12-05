"""The medicine catalogue shipped with the app: generic medicines to pick from when adding a
medicine to stock, so the composition, form and pack are not typed by hand.

The file ``data/drugs.csv`` is loaded into ``ref_generic_drug`` the first time the catalogue is
searched, and again whenever a new app version ships a changed file (its SHA-256 is kept on the
``drugs`` dataset). Loading at first use, not at start-up, keeps start-up fast.

Sources and licence: see ``data/SOURCE.md``. The catalogue never supplies MRP, HSN code, GST rate
or drug schedule: the hospital sets MRP when stock is received, and the pharmacist sets the
legal values on the medicine.
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vshms.masters import loader
from vshms.masters.models import Dataset, GenericDrug

DATA_FILE = Path(__file__).resolve().parent / "data" / "drugs.csv"
DATASET = "drugs"
SOURCE = (
    "Shipped with VSHMS: Pradhan Mantri Bhartiya Janaushadhi Pariyojana (PMBJP) list of 2110 "
    "generic medicines till 31.12.2025 (PIB annexure, February 2026) and the National List of "
    "Essential Medicines 2022 (Ministry of Health and Family Welfare). See data/SOURCE.md."
)
LICENCE = (
    "Government of India publications, reproduced with attribution; redistribution in VSHMS "
    "confirmed by the project owner on 05-12-2026."
)


def file_checksum(path: Path = DATA_FILE) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_loaded(session: Session, now: datetime, path: Path = DATA_FILE) -> bool:
    """Load the shipped catalogue if it is not loaded yet or the file has changed. Returns True
    if it loaded. Commits, so a search that triggers it does not hold the write lock longer than
    needed. A file loaded by hand with ``vshms masters load drugs`` is replaced only when the
    shipped file changes."""
    if not path.exists():
        return False
    checksum = file_checksum(path)
    record = session.get(Dataset, DATASET)
    if record is not None and record.checksum == checksum:
        return False
    try:
        loader.load_file(session, DATASET, path, source=SOURCE, licence=LICENCE, now=now)
        record = session.get(Dataset, DATASET)
        if record is None:  # load_file always records the dataset
            raise loader.MastersError("The catalogue loaded but was not recorded")
        record.checksum = checksum
        session.commit()
    except IntegrityError:  # another request loaded it at the same moment
        session.rollback()
        return False
    return True


@dataclass(frozen=True)
class Entry:
    """A catalogue row as the add-medicine form uses it."""

    id: int
    key: str  # stored on the medicine as its catalogue_code: "PMBJP:23"
    composition: str  # what goes in the medicine's generic composition
    form: str
    unit: str
    pack_size: int
    pack: str
    source: str


def _entry(row: GenericDrug) -> Entry:
    composition = row.name if not row.strength else f"{row.name} {row.form} {row.strength}"
    return Entry(
        id=row.id, key=f"{row.source}:{row.code}" if row.source else "",
        composition=composition, form=row.form, unit=row.unit or "piece",
        pack_size=row.pack_size, pack=row.pack, source=row.source,
    )  # fmt: skip


def search(session: Session, text: str, limit: int = 10) -> list[Entry]:
    """Catalogue rows whose composition, form and strength contain every word typed, in any
    order ("amox 500", "500 amoxy"). Shorter names first: the plainest match is usually right."""
    words = text.lower().split()
    if not words:
        return []
    haystack = func.lower(GenericDrug.name + " " + GenericDrug.form + " " + GenericDrug.strength)
    query = select(GenericDrug)
    for word in words[:6]:
        query = query.where(haystack.contains(word, autoescape=True))
    query = query.order_by(func.length(GenericDrug.name), GenericDrug.name).limit(limit)
    return [_entry(row) for row in session.scalars(query)]


def get(session: Session, row_id: int) -> Entry | None:
    row = session.get(GenericDrug, row_id)
    return _entry(row) if row is not None else None
