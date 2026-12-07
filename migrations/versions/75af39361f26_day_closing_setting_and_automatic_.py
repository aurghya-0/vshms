"""Day closing setting, and closings the computer made by itself

Revision ID: 75af39361f26
Revises: a3c9e1f05b27
Create Date: 2026-12-07

``billing_closing_policy`` holds when the hospital's day ends (default 22:00) and whether people
close by hand with a cash count (default: no, the computer closes each day by itself).
``billing_day_closing.automatic`` marks the closings a computer made at the end of the day;
existing closings were all made by a person, so they take false.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "75af39361f26"
down_revision: str | Sequence[str] | None = "a3c9e1f05b27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "billing_closing_policy",
        sa.Column("day_ends_min", sa.Integer(), server_default="1320", nullable=False),
        sa.Column("manual", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("device_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_hlc", sa.String(length=40), server_default="", nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("billing_day_closing") as batch_op:
        batch_op.add_column(
            sa.Column("automatic", sa.Boolean(), server_default="0", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("billing_day_closing") as batch_op:
        batch_op.drop_column("automatic")
    op.drop_table("billing_closing_policy")
