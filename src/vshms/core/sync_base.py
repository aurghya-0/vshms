"""The ``SyncBase`` mixin every syncable model inherits (PLAN.md section 5.4, task A1).

This is the column contract other tracks build against. Stamping ``site_id``, ``device_id`` and
``updated_hlc`` and writing the outbox entry happen in the session events of task A3; until
those land the columns hold their defaults, which a later migration back-fills.
"""

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, String, false
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.ids import uuid7


def utc_now() -> datetime:
    return datetime.now(UTC)


class SyncBase:
    """UUIDv7 ``id``, origin (``site_id``, ``device_id``), ``created_at``, HLC and tombstone."""

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid7)
    site_id: Mapped[str] = mapped_column(String(16), default="", server_default="")
    device_id: Mapped[str] = mapped_column(String(16), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_hlc: Mapped[str] = mapped_column(String(40), default="", server_default="")
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
