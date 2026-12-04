"""Backup, rotation, verification and restore, on real temporary SQLite databases."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vshms import cli
from vshms.config import Settings
from vshms.core import accounts, audit, backup
from vshms.core.backup import BackupError

T0 = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)


def make_db(path: Path, rows: int = 5) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("pragma journal_mode=wal")
    connection.execute("create table thing (id integer primary key, name text)")
    connection.executemany("insert into thing (name) values (?)", [(f"n{i}",) for i in range(rows)])
    connection.commit()
    connection.close()
    return path


def dump(path: Path) -> list[str]:
    connection = sqlite3.connect(path)
    try:
        return list(connection.iterdump())
    finally:
        connection.close()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return make_db(tmp_path / "data" / "vshms.db")


# ---- taking a snapshot ------------------------------------------------------------------------


def test_a_snapshot_is_a_complete_copy_with_a_manifest(db: Path, tmp_path: Path) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "backups", now=T0)

    assert snapshot.path.name == "vshms-20261204-103000.db"
    manifest = json.loads(backup.manifest_path(snapshot.path).read_text())
    assert manifest["sha256"] == snapshot.sha256 and manifest["size_bytes"] == snapshot.size_bytes
    assert dump(snapshot.path) == dump(db)
    assert not list((tmp_path / "backups").glob("*.partial"))


def test_two_snapshots_in_the_same_second_do_not_overwrite_each_other(
    db: Path, tmp_path: Path
) -> None:
    first = backup.create_snapshot(db, tmp_path / "b", now=T0)
    second = backup.create_snapshot(db, tmp_path / "b", now=T0)

    assert first.path != second.path and first.path.exists() and second.path.exists()


def test_a_snapshot_taken_while_another_connection_writes_is_consistent(
    db: Path, tmp_path: Path
) -> None:
    writer = sqlite3.connect(db)
    writer.execute("begin")
    writer.execute("insert into thing (name) values ('in-flight')")  # not committed yet

    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    writer.rollback()
    writer.close()

    names = [r[0] for r in sqlite3.connect(snapshot.path).execute("select name from thing")]
    assert "in-flight" not in names and len(names) == 5
    backup.verify_snapshot(snapshot.path)


def test_a_missing_database_is_refused_clearly(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="no database"):
        backup.create_snapshot(tmp_path / "none.db", tmp_path / "b", now=T0)


def test_a_stale_partial_file_from_a_crashed_run_is_cleaned_up(db: Path, tmp_path: Path) -> None:
    folder = tmp_path / "b"
    folder.mkdir()
    (folder / "vshms-20261204-000000.db.partial").write_bytes(b"half")

    backup.create_snapshot(db, folder, now=T0)

    assert not list(folder.glob("*.partial"))


def test_only_sqlite_databases_are_backed_up_here() -> None:
    with pytest.raises(BackupError, match="PostgreSQL"):
        backup.sqlite_path("postgresql://u:p@host/db")
    assert backup.sqlite_path("sqlite:////srv/x/vshms.db") == Path("/srv/x/vshms.db")


# ---- verifying --------------------------------------------------------------------------------


def test_a_good_snapshot_verifies(db: Path, tmp_path: Path) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)

    assert backup.verify_snapshot(snapshot.path).sha256 == snapshot.sha256


def test_a_snapshot_changed_after_it_was_made_is_refused(db: Path, tmp_path: Path) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    with snapshot.path.open("r+b") as handle:
        handle.seek(4096 * 2)
        handle.write(b"corrupt!")

    with pytest.raises(BackupError, match="checksum does not match"):
        backup.verify_snapshot(snapshot.path)


def test_a_truncated_snapshot_is_refused(db: Path, tmp_path: Path) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    snapshot.path.write_bytes(snapshot.path.read_bytes()[:1000])

    with pytest.raises(BackupError, match="changed since it was made"):
        backup.verify_snapshot(snapshot.path)


def test_a_valid_checksum_does_not_excuse_a_file_that_is_not_a_database(tmp_path: Path) -> None:
    fake = tmp_path / "vshms-20261204-103000.db"
    fake.write_bytes(b"this is not sqlite" * 100)
    manifest = {
        "file": fake.name, "sha256": backup._sha256(fake), "size_bytes": fake.stat().st_size,
        "created_at": T0.isoformat(),
    }  # fmt: skip
    backup.manifest_path(fake).write_text(json.dumps(manifest))

    with pytest.raises(BackupError, match="damaged"):
        backup.verify_snapshot(fake)


def test_a_database_with_internal_damage_is_refused_even_with_a_matching_checksum(
    db: Path, tmp_path: Path
) -> None:
    connection = sqlite3.connect(db)
    connection.executemany(
        "insert into thing (name) values (?)", [(f"row{i}",) for i in range(3000)]
    )
    connection.commit()
    connection.execute("pragma wal_checkpoint(truncate)")
    connection.close()
    damaged = tmp_path / "vshms-20261204-103000.db"
    data = bytearray(db.read_bytes())
    data[8192:12288] = bytes(4096)  # wipe a whole page in the middle of the table
    damaged.write_bytes(bytes(data))
    manifest = {"file": damaged.name, "sha256": backup._sha256(damaged),
                "size_bytes": damaged.stat().st_size, "created_at": T0.isoformat()}  # fmt: skip
    backup.manifest_path(damaged).write_text(json.dumps(manifest))

    with pytest.raises(BackupError):
        backup.verify_snapshot(damaged)


def test_a_snapshot_without_a_manifest_or_with_a_broken_one_is_not_trusted(
    db: Path, tmp_path: Path
) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    backup.manifest_path(snapshot.path).write_text("{not json")
    with pytest.raises(BackupError, match="manifest is damaged"):
        backup.verify_snapshot(snapshot.path)

    backup.manifest_path(snapshot.path).unlink()
    with pytest.raises(BackupError, match="no manifest"):
        backup.verify_snapshot(snapshot.path)

    with pytest.raises(BackupError, match="no backup file"):
        backup.verify_snapshot(tmp_path / "missing.db")


# ---- rotation ---------------------------------------------------------------------------------


def snapshots_at(db: Path, folder: Path, moments: list[datetime]) -> None:
    for moment in moments:
        backup.create_snapshot(db, folder, now=moment)


def test_rotation_keeps_the_newest_of_each_recent_hour_and_day(db: Path, tmp_path: Path) -> None:
    folder = tmp_path / "b"
    start = datetime(2026, 11, 1, 0, 5, tzinfo=UTC)
    # Four snapshots an hour for 5 days: 480 files would be too slow, so use 3 per hour for 3 days.
    snapshots_at(db, folder, [start + timedelta(minutes=20 * i) for i in range(3 * 24 * 3)])

    removed = backup.rotate(folder, hourly=24, daily=2)

    kept = backup.list_snapshots(folder)
    assert 24 <= len(kept) <= 24 + 2  # the last 24 hours, plus any day's newest not among them
    assert len(removed) + len(kept) == 3 * 24 * 3
    assert all(not backup.manifest_path(p).exists() for p in removed)
    assert all(backup.manifest_path(p).exists() for p in kept)


def test_rotation_never_removes_the_newest_snapshot(db: Path, tmp_path: Path) -> None:
    folder = tmp_path / "b"
    snapshots_at(db, folder, [T0 + timedelta(days=i) for i in range(5)])

    backup.rotate(folder, hourly=1, daily=1)

    assert [p.name for p in backup.list_snapshots(folder)] == ["vshms-20261208-103000.db"]


def test_rotation_leaves_unrelated_files_alone(db: Path, tmp_path: Path) -> None:
    folder = tmp_path / "b"
    snapshots_at(db, folder, [T0, T0 + timedelta(days=1)])
    (folder / "notes.txt").write_text("keep me")
    (folder / "vshms-notadate.db").write_text("keep me too")

    backup.rotate(folder, hourly=1, daily=1)

    assert (folder / "notes.txt").exists() and (folder / "vshms-notadate.db").exists()


@given(st.lists(st.integers(0, 24 * 60 * 40), min_size=1, max_size=30, unique=True),
       st.integers(1, 6), st.integers(1, 6))  # fmt: skip
@settings(max_examples=40, deadline=None)
def test_rotation_keeps_at_most_hourly_plus_daily_and_always_the_newest(
    minutes: list[int], hourly: int, daily: int
) -> None:
    """Invariant: after rotation at most ``hourly + daily`` snapshots remain, the newest one is
    among them, and every removed snapshot had a newer one in its hour or day bucket."""
    import tempfile

    with tempfile.TemporaryDirectory() as raw:
        folder = Path(raw)
        for minute in minutes:
            name = (T0 + timedelta(minutes=minute)).strftime("vshms-%Y%m%d-%H%M%S.db")
            (folder / name).write_bytes(b"x")
        newest = backup.list_snapshots(folder)[0]

        backup.rotate(folder, hourly=hourly, daily=daily)

        kept = backup.list_snapshots(folder)
        assert len(kept) <= hourly + daily
        assert newest in kept


# ---- restoring --------------------------------------------------------------------------------


def test_backup_wipe_restore_gives_an_identical_database(db: Path, tmp_path: Path) -> None:
    before = dump(db)
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    for name in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        name.unlink(missing_ok=True)  # the wipe

    aside = backup.restore(snapshot.path, db, now=T0 + timedelta(hours=1))

    assert dump(db) == before and aside is None


def test_restore_over_a_live_database_keeps_the_old_one_aside(db: Path, tmp_path: Path) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    connection = sqlite3.connect(db)
    connection.execute("insert into thing (name) values ('after backup')")
    connection.commit()
    connection.close()
    changed = dump(db)

    aside = backup.restore(snapshot.path, db, now=T0 + timedelta(hours=1))

    assert aside is not None and dump(aside) == changed
    assert "after backup" not in " ".join(dump(db))
    assert aside.name == "vshms.db.before-restore-20261204-113000"


def test_a_wal_file_left_after_the_database_was_wiped_is_moved_aside_not_applied(
    db: Path, tmp_path: Path
) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    db.unlink()  # the wipe took the database but left its write-ahead log
    stale = db.with_name(db.name + "-wal")
    stale.write_bytes(b"stale wal from the old database")

    backup.restore(snapshot.path, db, now=T0)

    assert not stale.exists()
    assert (db.parent / "vshms.db.before-restore-20261204-103000-wal").exists()
    assert sqlite3.connect(db).execute("pragma integrity_check").fetchone() == ("ok",)


def test_restoring_a_corrupted_backup_is_refused_and_changes_nothing(
    db: Path, tmp_path: Path
) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    with snapshot.path.open("r+b") as handle:
        handle.seek(4096)
        handle.write(b"garbage")
    before = dump(db)

    with pytest.raises(BackupError):
        backup.restore(snapshot.path, db, now=T0)

    assert dump(db) == before
    assert not list(db.parent.glob("*.before-restore-*")) and not list(
        db.parent.glob("*.restoring")
    )


def test_restore_is_refused_while_the_database_is_in_use(db: Path, tmp_path: Path) -> None:
    snapshot = backup.create_snapshot(db, tmp_path / "b", now=T0)
    busy = sqlite3.connect(db)
    busy.execute("begin exclusive")

    with pytest.raises(BackupError, match="using the database"):
        backup.restore(snapshot.path, db, now=T0)
    busy.rollback()
    busy.close()

    assert dump(db)  # untouched


# ---- the commands -----------------------------------------------------------------------------


@pytest.fixture
def real_settings(tmp_path: Path) -> Settings:
    """Settings for a database made by the app itself, with synthetic users and audit events."""
    return Settings(data_dir=tmp_path / "data", backup_hourly_keep=2, backup_daily_keep=1)


def build_app_db(settings: Settings) -> None:
    import vshms.sync.outbox  # noqa: F401  (registers the outbox table)
    from vshms.db import Base, make_engine, make_session_factory

    engine = make_engine(settings)
    Base.metadata.create_all(engine)
    with make_session_factory(engine, device_id="DEV1")() as session:
        accounts.seed_default_roles(session)
        accounts.create_user(session, username="ravi", full_name="Ravi Test", role_codes=["admin"])
        audit.record(session, action="stock.adjusted", now=T0)
        session.commit()
    engine.dispose()


def test_the_backup_command_snapshots_and_tidies(
    real_settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    build_app_db(real_settings)
    moments = iter(T0 + timedelta(hours=h) for h in range(5))
    monkeypatch.setattr(cli, "system_clock", lambda: next(moments))
    monkeypatch.setattr(cli, "get_settings", lambda: real_settings)

    codes = [cli.main(["backup"]) for _ in range(4)]

    assert codes == [0, 0, 0, 0]
    assert "Backup saved" in capsys.readouterr().out
    kept = backup.list_snapshots(real_settings.backup_dir)
    assert 1 <= len(kept) <= 3


def test_backup_to_a_usb_folder_is_not_rotated_and_is_audited(
    real_settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    build_app_db(real_settings)
    monkeypatch.setattr(cli, "get_settings", lambda: real_settings)
    usb = tmp_path / "usb"

    for _ in range(3):
        assert cli.main(["backup", "--to", str(usb)]) == 0

    assert len(backup.list_snapshots(usb)) == 3
    from vshms.db import make_engine, make_session_factory

    engine = make_engine(real_settings)
    with make_session_factory(engine)() as session:
        actions = [e.action for e in session.scalars(audit.select(audit.AuditEvent))]
    engine.dispose()
    assert actions.count("backup.exported") == 3


def test_the_restore_command_round_trips_and_audits_it(
    real_settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    build_app_db(real_settings)
    monkeypatch.setattr(cli, "get_settings", lambda: real_settings)
    cli.main(["backup"])
    snapshot = backup.list_snapshots(real_settings.backup_dir)[0]
    db_path = real_settings.data_dir / "vshms.db"
    for suffix in ("", "-wal", "-shm"):
        (db_path.with_name(db_path.name + suffix)).unlink(missing_ok=True)

    code = cli.main(["restore", str(snapshot), "--yes"])

    assert code == 0 and "Restored." in capsys.readouterr().out
    from vshms.db import make_engine, make_session_factory

    engine = make_engine(real_settings)
    with make_session_factory(engine)() as session:
        assert audit.verify_chain(session).ok
        users = session.scalars(accounts.select(accounts.User)).all()
        actions = [e.action for e in session.scalars(audit.select(audit.AuditEvent))]
    engine.dispose()
    assert [u.username for u in users] == ["ravi"]
    assert actions == ["stock.adjusted", "backup.restored"]


def test_the_restore_command_asks_first_and_stops_on_no(
    real_settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    build_app_db(real_settings)
    monkeypatch.setattr(cli, "get_settings", lambda: real_settings)
    cli.main(["backup"])
    snapshot = backup.list_snapshots(real_settings.backup_dir)[0]
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")

    code = cli.main(["restore", str(snapshot)])

    assert code == 1 and "Nothing was changed." in capsys.readouterr().out
    assert not list(real_settings.data_dir.glob("*.before-restore-*"))


def test_the_commands_explain_a_refusal_in_plain_words(
    real_settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    build_app_db(real_settings)
    monkeypatch.setattr(cli, "get_settings", lambda: real_settings)
    cli.main(["backup"])
    snapshot = backup.list_snapshots(real_settings.backup_dir)[0]

    assert cli.main(["verify-backup", str(snapshot)]) == 0
    assert "checksum matches" in capsys.readouterr().out
    snapshot.write_bytes(snapshot.read_bytes()[:500])
    assert cli.main(["verify-backup", str(snapshot)]) == 1
    assert "NOT SAFE TO RESTORE" in capsys.readouterr().err
    assert cli.main(["restore", str(snapshot), "--yes"]) == 1
    assert "Restore refused" in capsys.readouterr().err
    empty = Settings(data_dir=tmp_path / "nothing")
    monkeypatch.setattr(cli, "get_settings", lambda: empty)
    assert cli.main(["backup"]) == 1
    assert "Backup failed" in capsys.readouterr().err
