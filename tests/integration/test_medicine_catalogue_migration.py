"""The medicine catalogue migration upgrades an install that already holds stock (synthetic rows).

SQLite can only widen ``stock_item.generic_name`` by rebuilding the table. With foreign keys on,
dropping the old table fails once batches point at it, so the migration must still work then.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from vshms.config import Settings, get_settings
from vshms.db import make_engine

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "d8d79d299d88"
SYNC = {"site_id": "KM", "device_id": "1", "created_at": "2026-12-01 10:00:00",
        "updated_hlc": "0000000000001-0000-1", "deleted": 0}  # fmt: skip
ITEM = text(
    "INSERT INTO stock_item (id, code, name, generic_name, store_kind, unit, pack_size, barcode,"
    " hsn_code, schedule, reorder_level, active, site_id, device_id, created_at, updated_hlc,"
    " deleted) VALUES ('item-1', 'PARA', 'Para 500', :generic, 'pharmacy', 'tablet', 10, '', '',"
    " 'none', 0, 1, :site_id, :device_id, :created_at, :updated_hlc, :deleted)"
)
BATCH = text(
    "INSERT INTO stock_batch (id, item_id, batch_no, expiry, mrp_paise, purchase_rate_paise,"
    " site_id, device_id, created_at, updated_hlc, deleted) VALUES ('batch-1', 'item-1', 'B1',"
    " '2027-12-31', 2500, 1500, :site_id, :device_id, :created_at, :updated_hlc, :deleted)"
)


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def stock_before_the_catalogue(config: Config, settings: Settings, generic: str) -> None:
    """An install at the revision before the catalogue, with one medicine and one batch of it."""
    command.upgrade(config, BEFORE)
    engine = make_engine(settings)
    with engine.begin() as db:
        db.execute(ITEM, {"generic": generic, **SYNC})
        db.execute(BATCH, SYNC)
    engine.dispose()


def test_an_install_with_medicines_and_batches_upgrades_and_keeps_them(
    alembic_config: Config, settings: Settings
) -> None:
    stock_before_the_catalogue(alembic_config, settings, "Paracetamol 500 mg")

    command.upgrade(alembic_config, "head")

    engine = make_engine(settings)
    with engine.connect() as db:
        item = db.execute(text("SELECT name, generic_name, catalogue_code FROM stock_item")).one()
        batch_item = db.execute(text("SELECT item_id FROM stock_batch")).scalar_one()
        broken = db.execute(text("PRAGMA foreign_key_check")).all()
    engine.dispose()
    assert tuple(item) == ("Para 500", "Paracetamol 500 mg", "")
    assert batch_item == "item-1" and broken == []


def test_the_catalogue_migration_downgrades_with_stock_in_place(
    alembic_config: Config, settings: Settings
) -> None:
    stock_before_the_catalogue(alembic_config, settings, "")
    command.upgrade(alembic_config, "head")

    command.downgrade(alembic_config, BEFORE)

    engine = make_engine(settings)
    with engine.connect() as db:
        count = db.execute(text("SELECT count(*) FROM stock_batch")).scalar_one()
        broken = db.execute(text("PRAGMA foreign_key_check")).all()
    engine.dispose()
    assert count == 1 and broken == []
