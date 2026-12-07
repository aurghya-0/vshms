""" "reports.view" for the existing manager, billing and administrator roles (docs/CLOSING.md,
part 3). A grant an administrator removed by hand stays removed, as in cd3a649a6381.

Revision ID: b8d41f6c2e09
Revises: 75af39361f26
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import context, op
from sqlalchemy import select
from sqlalchemy.orm import Session

revision: str = "b8d41f6c2e09"
down_revision: str | Sequence[str] | None = "75af39361f26"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_GRANTS = {
    "manager": ("reports.view",),
    "billing": ("reports.view",),
    "admin": ("reports.view",),
}


def _grant_new_defaults(session: Session) -> None:
    from vshms.core.accounts import Role, RolePermission

    for role in session.scalars(select(Role)):
        wanted = NEW_GRANTS.get(role.code, ())
        held = set(
            session.scalars(
                select(RolePermission.permission).where(RolePermission.role_id == role.id)
            )
        )  # includes tombstoned rows: a removed grant stays removed
        for permission in wanted:
            if permission not in held:
                session.add(RolePermission(role_id=role.id, permission=permission))
    session.flush()


def upgrade() -> None:
    from vshms.config import Settings, get_settings
    from vshms.db import make_session_factory

    given = context.config.attributes.get("settings")  # passed in by vshms.dbupgrade
    settings = given if isinstance(given, Settings) else get_settings()
    factory = make_session_factory(
        op.get_bind(), site_id=settings.site_code, device_id=settings.device_code
    )
    _grant_new_defaults(factory())


def downgrade() -> None:
    """The role grants are left in place, as in cd3a649a6381."""
