"""Alembic environment. Uses the same engine settings as the app (vshms.db)."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Engine

import vshms.admin.models
import vshms.billing.models

# Import every module's models here so autogenerate can see them, e.g.:
import vshms.core.accounts
import vshms.core.audit
import vshms.core.modules
import vshms.ipd.models
import vshms.masters.models
import vshms.nursing.models
import vshms.opd.models
import vshms.patients.models
import vshms.pharmacy.models
import vshms.stock.models
import vshms.sync.device
import vshms.sync.inbox
import vshms.sync.outbox
import vshms.tariff.models  # noqa: F401
from vshms.config import Settings, get_settings
from vshms.db import Base, make_engine

config = context.config
if config.config_file_name is not None:
    # Keep loggers made before the migrations ran (the app's, a test's): by default fileConfig
    # switches them all off.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _include_object(
    obj: object, name: str | None, type_: str, reflected: bool, compare_to: object
) -> bool:
    """Leave the medicine catalogue's word index out of comparisons: it is derived data that
    the app builds itself (``vshms.masters.drug_index``), and FTS5 adds its own tables."""
    return not (type_ == "table" and (name or "").startswith("ref_drug_index"))


def _settings() -> Settings:
    """The settings the caller passed (vshms.dbupgrade, tests), else the environment's."""
    given = config.attributes.get("settings")
    return given if isinstance(given, Settings) else get_settings()


def run_migrations_offline() -> None:
    context.configure(
        url=_settings().resolved_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = make_engine(_settings())
    try:
        _migrate(engine)
    finally:
        engine.dispose()  # let the file go: a backup or restore may follow (Windows locks it)


def _migrate(engine: Engine) -> None:
    with engine.connect() as connection:
        sqlite = connection.dialect.name == "sqlite"
        if sqlite:
            # Batch mode alters a SQLite table by copying it and dropping the old one. With
            # foreign keys on, that drop fails as soon as other rows point at the table (a
            # medicine with batches, say). SQLite only lets this be switched outside a
            # transaction, so it is done here, and every reference is checked afterwards.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        # Batch mode lets Alembic alter tables on SQLite.
        context.configure(
            connection=connection, target_metadata=target_metadata, render_as_batch=True,
            include_object=_include_object,
        )  # fmt: skip
        with context.begin_transaction():
            context.run_migrations()
        if sqlite:
            broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
            if broken:
                raise RuntimeError(f"A migration left rows pointing at nothing: {broken[:5]}")


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
