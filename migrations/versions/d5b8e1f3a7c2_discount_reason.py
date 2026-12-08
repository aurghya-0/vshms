"""Why a discount was given, kept on each bill

Revision ID: d5b8e1f3a7c2
Revises: a9e4f2c6d8b1
Create Date: 2026-12-08

``billing_invoice.discount_reason`` (owner's decision, 08-12-2026: anyone billing may give a
discount, with a reason, shown in the Discounts report). Older bills keep an empty reason.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5b8e1f3a7c2"
down_revision: str | Sequence[str] | None = "a9e4f2c6d8b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("billing_invoice", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("discount_reason", sa.String(length=200), server_default="", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("billing_invoice", schema=None) as batch_op:
        batch_op.drop_column("discount_reason")
