"""Day-end closing: one computer's takings for a day and the cash counted (docs/CLOSING.md);
"billing.close" for the existing reception, billing and administrator roles. A grant an
administrator removed by hand stays removed, as in 03ba8e4952be.

Revision ID: cd3a649a6381
Revises: e233a6d2533c
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy import select
from sqlalchemy.orm import Session

# revision identifiers, used by Alembic.
revision: str = "cd3a649a6381"
down_revision: str | Sequence[str] | None = "e233a6d2533c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


NEW_GRANTS = {
    "reception": ("billing.close",),
    "billing": ("billing.close",),
    "admin": ("billing.close",),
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
    op.create_table(
        "billing_day_closing",
        sa.Column("closing_date", sa.Date(), nullable=False),
        sa.Column("cash_paise", sa.Integer(), nullable=False),
        sa.Column("upi_paise", sa.Integer(), nullable=False),
        sa.Column("card_paise", sa.Integer(), nullable=False),
        sa.Column("entries", sa.Integer(), nullable=False),
        sa.Column("cash_counted_paise", sa.Integer(), nullable=False),
        sa.Column("difference_paise", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("supersedes_id", sa.String(length=36), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_by_id", sa.String(length=36), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("device_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_hlc", sa.String(length=40), server_default="", nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(["supersedes_id"], ["billing_day_closing.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("supersedes_id"),
    )
    with op.batch_alter_table("billing_day_closing", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_billing_day_closing_closing_date"), ["closing_date"], unique=False
        )

    from vshms.config import Settings, get_settings
    from vshms.db import make_session_factory

    given = context.config.attributes.get("settings")  # passed in by vshms.dbupgrade
    settings = given if isinstance(given, Settings) else get_settings()
    factory = make_session_factory(
        op.get_bind(), site_id=settings.site_code, device_id=settings.device_code
    )
    _grant_new_defaults(factory())


def downgrade() -> None:
    """The role grants are left in place, as in 03ba8e4952be."""
    with op.batch_alter_table("billing_day_closing", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_billing_day_closing_closing_date"))
    op.drop_table("billing_day_closing")
