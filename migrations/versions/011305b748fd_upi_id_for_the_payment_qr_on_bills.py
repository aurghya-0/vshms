"""The hospital's UPI ID for the payment QR on bills

Revision ID: 011305b748fd
Revises: df916ce1bef9
Create Date: 2026-12-08

``upi_payee`` holds one row for the whole hospital (vshms.admin.upi). With no row, or a blank
UPI ID, bills print no QR, as before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "011305b748fd"
down_revision: str | Sequence[str] | None = "df916ce1bef9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "upi_payee",
        sa.Column("vpa", sa.String(length=100), server_default="", nullable=False),
        sa.Column("payee_name", sa.String(length=60), server_default="", nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("device_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_hlc", sa.String(length=40), server_default="", nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("upi_payee")
