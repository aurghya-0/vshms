"""Migration cd3a649a6381 gives the existing reception, billing and administrator roles
"billing.close", without undoing a grant the hospital removed by hand (synthetic data only)."""

from alembic import command
from sqlalchemy import select

from vshms import dbupgrade
from vshms.config import Settings
from vshms.core import accounts
from vshms.db import make_engine, make_session_factory

BEFORE = "e233a6d2533c"
THIS = "cd3a649a6381"


def granted(settings: Settings) -> dict[str, bool]:
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        result = {}
        for role in session.scalars(select(accounts.Role)):
            rows = session.scalars(
                select(accounts.RolePermission).where(
                    accounts.RolePermission.role_id == role.id,
                    accounts.RolePermission.permission == "billing.close",
                    accounts.RolePermission.deleted.is_(False),
                )
            )
            result[role.code] = any(True for _ in rows)
    engine.dispose()
    return result


def test_existing_roles_get_closing_but_a_removed_grant_stays_removed(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, BEFORE)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("reception", "billing", "admin", "nurse"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.flush()
        billing = session.scalars(
            select(accounts.Role).where(accounts.Role.code == "billing")
        ).one()
        session.add(accounts.RolePermission(role_id=billing.id, permission="billing.close"))
        session.flush()
        accounts.set_role_permission(session, role_code="billing", permission="billing.close",
                                     granted=False)  # fmt: skip  # this hospital took it away
        session.commit()
    engine.dispose()

    command.upgrade(config, THIS)

    assert granted(settings) == {"reception": True, "billing": False, "admin": True,
                                 "nurse": False}  # fmt: skip


def test_the_closing_table_downgrades_cleanly(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, "head")
    command.downgrade(config, BEFORE)
    command.upgrade(config, "head")
