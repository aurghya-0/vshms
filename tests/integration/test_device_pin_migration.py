"""Migration d15843248b7a moves PINs off the synced user table into ``core_device_pin`` and
removes PIN hashes from outbox snapshots, so none ever reaches the relay (synthetic data)."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from vshms.config import Settings, get_settings
from vshms.db import make_engine

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "c93317f470c8"
THIS = "d15843248b7a"
USER = (
    "INSERT INTO core_user (id, site_id, device_id, created_at, updated_hlc, deleted, username,"
    " full_name, password_hash, pin_hash, pin_failures, pin_locked_until, active, language)"
    " VALUES (:id, '', '1', '2026-12-01 10:00:00', '', 0, :name, :name, '', :pin, :fails,"
    " :locked, 1, '')"
)


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def seed_old_database(settings: Settings) -> None:
    engine = make_engine(settings)
    with engine.begin() as db:
        db.execute(text(USER), {"id": "u-asha", "name": "asha", "pin": "$argon2id$asha",
                                "fails": 2, "locked": None})  # fmt: skip
        db.execute(text(USER), {"id": "u-ravi", "name": "ravi", "pin": "", "fails": 0,
                                "locked": None})  # fmt: skip
        snapshot = json.dumps({"id": "u-asha", "pin_hash": "$argon2id$asha", "pin_failures": 2,
                               "pin_locked_until": None, "username": "asha"})  # fmt: skip
        db.execute(
            text("INSERT INTO sync_outbox (table_name, row_id, op, hlc, snapshot, created_at)"
                 " VALUES ('core_user', 'u-asha', 'insert', 'h1', :s, '2026-12-01 10:00:00')"),
            {"s": snapshot},
        )  # fmt: skip
    engine.dispose()


def test_pins_move_to_the_device_table_and_leave_the_outbox(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, BEFORE)
    seed_old_database(settings)

    command.upgrade(alembic_config, THIS)

    engine = make_engine(settings)
    with engine.connect() as db:
        pins = db.execute(text("SELECT user_id, pin_hash, failures FROM core_device_pin")).all()
        user_columns = {c["name"] for c in inspect(db).get_columns("core_user")}
        snapshot = json.loads(db.execute(text("SELECT snapshot FROM sync_outbox")).scalar_one())
    engine.dispose()
    assert [tuple(p) for p in pins] == [("u-asha", "$argon2id$asha", 2)]
    assert not user_columns & {"pin_hash", "pin_failures", "pin_locked_until"}
    assert snapshot == {"id": "u-asha", "username": "asha"}


def test_downgrade_puts_the_pins_back_on_the_user(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, BEFORE)
    seed_old_database(settings)
    command.upgrade(alembic_config, THIS)

    command.downgrade(alembic_config, BEFORE)

    engine = make_engine(settings)
    with engine.connect() as db:
        rows = db.execute(
            text("SELECT username, pin_hash, pin_failures FROM core_user ORDER BY username")
        ).all()
    engine.dispose()
    assert [tuple(r) for r in rows] == [("asha", "$argon2id$asha", 2), ("ravi", "", 0)]
