"""join day closing and optional MRP

Revision ID: 15aaec31c4d2
Revises: cd3a649a6381, f4b2c8d1a9e3
Create Date: 2026-12-06 13:18:14

Day-end closing and the optional MRP were built side by side from the same revision. This joins
the two lines; it changes nothing in the database.
"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "15aaec31c4d2"
down_revision: str | Sequence[str] | None = ("cd3a649a6381", "f4b2c8d1a9e3")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Nothing to change: only joins the two lines of migrations."""


def downgrade() -> None:
    """Nothing to change."""
