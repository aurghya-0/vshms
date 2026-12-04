"""C2 spike: does an encrypted SQLite database work with SQLAlchemy and our backup code?

    uv sync --extra encrypted && uv run python spikes/sqlcipher_spike.py

Checks: create and reopen with the right key, refusal with a wrong key, the file is not plain
SQLite, rekeying, and SQLite's online backup API between two encrypted files (what
core/backup.py relies on). Keys here are synthetic.
"""

import sys
import tempfile
from pathlib import Path

import sqlcipher3
from sqlalchemy import create_engine, event, text

KEY = "spike-key-synthetic"
WRONG = "not-the-key"
checks: list[tuple[str, bool]] = []


def check(name: str, ok: bool) -> None:
    checks.append((name, ok))
    print(("ok   " if ok else "FAIL ") + name)


def engine(path: Path, key: str):  # type: ignore[no-untyped-def]
    eng = create_engine(f"sqlite:///{path}", module=sqlcipher3)

    @event.listens_for(eng, "connect")
    def set_key(dbapi, _record):  # type: ignore[no-untyped-def]
        dbapi.execute(f"PRAGMA key = '{key}'")

    return eng


def main() -> int:
    folder = Path(tempfile.mkdtemp())
    path = folder / "spike.db"
    with engine(path, KEY).begin() as c:
        c.execute(text("create table t (x integer)"))
        c.execute(text("insert into t values (1)"))
    with engine(path, KEY).connect() as c:
        check("reopen with the right key", c.execute(text("select x from t")).scalar() == 1)
    try:
        with engine(path, WRONG).connect() as c:
            c.execute(text("select x from t"))
        check("wrong key refused", False)
    except Exception:
        check("wrong key refused", True)
    check("file header is not plain SQLite", path.read_bytes()[:16] != b"SQLite format 3\x00")

    source = sqlcipher3.connect(str(path))
    source.execute(f"PRAGMA key = '{KEY}'")
    copy = folder / "copy.db"
    target = sqlcipher3.connect(str(copy))
    target.execute(f"PRAGMA key = '{KEY}'")
    source.backup(target)
    check(
        "online backup between encrypted files",
        target.execute("select x from t").fetchone() == (1,),
    )
    check("backup is encrypted", copy.read_bytes()[:16] != b"SQLite format 3\x00")
    target.close()
    check("integrity_check on the backup", _integrity(copy))

    source.execute("PRAGMA rekey = 'new-key-synthetic'")
    source.close()
    again = sqlcipher3.connect(str(path))
    again.execute("PRAGMA key = 'new-key-synthetic'")
    check("rekey works", again.execute("select x from t").fetchone() == (1,))
    return 0 if all(ok for _, ok in checks) else 1


def _integrity(path: Path) -> bool:
    conn = sqlcipher3.connect(str(path))
    conn.execute(f"PRAGMA key = '{KEY}'")
    return conn.execute("pragma integrity_check").fetchone() == ("ok",)


if __name__ == "__main__":
    sys.exit(main())
