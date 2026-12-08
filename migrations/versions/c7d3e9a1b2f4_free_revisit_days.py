"""How many days a revisit to the same doctor is free

Revision ID: c7d3e9a1b2f4
Revises: b08a0187a297
Create Date: 2026-12-08

``opd_revisit_policy`` holds one row for the whole hospital (vshms.opd.revisit). With no row,
or 0 days, every consultation is charged, as before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7d3e9a1b2f4"
down_revision: str | Sequence[str] | None = "b08a0187a297"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "opd_revisit_policy",
        sa.Column("free_days", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("device_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_hlc", sa.String(length=40), server_default="", nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("opd_revisit_policy")
