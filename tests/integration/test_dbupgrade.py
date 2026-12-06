"""The database is brought up to date at start-up (vshms.dbupgrade), with a copy taken first
whenever there are records to protect. Synthetic data only."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import text

from vshms import dbupgrade
from vshms.config import Settings
from vshms.core import backup
from vshms.db import make_engine

NOW = datetime(2026, 12, 6, 4, 30, tzinfo=UTC)
OLDER = "e1a5c4d7f6b8"  # the version before the OPD consultation tables


def tables(settings: Settings) -> set[str]:
    engine = make_engine(settings)
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        found = {row[0] for row in rows}
    engine.dispose()
    return found


def test_a_new_database_is_created_at_the_newest_version_without_a_copy(
    settings: Settings,
) -> None:
    result = dbupgrade.upgrade(settings, now=NOW)

    assert result.before is None and result.after == dbupgrade.head(settings)
    assert result.snapshot is None and result.changed
    assert {"patient", "opd_consult", "alembic_version"} <= tables(settings)


def test_an_up_to_date_database_is_left_alone(settings: Settings) -> None:
    dbupgrade.upgrade(settings, now=NOW)

    again = dbupgrade.upgrade(settings, now=NOW)

    assert not again.changed and again.snapshot is None
    assert backup.list_snapshots(settings.backup_dir) == []


def test_an_older_database_is_copied_then_updated(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    command.upgrade(dbupgrade.alembic_config(settings), OLDER)
    assert "opd_consult" not in tables(settings)

    result = dbupgrade.upgrade(settings, now=NOW)

    assert result.before == OLDER and result.after == dbupgrade.head(settings)
    assert "opd_consult" in tables(settings)
    assert result.snapshot is not None
    copy = backup.verify_snapshot(result.snapshot)
    assert copy.path.parent == settings.backup_dir


def test_a_database_not_made_by_vshms_is_refused_and_untouched(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    engine = make_engine(settings)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE something_else (id INTEGER)"))
    engine.dispose()

    with pytest.raises(dbupgrade.UpgradeError, match="was not made by this program"):
        dbupgrade.upgrade(settings, now=NOW)

    assert tables(settings) == {"something_else"}


def test_a_failed_update_names_the_copy_to_restore(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.data_dir.mkdir(parents=True)
    command.upgrade(dbupgrade.alembic_config(settings), OLDER)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(dbupgrade.command, "upgrade", broken)

    with pytest.raises(dbupgrade.UpgradeError, match="A copy from before is in") as caught:
        dbupgrade.upgrade(settings, now=NOW)

    assert len(backup.list_snapshots(settings.backup_dir)) == 1
    assert "disk full" not in str(caught.value)  # the reason goes to the log, not the screen


def test_the_migrations_are_found_next_to_the_installed_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dbupgrade.sys, "_MEIPASS", str(tmp_path), raising=False)

    assert dbupgrade.migrations_dir() == tmp_path / "migrations"


def test_the_launcher_updates_the_database_before_starting(settings: Settings) -> None:
    from desktop import launcher

    told: list[str] = []

    ok = launcher.prepare_database(settings, tell=told.append, now=lambda: NOW)

    assert ok and told == []
    assert "opd_consult" in tables(settings)


def test_the_launcher_stops_and_explains_in_the_hospital_language(tmp_path: Path) -> None:
    from desktop import launcher

    settings = Settings(data_dir=tmp_path / "data", default_language="hi")
    settings.data_dir.mkdir(parents=True)
    engine = make_engine(settings)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE something_else (id INTEGER)"))
    engine.dispose()
    told: list[str] = []

    ok = launcher.prepare_database(settings, tell=told.append, now=lambda: NOW)

    assert not ok and len(told) == 1
    assert str(settings.data_dir) in told[0]
