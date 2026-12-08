"""The hospital's old patient number, kept when a patient list is imported

Revision ID: b08a0187a297
Revises: 011305b748fd
Create Date: 2026-12-08

``patient.old_number`` holds the number the hospital used before VSHMS (vshms.patients.importer),
searchable so old cards and files can still be looked up. Empty for every patient registered in
VSHMS, including all patients already in the database.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b08a0187a297"
down_revision: str | Sequence[str] | None = "011305b748fd"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("patient", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("old_number", sa.String(length=40), server_default="", nullable=False)
        )
        batch_op.create_index(batch_op.f("ix_patient_old_number"), ["old_number"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("patient", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_patient_old_number"))
        batch_op.drop_column("old_number")
