"""Migration b7d2f1a4c3e5 gives each database its own audit chain id. A database's existing
events keep their order and hashes, so its chain still verifies (synthetic data)."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from vshms.config import Settings, get_settings
from vshms.core import audit
from vshms.db import make_engine, make_session_factory

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "a6c1e0f3b2d4"
THIS = "b7d2f1a4c3e5"
EVENT = (
    "INSERT INTO core_audit_event (id, site_id, device_id, created_at, updated_hlc, deleted, seq,"
    " occurred_at, actor_id, action, entity_type, entity_id, detail, prev_hash, hash) VALUES"
    " (:id, 'KM', '1', '2026-12-01 10:00:00', '', 0, :seq, :at, '', 'test.old', '', '', '{}',"
    " :prev, :hash)"
)


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def test_existing_events_join_this_databases_chain_and_still_verify(
    settings: Settings, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, BEFORE)
    engine = make_engine(settings)
    prev = audit.GENESIS
    with engine.begin() as db:
        for seq in (1, 2, 3):
            at = datetime(2026, 12, 1, 10, seq, tzinfo=UTC)
            hashed = audit._hash(prev, audit._canonical(seq, at, "", "test.old", "", "", "{}"))
            db.execute(text(EVENT), {"id": f"e{seq}", "seq": seq, "at": at.isoformat(),
                                     "prev": prev, "hash": hashed})  # fmt: skip
            prev = hashed

    command.upgrade(alembic_config, THIS)

    with make_session_factory(engine)() as session:
        chain = audit.own_chain(session)
        audit.record(session, action="test.new", now=datetime(2026, 12, 5, tzinfo=UTC))
        session.commit()
        seqs = session.execute(text("select chain, seq from core_audit_event order by seq")).all()
        assert audit.verify_chain(session) == audit.ChainResult(True, 4)
    assert [tuple(r) for r in seqs] == [(chain, 1), (chain, 2), (chain, 3), (chain, 4)]
    engine.dispose()


def test_the_migration_can_be_undone(settings: Settings, alembic_config: Config) -> None:
    command.upgrade(alembic_config, THIS)

    command.downgrade(alembic_config, BEFORE)

    engine = make_engine(settings)
    with engine.connect() as db:
        columns = [r[1] for r in db.execute(text("pragma table_info(core_audit_event)"))]
    engine.dispose()
    assert "chain" not in columns
