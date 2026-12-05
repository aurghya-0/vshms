"""Migration e1a5c4d7f6b8 gives settings the hospital has one of their fixed ids, with their
unsent outbox copies (synthetic data)."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, text

from vshms.config import Settings, get_settings
from vshms.core.ids import fixed_id
from vshms.db import make_engine

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "d9f4b3c6e5a7"
THIS = "e1a5c4d7f6b8"
COMMON = {"site_id": "A", "device_id": "1", "created_at": "2026-12-01 10:00:00",
          "updated_hlc": "", "deleted": False}  # fmt: skip


def _insert(db: Connection, name: str, **values: object) -> None:
    table = sa.table(name, *(sa.column(k) for k in {**COMMON, **values}))
    db.execute(sa.insert(table).values(**COMMON, **values))


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def test_existing_settings_take_their_fixed_ids(settings: Settings, alembic_config: Config) -> None:
    command.upgrade(alembic_config, BEFORE)
    engine = make_engine(settings)
    with engine.begin() as db:
        _insert(db, "ipd_policy", id="old-ipd", count_rule="midnight", cutoff_hour=0,
                grace_hours=0, billing_mode="itemised")  # fmt: skip
        _insert(db, "core_module_setting", id="old-mod", code="pharmacy", enabled=False,
                changed_by="", changed_at="2026-12-01")  # fmt: skip
        names = ("table_name", "row_id", "op", "hlc", "snapshot", "created_at")
        outbox = sa.table("sync_outbox", *(sa.column(k) for k in names))
        db.execute(sa.insert(outbox).values(
            table_name="ipd_policy", row_id="old-ipd", op="insert", hlc="h",
            snapshot=json.dumps({"id": "old-ipd", "site_id": "A"}), created_at="2026-12-01",
        ))  # fmt: skip

    command.upgrade(alembic_config, THIS)

    with engine.connect() as db:
        ipd = db.execute(text("SELECT id FROM ipd_policy")).scalars().all()
        mod = db.execute(text("SELECT id FROM core_module_setting")).scalars().all()
        entry = db.execute(text("SELECT row_id, snapshot FROM sync_outbox")).one()
    engine.dispose()
    assert ipd == [fixed_id("ipd_policy")]
    assert mod == [fixed_id("module_setting:pharmacy")]
    assert entry[0] == fixed_id("ipd_policy") and json.loads(entry[1])["id"] == entry[0]
