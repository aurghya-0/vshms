"""Migration a9e4f2c6d8b1 gives the existing Administrator role "audit.view", and no other role
(synthetic data only)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from vshms.config import Settings, get_settings
from vshms.core import accounts
from vshms.db import make_engine, make_session_factory

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "c7d3e9a1b2f4"
THIS = "a9e4f2c6d8b1"


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def test_only_the_administrator_role_gets_the_audit_log(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, BEFORE)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("admin", "manager", "reception"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, THIS)

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        held = {
            (role.code, grant.permission)
            for role, grant in session.execute(
                select(accounts.Role, accounts.RolePermission).join(
                    accounts.RolePermission, accounts.RolePermission.role_id == accounts.Role.id
                )
            )
        }
    engine.dispose()
    assert held == {("admin", "audit.view")}
    command.downgrade(alembic_config, BEFORE)
