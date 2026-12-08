"""The medicine catalogue shipped with the app: generic and branded medicines to pick from when
adding a medicine to stock, so the brand, composition, form and pack are not typed by hand.

The files ``data/drugs.csv`` (generics) and ``data/brands.csv.gz`` (brands) are loaded into
``ref_generic_drug`` the first time the catalogue is searched, and again whenever a new app
version ships a changed file (their SHA-256 is kept on the ``drugs`` dataset). Loading at first
use, not at start-up, keeps start-up fast; the rows go in with one bulk insert, so the quarter of
a million brands take seconds.

Sources and licence: see ``data/SOURCE.md``. The catalogue never supplies MRP, HSN code, GST rate
or drug schedule: the hospital sets MRP when stock is received, and the pharmacist sets the
legal values on the medicine.
"""

import functools
import hashlib
import itertools
import logging
import threading
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import and_, case, column, delete, func, insert, select, table
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vshms.masters import drug_index, loader
from vshms.masters.models import Dataset, GenericDrug

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_FILE = DATA_DIR / "drugs.csv"
BRANDS_FILE = DATA_DIR / "brands.csv.gz"
DATA_FILES = (DATA_FILE, BRANDS_FILE)
DATASET = "drugs"
BRAND = "BRAND"  # the source of the brand list's rows
SOURCE = (
    "Shipped with VSHMS: Pradhan Mantri Bhartiya Janaushadhi Pariyojana (PMBJP) list of 2110 "
    "generic medicines till 31.12.2025 (PIB annexure, February 2026), the National List of "
    "Essential Medicines 2022 (Ministry of Health and Family Welfare), and a brand list supplied "
    "by the project owner on 07-12-2026. See data/SOURCE.md."
)
LICENCE = (
    "Government of India publications, reproduced with attribution; redistribution in VSHMS "
    "confirmed by the project owner on 05-12-2026. Brand list: the project owner's own "
    "compilation, redistribution in VSHMS confirmed by them on 07-12-2026."
)

Paths = Path | Sequence[Path]


def _files(paths: Paths | None) -> list[Path]:
    if paths is None:  # looked up at each call, so tests can ship a smaller catalogue
        paths = DATA_FILES
    return [paths] if isinstance(paths, Path) else list(paths)


def file_checksum(paths: Paths | None = None) -> str:
    """SHA-256 of the files' bytes in turn (for one file, simply that file's SHA-256). Worked
    out once per file version in this process, not at every search."""
    files = _files(paths)
    return _checksum(tuple((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in files))


@functools.lru_cache(maxsize=8)
def _checksum(files: tuple[tuple[str, int, int], ...]) -> str:
    digest = hashlib.sha256()
    for name, _size, _changed in files:
        with Path(name).open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    return digest.hexdigest()


# One load at a time in this process. Searches typed while the catalogue loads (some seconds)
# do not start loads of their own: each would hold the whole list in memory at once, and they
# would fight over the database's write lock. A lock, not an engine, session or setting.
_loading = threading.Lock()
CHUNK = 5000  # rows inserted at a time, so the brand list is never held in memory whole


def loading() -> bool:
    """Whether the catalogue is being loaded right now (search shows what is there so far)."""
    return _loading.locked()


def ensure_loaded(session: Session, now: datetime, paths: Paths | None = None) -> bool:
    """Load the shipped catalogue if it is not loaded yet or a file has changed. Returns True
    if it loaded; False if there was nothing to do or another load is under way. The shipped
    rows replace those of the same sources (PMBJP, NLEM 2022, BRAND); a file loaded by hand with
    ``vshms masters load drugs`` under another source is kept. Medicines already in stock keep
    their own copy of what was picked, so nothing else changes. A bad row anywhere loads
    nothing: every row is checked before the first is written. The rows then go in a batch at a
    time, each committed, so a bill or a consultation saved meanwhile waits for one batch at
    most (SQLite has one writer; a save gives up after 5 s). Searches meanwhile see what is in
    so far. A load cut short (the app closed) is done again at the next start: the file's
    checksum is recorded only at the end."""
    files = [path for path in _files(paths) if path.exists()]
    if not files:
        return False
    checksum = file_checksum(files)
    record = session.get(Dataset, DATASET)
    if record is not None and record.checksum == checksum:
        return False
    if not _loading.acquire(blocking=False):
        return False
    try:
        return _load(session, now, files, checksum)
    finally:
        _loading.release()


def load_in_background(
    session_factory: Callable[[], Session], clock: Callable[[], datetime]
) -> threading.Thread:
    """Load the catalogue on its own thread when the app starts (owner's decision, 08-12-2026),
    so the first medicine search finds it ready instead of starting the load itself."""

    def run() -> None:
        try:
            with session_factory() as session:
                if ensure_loaded(session, clock()):
                    log.info("medicine catalogue loaded")
        except Exception as error:  # the next search tries again
            log.error("loading the medicine catalogue failed: %s", type(error).__name__)

    thread = threading.Thread(target=run, name="vshms-catalogue", daemon=True)
    thread.start()
    return thread


def _load(session: Session, now: datetime, files: list[Path], checksum: str) -> bool:
    record = session.get(Dataset, DATASET)
    if record is not None and record.checksum == checksum:  # loaded while we waited
        return False
    for path in files:  # check every row first: a bad row raises MastersError, nothing written
        with loader.open_csv(path) as handle:
            for _ in loader.iter_parsed(DATASET, handle):
                pass
    cleared: set[str] = set()
    count = 0
    try:
        for path in files:
            with loader.open_csv(path) as handle:
                for chunk in itertools.batched(loader.iter_parsed(DATASET, handle), CHUNK):
                    # A reference table, not synced: every computer loads the same files (rules
                    # 3 and 4 are about synced records), so replacing its rows is safe. A
                    # source's old rows go before the first of its new ones.
                    for source in {row["source"] for row in chunk} - cleared:
                        session.execute(delete(GenericDrug).where(GenericDrug.source == source))
                        cleared.add(source)
                    session.execute(insert(GenericDrug), list(chunk))
                    session.commit()
                    count += len(chunk)
        drug_index.rebuild_in_steps(session)
        record = loader.record_load(
            session, DATASET, source=SOURCE, licence=LICENCE, now=now,
            detail={"inserted": count},
        )  # fmt: skip
        record.checksum = checksum
        session.commit()
    except loader.MastersError:
        session.rollback()  # cannot happen after the check above; kept as a guard
        raise
    except IntegrityError:  # another computer process loaded it at the same moment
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
    brand: str = ""  # the medicine's name for a branded one: "Crocin 500 Tablet"
    maker: str = ""


def _entry(row: GenericDrug) -> Entry:
    composition = row.name if not row.strength else f"{row.name} {row.form} {row.strength}"
    return Entry(
        id=row.id, key=f"{row.source}:{row.code}" if row.source else "",
        composition=composition, form=row.form, unit=row.unit or "piece",
        pack_size=row.pack_size, pack=row.pack, source=row.source, brand=row.brand,
        maker=row.maker,
    )  # fmt: skip


def search(
    session: Session, text: str, limit: int = 10, *, leave_out: Collection[str] = ()
) -> list[Entry]:
    """Catalogue rows where every word typed starts a word of the brand, composition, form,
    strength or maker, in any order ("amox 500", "500 amoxy", "dolo 650", "cipla azithro").
    First the brands whose own name has every word, then brands starting with the first word,
    then generics, then the rest; shorter names first, as the plainest match is usually
    right. ``leave_out``: entry keys not to list (medicines the hospital has already added).
    Uses the word index (``drug_index``) where there is one, else the ``search`` column."""
    words = loader.search_words(text)[:6]  # letters and digits only: no LIKE wildcards
    if not words:
        return []
    query = select(GenericDrug)
    if drug_index.available(session):
        index = table(drug_index.TABLE, column("rowid"))
        matched = select(index.c.rowid).where(
            sql_text("ref_drug_index MATCH :words").bindparams(words=drug_index.match_query(words))
        )
        query = query.where(GenericDrug.id.in_(matched))
    else:
        for word in words:
            query = query.where(GenericDrug.search.like(f"% {word}%"))
    if leave_out:
        query = query.where((GenericDrug.source + ":" + GenericDrug.code).not_in(list(leave_out)))
    brand = " " + func.lower(GenericDrug.brand)
    whole_brand = and_(*(brand.like(f"% {word}%") for word in words))
    rank = case(
        (and_(GenericDrug.brand != "", whole_brand), 0),  # "pan 40" -> PAN 40 Tablet
        (func.lower(GenericDrug.brand).like(f"{words[0]}%"), 1),  # then Pantop 40
        (GenericDrug.source != BRAND, 2),  # then the generics
        else_=3,
    )
    shown = case((GenericDrug.brand != "", GenericDrug.brand), else_=GenericDrug.name)
    query = query.order_by(rank, func.length(shown), shown, GenericDrug.id).limit(limit)
    return [_entry(row) for row in session.scalars(query)]


def get(session: Session, row_id: int) -> Entry | None:
    row = session.get(GenericDrug, row_id)
    return _entry(row) if row is not None else None
