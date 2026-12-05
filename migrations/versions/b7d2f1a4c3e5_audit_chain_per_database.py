"""Audit chain per database, so other computers' audit events can be merged

Revision ID: b7d2f1a4c3e5
Revises: a6c1e0f3b2d4
Create Date: 2026-12-05

Each database gets a random chain id. Its existing events keep their order and hashes and take
that id, so the chain carries on unchanged; ``seq`` becomes unique per chain, not per table.
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7d2f1a4c3e5"
down_revision: str | Sequence[str] | None = "a6c1e0f3b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Names for the unnamed UNIQUE (seq) the table was created with, so batch mode can drop it.
NAMES = {"uq": "uq_%(table_name)s_%(column_0_name)s"}


def _old_unique(dialect: str) -> str:
    return "core_audit_event_seq_key" if dialect == "postgresql" else "uq_core_audit_event_seq"


def upgrade() -> None:
    chain_table = op.create_table(
        "core_audit_chain",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(length=40), nullable=False),
    )
    chain = uuid.uuid4().hex
    op.bulk_insert(chain_table, [{"id": 1, "chain": chain}])
    with op.batch_alter_table("core_audit_event", naming_convention=NAMES) as batch:
        batch.add_column(
            sa.Column("chain", sa.String(length=40), nullable=False, server_default="")
        )
        batch.drop_constraint(_old_unique(op.get_context().dialect.name), type_="unique")
    op.execute(sa.text("UPDATE core_audit_event SET chain = :c").bindparams(c=chain))
    with op.batch_alter_table("core_audit_event") as batch:
        batch.create_unique_constraint("uq_core_audit_event_chain_seq", ["chain", "seq"])


def downgrade() -> None:
    # Only safe while this database holds its own chain alone (nothing pulled yet).
    with op.batch_alter_table("core_audit_event", naming_convention=NAMES) as batch:
        batch.drop_constraint("uq_core_audit_event_chain_seq", type_="unique")
        batch.create_unique_constraint(_old_unique(op.get_context().dialect.name), ["seq"])
        batch.drop_column("chain")
    op.drop_table("core_audit_chain")
