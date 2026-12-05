"""Alembic environment. Uses the same engine settings as the app (vshms.db)."""

from logging.config import fileConfig

from alembic import context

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
import vshms.sync.outbox  # noqa: F401
from vshms.config import get_settings
from vshms.db import Base, make_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().resolved_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = make_engine(get_settings())
    with engine.connect() as connection:
        # Batch mode lets Alembic alter tables on SQLite.
        context.configure(
            connection=connection, target_metadata=target_metadata, render_as_batch=True
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
