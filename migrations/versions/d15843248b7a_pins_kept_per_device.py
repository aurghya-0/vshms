"""PINs kept per device

Revision ID: d15843248b7a
Revises: c93317f470c8
Create Date: 2026-12-05 16:18:06.426534

Cloud sync part 2 (docs/SYNC.md). A PIN, its wrong-try count and lockout move off the synced
``core_user`` table into ``core_device_pin``, which never syncs. Existing PINs are copied
across, and ``pin_*`` keys are removed from outbox snapshots not yet pushed, so no PIN hash is
ever sent to the relay.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d15843248b7a"
down_revision: str | Sequence[str] | None = "c93317f470c8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PIN_KEYS = ("pin_hash", "pin_failures", "pin_locked_until")


def _scrub_outbox(bind: sa.Connection) -> None:
    outbox = sa.table(
        "sync_outbox", sa.column("seq", sa.Integer), sa.column("table_name", sa.String),
        sa.column("snapshot", sa.Text),
    )  # fmt: skip
    rows = bind.execute(
        sa.select(outbox.c.seq, outbox.c.snapshot).where(outbox.c.table_name == "core_user")
    ).all()
    for seq, snapshot in rows:
        data = json.loads(snapshot)
        if not any(key in data for key in PIN_KEYS):
            continue
        for key in PIN_KEYS:
            data.pop(key, None)
        text = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        bind.execute(sa.update(outbox).where(outbox.c.seq == seq).values(snapshot=text))


def upgrade() -> None:
    op.create_table(
        "core_device_pin",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("pin_hash", sa.String(length=200), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["core_user.id"]),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.execute(
        "INSERT INTO core_device_pin (user_id, pin_hash, failures, locked_until) "
        "SELECT id, pin_hash, pin_failures, pin_locked_until FROM core_user "
        "WHERE pin_hash != '' OR pin_failures != 0 OR pin_locked_until IS NOT NULL"
    )
    with op.batch_alter_table("core_user", schema=None) as batch_op:
        batch_op.drop_column("pin_hash")
        batch_op.drop_column("pin_locked_until")
        batch_op.drop_column("pin_failures")
    _scrub_outbox(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("core_user", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("pin_failures", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("pin_locked_until", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("pin_hash", sa.String(length=200), nullable=False, server_default="")
        )
    op.execute(
        "UPDATE core_user SET "
        "pin_hash = (SELECT pin_hash FROM core_device_pin p WHERE p.user_id = core_user.id), "
        "pin_failures = (SELECT failures FROM core_device_pin p WHERE p.user_id = core_user.id), "
        "pin_locked_until = (SELECT locked_until FROM core_device_pin p "
        "WHERE p.user_id = core_user.id) "
        "WHERE id IN (SELECT user_id FROM core_device_pin)"
    )
    op.drop_table("core_device_pin")
