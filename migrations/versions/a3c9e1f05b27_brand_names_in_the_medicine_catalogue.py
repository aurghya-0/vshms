"""Brand names in the medicine catalogue: brand, maker and search on ref_generic_drug

Revision ID: a3c9e1f05b27
Revises: 7d2e4a91c3f5
Create Date: 2026-12-07 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3c9e1f05b27"
down_revision: str | Sequence[str] | None = "7d2e4a91c3f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("ref_generic_drug", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("brand", sa.String(length=120), server_default="", nullable=False)
        )
        batch_op.add_column(
            sa.Column("maker", sa.String(length=80), server_default="", nullable=False)
        )
        batch_op.add_column(sa.Column("search", sa.Text(), server_default="", nullable=False))
    # The shipped catalogue is loaded again at its next search, with the new columns filled.
    op.execute("UPDATE ref_dataset SET checksum = '' WHERE name = 'drugs'")


def downgrade() -> None:
    with op.batch_alter_table("ref_generic_drug", schema=None) as batch_op:
        batch_op.drop_column("search")
        batch_op.drop_column("maker")
        batch_op.drop_column("brand")
