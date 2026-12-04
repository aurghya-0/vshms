"""The Alembic migrations create the stock schema, match the models, and run on SQLite."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.util.exc import CommandError
from sqlalchemy import inspect

from vshms.config import Settings, get_settings
from vshms.db import make_engine

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    # migrations/env.py reads the cached get_settings(): clear it so this test's data folder is
    # used, not whichever folder an earlier test cached.
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def test_upgrade_creates_the_stock_and_register_tables(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "head")

    engine = make_engine(settings)
    tables = set(inspect(engine).get_table_names())
    engine.dispose()
    assert {
        "stock_store", "stock_supplier", "stock_item", "stock_batch", "stock_movement",
        "stock_grn", "stock_grn_line", "pharmacy_register_entry",
    } <= tables  # fmt: skip


def test_models_and_migrations_agree(alembic_config: Config) -> None:
    command.upgrade(alembic_config, "head")

    try:
        command.check(alembic_config)
    except CommandError as error:  # pragma: no cover - failure message only
        pytest.fail(f"Models changed without a migration: {error}")


def test_downgrade_removes_the_tables_again(alembic_config: Config, settings: Settings) -> None:
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, "base")

    engine = make_engine(settings)
    tables = inspect(engine).get_table_names()
    engine.dispose()
    assert "stock_movement" not in tables
