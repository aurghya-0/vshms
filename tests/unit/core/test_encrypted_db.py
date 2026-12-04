"""Encrypted database (task C2): the engine, backup, verify and restore with a key."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, text

from vshms.config import Settings
from vshms.core import accounts, backup
from vshms.db import Base, make_engine, make_session_factory, raw_connect

pytest.importorskip("sqlcipher3")

KEY = "ab" * 32  # synthetic
OTHER = "cd" * 32
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


def settings(tmp_path: Path, key: str = KEY) -> Settings:
    return Settings(data_dir=tmp_path / "data", database_key=key)


def make_db(tmp_path: Path) -> Settings:
    cfg = settings(tmp_path)
    import vshms.sync.outbox  # noqa: F401

    engine = make_engine(cfg)
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as session:
        accounts.create_user(session, username="enc", full_name="Enc", role_codes=[])
        session.commit()
    engine.dispose()
    return cfg


def test_the_file_is_encrypted_and_readable_only_with_the_key(tmp_path: Path) -> None:
    cfg = make_db(tmp_path)
    db = cfg.data_dir / "vshms.db"

    assert db.read_bytes()[:16] != b"SQLite format 3\x00"
    engine = make_engine(cfg)
    with make_session_factory(engine)() as session:
        assert session.scalars(select(accounts.User.username)).all() == ["enc"]
    engine.dispose()
    wrong = make_engine(settings(tmp_path, OTHER))
    with pytest.raises(Exception, match=r"not a database|encrypted"), wrong.connect() as conn:
        conn.execute(text("select 1 from core_user"))
    wrong.dispose()


def test_a_key_that_is_not_64_hex_digits_is_refused() -> None:
    with pytest.raises(ValueError):
        Settings(database_key="short")
    with pytest.raises(ValueError, match="64 hex"):
        raw_connect(":memory:", "zz" * 32)


def test_backup_verify_and_restore_work_on_an_encrypted_database(tmp_path: Path) -> None:
    cfg = make_db(tmp_path)
    db = cfg.data_dir / "vshms.db"

    snap = backup.create_snapshot(db, tmp_path / "b", now=NOW, key=KEY)
    backup.verify_snapshot(snap.path, key=KEY)
    assert snap.path.read_bytes()[:16] != b"SQLite format 3\x00"
    with pytest.raises(backup.BackupError):
        backup.verify_snapshot(snap.path, key=OTHER)

    engine = make_engine(cfg)
    with make_session_factory(engine)() as session:
        session.execute(text("delete from core_user"))
        session.commit()
    engine.dispose()
    backup.restore(snap.path, db, now=NOW, key=KEY)
    engine = make_engine(cfg)
    with make_session_factory(engine)() as session:
        assert session.scalars(select(accounts.User.username)).all() == ["enc"]
    engine.dispose()
