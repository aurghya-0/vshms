"""Sync push status on the enrolment row

Revision ID: a6c1e0f3b2d4
Revises: 279b2fd2ba79
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a6c1e0f3b2d4"
down_revision: str | Sequence[str] | None = "279b2fd2ba79"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("sync_enrolment") as batch:
        batch.add_column(sa.Column("backfilled_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("offline_since", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(
            sa.Column("last_error", sa.String(length=40), nullable=False, server_default="")
        )


def downgrade() -> None:
    with op.batch_alter_table("sync_enrolment") as batch:
        batch.drop_column("last_error")
        batch.drop_column("offline_since")
        batch.drop_column("backfilled_at")
