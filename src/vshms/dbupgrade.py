"""Bring the database up to this version of VSHMS at start-up (the installed program, run.ps1).

An install that is updated runs new code against an older database: the new tables and
columns must be added first. A database that already holds records is snapshotted into the
backups folder before anything changes, so a failed update can be undone with
``vshms restore``. A database that is already up to date is left alone and nothing is copied.
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from vshms.config import Settings
from vshms.core import backup
from vshms.db import make_engine


def _(text: str) -> str:  # marks a message for extraction; the launcher translates it
    return text


# Shown by the desktop launcher when its local server does not answer. Kept here, inside the
# package, so the message is extracted for translation with the rest.
START_FAILED = _("VSHMS could not start. Close it and try again.")


class UpgradeError(Exception):
    """The database could not be brought up to date. ``message`` is an English msgid with
    ``%(name)s`` places, so the launcher can show it in the hospital's language."""

    def __init__(self, message: str, **values: str) -> None:
        super().__init__(message % values)
        self.message = message
        self.values = values

    def words(self, translate: Callable[[str], str]) -> str:
        return translate(self.message) % self.values


@dataclass(frozen=True)
class Upgraded:
    before: str | None  # the database's version before; None for a new database
    after: str
    snapshot: Path | None  # the copy taken first, when there were records to protect

    @property
    def changed(self) -> bool:
        return self.before != self.after


def migrations_dir() -> Path:
    """The migration scripts: bundled next to the program when installed, else in the repo."""
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle is not None:
        return Path(bundle) / "migrations"
    return Path(__file__).resolve().parents[2] / "migrations"


def alembic_config(settings: Settings) -> Config:
    """Alembic set up for ``settings``' database, without reading alembic.ini (whose logging
    set-up would replace the program's own)."""
    config = Config()
    config.set_main_option("script_location", str(migrations_dir()))
    config.attributes["settings"] = settings  # migrations/env.py uses these, not get_settings()
    return config


def head(settings: Settings) -> str:
    found = ScriptDirectory.from_config(alembic_config(settings)).get_current_head()
    if found is None:
        raise UpgradeError(_("This copy of VSHMS is incomplete. Install it again."))
    return found


def current(settings: Settings) -> tuple[str | None, bool]:
    """The database's version, and whether it has any tables at all."""
    engine = make_engine(settings)
    try:
        with engine.connect() as connection:
            version = MigrationContext.configure(connection).get_current_revision()
            has_tables = bool(inspect(connection).get_table_names())
    finally:
        engine.dispose()
    return version, has_tables


def upgrade(settings: Settings, *, now: datetime) -> Upgraded:
    """Bring the database to this version. Snapshot first when it already holds records."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    target = head(settings)
    before, has_tables = current(settings)
    if before == target:
        return Upgraded(before, target, None)
    if before is None and has_tables:
        raise UpgradeError(
            _(
                "The database in %(folder)s was not made by this program, so it cannot be "
                "updated safely. Ask your VSHMS provider."
            ),
            folder=str(settings.data_dir),
        )
    snapshot = None
    if before is not None and settings.resolved_database_url.startswith("sqlite"):
        db_path = backup.sqlite_path(settings.resolved_database_url)
        try:
            taken = backup.create_snapshot(
                db_path, settings.backup_dir, now=now, key=settings.database_key
            )
        except backup.BackupError as error:
            raise UpgradeError(
                _(
                    "VSHMS could not copy the database before updating it, so nothing was "
                    "changed. Check that the disk has free space."
                )
            ) from error
        snapshot = taken.path
    try:
        command.upgrade(alembic_config(settings), "head")
    except Exception as error:
        if snapshot is None:
            raise UpgradeError(_("The database could not be set up.")) from error
        raise UpgradeError(
            _(
                "The database could not be updated. A copy from before is in %(copy)s; "
                "your VSHMS provider can restore it."
            ),
            copy=str(snapshot),
        ) from error
    return Upgraded(before, target, snapshot)
