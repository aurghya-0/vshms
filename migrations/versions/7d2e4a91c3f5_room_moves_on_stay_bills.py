"""room moves on IPD bills from the tariff card

Revision ID: 7d2e4a91c3f5
Revises: 53b1c55372a0
Create Date: 2026-12-06 18:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7d2e4a91c3f5"
down_revision: str | Sequence[str] | None = "53b1c55372a0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "tariff_stay_move",
        sa.Column("stay_bill_id", sa.String(length=36), nullable=False),
        sa.Column("room_id", sa.String(length=36), nullable=False),
        sa.Column("room_name", sa.String(length=60), nullable=False),
        sa.Column("moved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("device_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_hlc", sa.String(length=40), server_default="", nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["room_id"],
            ["tariff_room.id"],
        ),
        sa.ForeignKeyConstraint(
            ["stay_bill_id"],
            ["tariff_stay_bill.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("tariff_stay_move", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_tariff_stay_move_room_id"), ["room_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_tariff_stay_move_stay_bill_id"), ["stay_bill_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("tariff_stay_move", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tariff_stay_move_stay_bill_id"))
        batch_op.drop_index(batch_op.f("ix_tariff_stay_move_room_id"))

    op.drop_table("tariff_stay_move")
