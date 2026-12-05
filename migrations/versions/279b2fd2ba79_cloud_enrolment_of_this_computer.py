"""Cloud enrolment of this computer

Revision ID: 279b2fd2ba79
Revises: d15843248b7a
Create Date: 2026-12-05 16:31:28.579921

Cloud sync part 3 (docs/SYNC.md): the local, never-synced record of which hospital, branch and
device code the relay gave this computer.

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "279b2fd2ba79"
down_revision: str | Sequence[str] | None = "d15843248b7a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sync_enrolment",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("relay_url", sa.String(length=300), nullable=False),
        sa.Column("hospital_code", sa.String(length=16), nullable=False),
        sa.Column("hospital_name", sa.String(length=200), nullable=False),
        sa.Column("site_code", sa.String(length=4), nullable=False),
        sa.Column("site_name", sa.String(length=200), nullable=False),
        sa.Column("device_code", sa.String(length=4), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("label", sa.String(length=60), nullable=False),
        sa.Column("token", sa.String(length=100), nullable=False),
        sa.Column("enrolled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_contact_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pulled_seq", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("sync_enrolment")
