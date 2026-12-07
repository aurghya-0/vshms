"""Migration b8d41f6c2e09 gives the existing manager, billing and administrator roles
"reports.view", without undoing a grant the hospital removed by hand (synthetic data only)."""

from alembic import command
from sqlalchemy import select

from vshms import dbupgrade
from vshms.config import Settings
from vshms.core import accounts
from vshms.db import make_engine, make_session_factory

BEFORE = "75af39361f26"
THIS = "b8d41f6c2e09"


def granted(settings: Settings) -> dict[str, bool]:
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        result = {}
        for role in session.scalars(select(accounts.Role)):
            rows = session.scalars(
                select(accounts.RolePermission).where(
                    accounts.RolePermission.role_id == role.id,
                    accounts.RolePermission.permission == "reports.view",
                    accounts.RolePermission.deleted.is_(False),
                )
            )
            result[role.code] = any(True for _ in rows)
    engine.dispose()
    return result


def test_existing_roles_get_reports_but_a_removed_grant_stays_removed(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, BEFORE)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("manager", "billing", "admin", "nurse"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.flush()
        billing = session.scalars(
            select(accounts.Role).where(accounts.Role.code == "billing")
        ).one()
        session.add(accounts.RolePermission(role_id=billing.id, permission="reports.view"))
        session.flush()
        accounts.set_role_permission(session, role_code="billing", permission="reports.view",
                                     granted=False)  # fmt: skip  # this hospital took it away
        session.commit()
    engine.dispose()

    command.upgrade(config, THIS)

    assert granted(settings) == {"manager": True, "billing": False, "admin": True,
                                 "nurse": False}  # fmt: skip


def test_the_reports_permission_downgrades_cleanly(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, "head")
    command.downgrade(config, BEFORE)
    command.upgrade(config, "head")
