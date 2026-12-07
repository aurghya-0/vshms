"""A word index over the medicine catalogue, so a search takes milliseconds, not a scan of a
quarter of a million rows.

``ref_drug_index`` is an SQLite FTS5 table holding each catalogue row's ``search`` text under the
row's id. It is derived data: rebuilt from ``ref_generic_drug`` whenever the catalogue is loaded,
never edited, never synced, and not in the models or migrations (``migrations/env.py`` leaves it
out of comparisons). Where FTS5 is not available (another database, or an SQLite built without
it) there is no index and the catalogue search falls back to matching the ``search`` column.
"""

import logging

from sqlalchemy import text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

TABLE = "ref_drug_index"  # written out in full in the SQL below
log = logging.getLogger("vshms.masters")


def rebuild(session: Session) -> bool:
    """Build the index afresh from the catalogue. Returns False where FTS5 is not available.
    Runs in the caller's transaction; the caller commits."""
    if session.get_bind().dialect.name != "sqlite":
        return False
    try:
        with session.begin_nested():
            session.execute(text("DROP TABLE IF EXISTS ref_drug_index"))
            # unicode61 splits on punctuation like the search column; the prefix indexes make
            # a one, two or three letter word as quick as a whole one.
            session.execute(text(
                "CREATE VIRTUAL TABLE ref_drug_index USING fts5(search, tokenize='unicode61', "
                "prefix='1 2 3')"
            ))  # fmt: skip
            session.execute(text(
                "INSERT INTO ref_drug_index (rowid, search) SELECT id, search FROM ref_generic_drug"
            ))  # fmt: skip
    except DatabaseError as error:  # no FTS5 in this SQLite: search without the index
        log.warning("the medicine catalogue index is not available: %s", type(error).__name__)
        return False
    return True


def available(session: Session) -> bool:
    if session.get_bind().dialect.name != "sqlite":
        return False
    found = session.execute(
        text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :name"),
        {"name": TABLE},
    ).first()
    return found is not None


def match_query(words: list[str]) -> str:
    """Every word as the start of a word: '"amox"* AND "500"*'. Words are letters and digits
    only (``loader.search_words``), so nothing in them can change the query."""
    return " AND ".join(f'"{word}"*' for word in words)
