"""Running the migrations with alembic.ini (the command line, and some tests) sets up logging
from that file; it must not switch off the loggers VSHMS already made."""

import logging
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from vshms.config import Settings, get_settings

ROOT = Path(__file__).resolve().parents[2]


def test_running_the_migrations_keeps_existing_loggers_working(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = logging.getLogger("vshms.example_existing_logger")
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))

    command.upgrade(config, "head")
    get_settings.cache_clear()

    assert not existing.disabled
