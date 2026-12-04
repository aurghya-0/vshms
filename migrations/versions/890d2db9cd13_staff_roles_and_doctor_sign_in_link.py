"""Staff roles and the doctor sign-in link.

Schema: ``master_practitioner.user_id`` links a doctor to the staff member who signs in as them.

Data: a database set up before this change already holds the default roles, and
``seed_default_roles`` leaves existing roles alone. So this migration adds the new default
grants to those roles (pharmacists manage medicines and dispense scheduled drugs; nurses and
reception dispense and see stock) and creates the Manager role. A grant the role has never had
is added; one a hospital deliberately removed (a tombstoned row) is left removed. The rows go
through an ORM session with outbox capture, so they sync like any other change.

The grants are written out here rather than read from ``DEFAULT_ROLES`` so this migration does
the same thing whenever it runs.

Revision ID: 890d2db9cd13
Revises: 1705b7db0c4f
Create Date: 2026-12-04 21:02:10.191375
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import select
from sqlalchemy.orm import Session

revision: str = "890d2db9cd13"
down_revision: str | Sequence[str] | None = "1705b7db0c4f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_GRANTS = {
    "reception": ("pharmacy.dispense", "stock.view"),
    "nurse": ("pharmacy.dispense", "stock.view"),
    "pharmacist": ("stock.masters", "pharmacy.dispense_scheduled"),
    "admin": ("pharmacy.dispense_scheduled",),
}
MANAGER = (
    "Manager",
    ("billing.view", "indent.approve", "patient.view", "purchasing.approve", "stock.view"),
)


def _grant_new_defaults(session: Session) -> None:
    from vshms.core.accounts import Role, RolePermission

    roles = {r.code: r for r in session.scalars(select(Role))}
    if not roles:
        return  # not set up yet: create-admin seeds the current defaults
    if "manager" not in roles:
        manager = Role(code="manager", name=MANAGER[0])
        session.add(manager)
        session.flush()
        roles["manager"] = manager
        for permission in MANAGER[1]:
            session.add(RolePermission(role_id=manager.id, permission=permission))
    for code, permissions in NEW_GRANTS.items():
        role = roles.get(code)
        if role is None:
            continue
        held = set(
            session.scalars(
                select(RolePermission.permission).where(RolePermission.role_id == role.id)
            )
        )  # includes tombstoned rows: a removed grant stays removed
        for permission in permissions:
            if permission not in held:
                session.add(RolePermission(role_id=role.id, permission=permission))
    session.flush()


def upgrade() -> None:
    with op.batch_alter_table("master_practitioner", schema=None) as batch_op:
        batch_op.add_column(sa.Column("user_id", sa.String(length=36), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_master_practitioner_user_id"), ["user_id"], unique=False
        )
        batch_op.create_foreign_key(
            "fk_master_practitioner_user_id_core_user", "core_user", ["user_id"], ["id"]
        )

    from vshms.config import get_settings
    from vshms.db import make_session_factory

    settings = get_settings()
    factory = make_session_factory(
        op.get_bind(), site_id=settings.site_code, device_id=settings.device_code
    )
    session = factory()
    _grant_new_defaults(session)
    session.flush()  # the migration's own transaction commits it


def downgrade() -> None:
    # The role grants are left in place: removing them could take away access an
    # administrator has since relied on. Only the schema change is undone.
    with op.batch_alter_table("master_practitioner", schema=None) as batch_op:
        batch_op.drop_constraint("fk_master_practitioner_user_id_core_user", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_master_practitioner_user_id"))
        batch_op.drop_column("user_id")
