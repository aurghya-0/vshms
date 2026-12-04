"""IPD screens: existing roles get the charge, deposit and bill permissions (docs/IPD.md part 6).

Data only. Nurses add charges; reception takes deposits; billing does all three; pharmacists may
see the bed board. A grant an administrator removed by hand (a tombstoned row) stays removed, and
the rows go through the outbox, as in 4223e53fe789.

Revision ID: 5e1c0a7b9d42
Revises: 38296d731c4b
Create Date: 2026-12-04 23:30:00.000000

"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import select
from sqlalchemy.orm import Session

# revision identifiers, used by Alembic.
revision: str = "5e1c0a7b9d42"
down_revision: str | Sequence[str] | None = "38296d731c4b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_GRANTS = {
    "nurse": ("ipd.charge",),
    "reception": ("ipd.deposit",),
    "billing": ("ipd.charge", "ipd.deposit", "ipd.bill"),
    "pharmacist": ("ipd.view",),
    "admin": ("ipd.charge", "ipd.deposit", "ipd.bill"),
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
    from vshms.config import get_settings
    from vshms.db import make_session_factory

    settings = get_settings()
    factory = make_session_factory(
        op.get_bind(), site_id=settings.site_code, device_id=settings.device_code
    )
    _grant_new_defaults(factory())


def downgrade() -> None:
    # The role grants are left in place, as in 4223e53fe789.
    pass
