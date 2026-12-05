"""Migration e233a6d2533c gives existing default roles "opd.triage" and "opd.consult", without
undoing a grant the hospital removed by hand (synthetic data only)."""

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
BEFORE = "e1a5c4d7f6b8"
THIS = "e233a6d2533c"


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def granted(settings: Settings) -> dict[str, set[str]]:
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        result = {}
        for role in session.scalars(select(accounts.Role)):
            rows = session.scalars(
                select(accounts.RolePermission).where(
                    accounts.RolePermission.role_id == role.id,
                    accounts.RolePermission.deleted.is_(False),
                )
            )
            result[role.code] = {r.permission for r in rows if r.permission.startswith("opd.")}
    engine.dispose()
    return result


def test_existing_roles_get_the_opd_grants_but_a_removed_one_stays_removed(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, BEFORE)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("reception", "nurse", "doctor", "admin", "lab"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.flush()
        nurse = session.scalars(select(accounts.Role).where(accounts.Role.code == "nurse")).one()
        session.add(accounts.RolePermission(role_id=nurse.id, permission="opd.triage"))
        session.flush()
        accounts.set_role_permission(session, role_code="nurse", permission="opd.triage",
                                     granted=False)  # fmt: skip  # this hospital took it away
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, THIS)

    assert granted(settings) == {
        "reception": {"opd.triage"}, "nurse": set(), "doctor": {"opd.consult"},
        "admin": {"opd.triage", "opd.consult"}, "lab": set(),
    }  # fmt: skip


def test_the_consultation_tables_downgrade_cleanly(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, BEFORE)
    command.upgrade(alembic_config, "head")
