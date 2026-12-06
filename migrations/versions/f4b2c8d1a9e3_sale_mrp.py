"""sale mrp: each pharmacy sale keeps the MRP it was sold at

Revision ID: f4b2c8d1a9e3
Revises: e233a6d2533c
Create Date: 2026-12-06 12:00:00

A batch's MRP can now be set after it is received, or corrected. Sales store the MRP they used,
so a later change never alters a past sale. Existing sales keep an empty value: their batch's
MRP could not change before this, so it is still the price they were sold at.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4b2c8d1a9e3"
down_revision: str | Sequence[str] | None = "e233a6d2533c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("stock_movement", schema=None) as batch_op:
        batch_op.add_column(sa.Column("mrp_paise", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("stock_movement", schema=None) as batch_op:
        batch_op.drop_column("mrp_paise")
