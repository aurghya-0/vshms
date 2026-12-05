"""Fixed ids for settings the hospital has one of (IPD and nursing policies, module switches)

Revision ID: e1a5c4d7f6b8
Revises: d9f4b3c6e5a7
Create Date: 2026-12-05

Two computers that each create such a row now create the same one (vshms.core.ids.fixed_id), so
sync keeps the later edit instead of two rows. Existing rows take their fixed id here, along with
their unsent outbox copies. Safe because no hospital has pushed these rows yet; audit events keep
the old id as history. A copy of ``fixed_id`` is kept here so this migration never changes.
"""

import json
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e1a5c4d7f6b8"
down_revision: str | Sequence[str] | None = "d9f4b3c6e5a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FIXED = uuid.UUID("6f2c9d1e-3b7a-5c48-9e0d-2a1b4c6d8e0f")


def _fixed_id(name: str) -> str:
    return str(uuid.uuid5(_FIXED, name))


def _table(name: str) -> sa.TableClause:
    return sa.table(name, sa.column("id"), sa.column("deleted"), sa.column("created_at"),
                    sa.column("code"))  # fmt: skip


OUTBOX = sa.table("sync_outbox", sa.column("seq"), sa.column("table_name"),
                  sa.column("row_id"), sa.column("snapshot"))  # fmt: skip


def _rekey(db: sa.Connection, name: str, old: str, new: str) -> None:
    table = _table(name)
    if old == new or db.execute(sa.select(table.c.id).where(table.c.id == new)).first():
        return
    db.execute(sa.update(table).where(table.c.id == old).values(id=new))
    entries = db.execute(
        sa.select(OUTBOX.c.seq, OUTBOX.c.snapshot)
        .where(OUTBOX.c.table_name == name, OUTBOX.c.row_id == old)
    ).all()  # fmt: skip
    for seq, snapshot in entries:
        data = json.loads(snapshot)
        data["id"] = new
        text = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        db.execute(sa.update(OUTBOX).where(OUTBOX.c.seq == seq).values(row_id=new, snapshot=text))


def upgrade() -> None:
    db = op.get_bind()
    for name in ("ipd_policy", "nursing_policy"):
        table = _table(name)
        first = db.execute(
            sa.select(table.c.id).where(table.c.deleted == sa.false())
            .order_by(table.c.created_at, table.c.id).limit(1)
        ).first()  # fmt: skip
        if first is not None:
            _rekey(db, name, first[0], _fixed_id(name))
    modules = _table("core_module_setting")
    for row_id, code in db.execute(sa.select(modules.c.id, modules.c.code)).all():
        _rekey(db, "core_module_setting", row_id, _fixed_id(f"module_setting:{code}"))


def downgrade() -> None:
    """Nothing to undo: the fixed ids are valid ids under the earlier version too."""
