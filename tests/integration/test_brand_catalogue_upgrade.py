"""Updating an install that already has medicines (the pilot hospital's case) to the brand
catalogue keeps every medicine, batch and stock figure, and their catalogue links still work.

The install is made at the revision the pilot runs, with the old catalogue loaded and medicines
entered as opening stock (one picked from the catalogue, one typed by hand). Synthetic data.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tests.helpers import signed_in_client
from vshms.config import Settings, get_settings
from vshms.db import make_engine, make_session_factory
from vshms.main import create_app
from vshms.masters import catalogue
from vshms.stock import opening, queries, services
from vshms.stock.models import Batch, Item, StockMovement, StoreKind

ROOT = Path(__file__).resolve().parents[2]
PILOT = "7d2e4a91c3f5"  # the revision of the installer at the pilot hospital
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OLD_CATALOGUE = text(
    "INSERT INTO ref_generic_drug (name, form, strength, category, source, code, unit, pack_size,"
    " pack) VALUES ('Paracetamol Tablets IP 500 mg', 'Tablet', '', '', 'PMBJP', '23', 'tablet',"
    " 10, '10''s')"
)
OLD_DATASET = text(
    "INSERT INTO ref_dataset (name, source, licence, loaded_at, row_count, checksum) VALUES"
    " ('drugs', 'old', 'old', '2026-12-06 10:00:00', 1, 'checksum-of-the-old-file')"
)


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def snapshot(session: Session, store_id: str) -> dict[str, object]:
    items = session.scalars(select(Item).order_by(Item.code)).all()
    batches = session.scalars(select(Batch))
    return {
        "items": [(i.code, i.name, i.generic_name, i.catalogue_code, i.unit, i.pack_size)
                  for i in items],
        "batches": sorted((b.batch_no, b.expiry, b.mrp_paise) for b in batches),
        "on_hand": [queries.on_hand(session, store_id, i.id) for i in items],
        "movements": len(session.scalars(select(StockMovement)).all()),
    }  # fmt: skip


def pilot_install(config: Config, settings: Settings) -> tuple[str, dict[str, object]]:
    """The pilot's database: the old catalogue, and two medicines entered as opening stock."""
    command.upgrade(config, PILOT)
    engine = make_engine(settings)
    with engine.begin() as db:
        db.execute(OLD_CATALOGUE)
        db.execute(OLD_DATASET)
    with make_session_factory(engine)() as session:
        store = services.create_store(session, code="PH1", name="Pharmacy", kind=StoreKind.PHARMACY)
        line = {"batch_no": "B1", "expiry": "12/2027", "quantity": "100", "mrp": "25"}
        opening.enter_line(
            session, store_id=store.id, actor_id="tester", now=NOW,
            values={"name": "Para 500", "composition": "Paracetamol Tablets IP 500 mg",
                    "unit": "tablet", "pack_size": "10", "catalogue_code": "PMBJP:23", **line},
        )  # fmt: skip
        opening.enter_line(
            session, store_id=store.id, actor_id="tester", now=NOW,
            values={"name": "Our Cough Syrup", "composition": "Dextromethorphan (10mg/5ml)",
                    "unit": "bottle", "pack_size": "1", **line, "batch_no": "C7"},
        )  # fmt: skip
        session.commit()
        before = snapshot(session, store.id)
    engine.dispose()
    return store.id, before


def test_updating_keeps_every_medicine_batch_and_stock_figure(
    alembic_config: Config, settings: Settings
) -> None:
    store_id, before = pilot_install(alembic_config, settings)

    command.upgrade(alembic_config, "head")

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        catalogue.ensure_loaded(session, NOW)
        after = snapshot(session, store_id)
        broken = session.execute(text("PRAGMA foreign_key_check")).all()
    engine.dispose()
    assert after == before and broken == []
    assert before["on_hand"] == [100, 100] and len(before["items"]) == 2  # type: ignore[arg-type]


def test_after_updating_the_catalogue_is_reloaded_with_brands_and_links_still_work(
    alembic_config: Config, settings: Settings
) -> None:
    """The old catalogue row is replaced (its internal number changes), but the medicine added
    from it points at "PMBJP:23", which the new catalogue still has, so it is still recognised
    as added: left out of the catalogue suggestions and listed under the hospital's own."""
    pilot_install(alembic_config, settings)
    command.upgrade(alembic_config, "head")
    app: FastAPI = create_app(settings)

    with signed_in_client(app) as client:
        suggestions = client.get("/stock/masters/catalogue", params={"cq": "paracetamol"}).text
        brands = client.get("/stock/masters/catalogue", params={"cq": "testolo"}).text
        masters = client.get("/stock/masters").text
        stock = client.get("/stock").text

    with app.state.session_factory() as session:
        dataset = session.get(catalogue.Dataset, "drugs")
        keys = [e.key for e in catalogue.search(session, "paracetamol tablets ip 500", limit=50)]
    app.state.engine.dispose()
    assert dataset is not None and dataset.checksum == catalogue.file_checksum()
    assert "PMBJP:23" in keys  # still in the catalogue under the same key
    assert "Already in your Medicine list" in suggestions and "Para 500" in suggestions
    assert 'name="pick" value' in suggestions  # other paracetamol entries still offered
    assert "<b>Testolo 650 Tablet</b>" in brands
    assert "Para 500" in masters and "Our Cough Syrup" in masters
    assert "Para 500" in stock and "Our Cough Syrup" in stock


def test_a_medicine_added_by_hand_is_never_touched_by_the_catalogue_reload(
    alembic_config: Config, settings: Settings
) -> None:
    pilot_install(alembic_config, settings)
    command.upgrade(alembic_config, "head")
    engine = make_engine(settings)

    with make_session_factory(engine)() as session:
        catalogue.ensure_loaded(session, NOW)
        typed = session.scalars(select(Item).where(Item.name == "Our Cough Syrup")).one()
        batch = session.scalars(select(Batch).where(Batch.item_id == typed.id)).one()

    engine.dispose()
    assert (typed.generic_name, typed.catalogue_code, typed.unit) == (
        "Dextromethorphan (10mg/5ml)", "", "bottle",
    )  # fmt: skip
    assert (batch.batch_no, batch.expiry, batch.mrp_paise) == ("C7", date(2027, 12, 31), 2500)
