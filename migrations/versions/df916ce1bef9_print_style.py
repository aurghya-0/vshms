"""How printouts look: the header colour and the style of printed reports

Revision ID: df916ce1bef9
Revises: b8d41f6c2e09
Create Date: 2026-12-08

``print_style`` holds one row for the whole hospital (vshms.admin.print_style). With no row,
printouts keep the colour from the settings file and the classic report style, as before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "df916ce1bef9"
down_revision: str | Sequence[str] | None = "b8d41f6c2e09"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "print_style",
        sa.Column("header_colour", sa.String(length=8), server_default="", nullable=False),
        sa.Column("report_theme", sa.String(length=8), server_default="classic", nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("device_id", sa.String(length=16), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_hlc", sa.String(length=40), server_default="", nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("print_style")
