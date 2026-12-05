"""OPD tokens unique per branch and day, with room for a computer's mark (A2-07)

Revision ID: d9f4b3c6e5a7
Revises: c8e3a2b5d4f6
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9f4b3c6e5a7"
down_revision: str | Sequence[str] | None = "c8e3a2b5d4f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("opd_queue_token") as batch:
        batch.drop_constraint("uq_token_per_day", type_="unique")
        batch.alter_column("token", existing_type=sa.String(length=8), type_=sa.String(length=12))
        batch.create_unique_constraint(
            "uq_token_per_branch_day", ["site_id", "queue_date", "token"]
        )
    with op.batch_alter_table("sync_enrolment") as batch:
        batch.add_column(
            sa.Column("opd_mark", sa.String(length=4), nullable=False, server_default="")
        )


def downgrade() -> None:
    with op.batch_alter_table("sync_enrolment") as batch:
        batch.drop_column("opd_mark")
    with op.batch_alter_table("opd_queue_token") as batch:
        batch.drop_constraint("uq_token_per_branch_day", type_="unique")
        batch.alter_column("token", existing_type=sa.String(length=12), type_=sa.String(length=8))
        batch.create_unique_constraint("uq_token_per_day", ["queue_date", "token"])
