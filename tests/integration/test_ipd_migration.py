"""Migration 4223e53fe789 gives existing roles the new IPD permissions (synthetic data only)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.config import Settings, get_settings
from vshms.core import accounts
from vshms.db import make_engine, make_session_factory

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "8dcf5965bc4b"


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


def granted(session: Session, role_code: str) -> set[str]:
    rows = session.scalars(
        select(accounts.RolePermission.permission)
        .join(accounts.Role, accounts.Role.id == accounts.RolePermission.role_id)
        .where(accounts.Role.code == role_code, accounts.RolePermission.deleted.is_(False))
    )
    return set(rows)


def test_existing_roles_get_the_ipd_permissions_without_reviving_removed_ones(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, BEFORE)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("nurse", "doctor", "manager", "lab"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.flush()
        doctor = session.scalars(select(accounts.Role).where(accounts.Role.code == "doctor")).one()
        session.add(accounts.RolePermission(role_id=doctor.id, permission="ipd.discharge",
                                            deleted=True))  # removed by this hospital  # fmt: skip
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, "head")

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        held = {code: granted(session, code) for code in ("nurse", "doctor", "manager", "lab")}
    engine.dispose()
    assert held["nurse"] == {"ipd.view", "ipd.admit", "ipd.transfer"}
    assert held["doctor"] == {"ipd.view"}
    assert held["manager"] == {"ipd.view", "ipd.enter_late"}
    assert held["lab"] == set()
