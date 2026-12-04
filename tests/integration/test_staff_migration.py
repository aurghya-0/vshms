"""Migration 890d2db9cd13 gives a database set up before staff roles the new default grants,
without undoing a grant the hospital removed by hand (synthetic data only)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select

from vshms.config import Settings, get_settings
from vshms.core import accounts
from vshms.db import make_engine, make_session_factory
from vshms.sync.outbox import Outbox

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "1705b7db0c4f"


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


def grants(settings: Settings) -> dict[str, dict[str, bool]]:
    """role code -> {permission: still granted}"""
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        result: dict[str, dict[str, bool]] = {}
        for role in session.scalars(select(accounts.Role)):
            rows = session.scalars(
                select(accounts.RolePermission).where(accounts.RolePermission.role_id == role.id)
            )
            result[role.code] = {r.permission: not r.deleted for r in rows}
        outbox = session.scalar(select(func.count()).select_from(Outbox))
    engine.dispose()
    result["_outbox"] = {"rows": bool(outbox)}
    return result


def test_an_old_database_gets_the_new_grants_but_keeps_a_removed_one_removed(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, BEFORE)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        old = {"nurse": ["patient.view", "stock.view"], "pharmacist": ["stock.view"],
               "reception": ["patient.view"], "admin": ["admin.masters"]}  # fmt: skip
        for code, permissions in old.items():
            role = accounts.Role(code=code, name=code.title())
            session.add(role)
            session.flush()
            for permission in permissions:
                session.add(accounts.RolePermission(role_id=role.id, permission=permission))
        session.flush()
        accounts.set_role_permission(
            session, role_code="nurse", permission="stock.view", granted=False
        )  # this hospital chose to hide stock from nurses
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, "890d2db9cd13")  # this migration only; later ones add more

    after = grants(settings)
    assert after["nurse"]["pharmacy.dispense"] is True
    assert after["nurse"]["stock.view"] is False
    assert after["reception"]["stock.view"] is True
    assert after["pharmacist"]["stock.masters"] is after["pharmacist"]["stock.view"] is True
    assert after["pharmacist"]["pharmacy.dispense_scheduled"] is True
    assert after["admin"]["pharmacy.dispense_scheduled"] is True
    assert after["manager"] == dict.fromkeys(
        ["billing.view", "indent.approve", "patient.view", "purchasing.approve", "stock.view"],
        True,
    )
    assert after["_outbox"]["rows"] is True


def test_a_fresh_database_gets_no_roles_from_the_migration(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "head")

    assert grants(settings) == {"_outbox": {"rows": False}}


def test_the_doctor_sign_in_link_downgrades_cleanly(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, BEFORE)
    command.upgrade(alembic_config, "head")
