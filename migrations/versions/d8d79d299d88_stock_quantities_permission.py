"""Grant "stock.quantities" to existing pharmacist, manager and admin roles. Without it, a user
sees only whether a medicine is in stock, low or out, and batch expiry. A grant an administrator
removed by hand stays removed, as in 355ec647381c. No schema change.

Revision ID: d8d79d299d88
Revises: 107ad2a32db9
Create Date: 2026-12-05 08:30:00

"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import select
from sqlalchemy.orm import Session

# revision identifiers, used by Alembic.
revision: str = "d8d79d299d88"
down_revision: str | Sequence[str] | None = "107ad2a32db9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_GRANTS = {
    "pharmacist": ("stock.quantities",),
    "manager": ("stock.quantities",),
    "admin": ("stock.quantities",),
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
    """Upgrade data."""
    from vshms.config import get_settings
    from vshms.db import make_session_factory

    settings = get_settings()
    factory = make_session_factory(
        op.get_bind(), site_id=settings.site_code, device_id=settings.device_code
    )
    _grant_new_defaults(factory())


def downgrade() -> None:
    """The role grants are left in place, as in 4223e53fe789."""
