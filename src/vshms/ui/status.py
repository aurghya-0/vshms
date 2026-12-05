"""The device status shown in the side rail: how this computer syncs (or that it works on its
own), and when the last backup was."""

from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from sqlalchemy.exc import OperationalError

from vshms.core import backup
from vshms.core.clock import INDIA
from vshms.i18n import t
from vshms.sync import device


def _ago(request: Request, now: datetime, then: datetime) -> str:
    minutes = max(0, int((now - then).total_seconds() // 60))
    if minutes < 60:
        return t(request, "%(n)d min ago") % {"n": minutes}
    if minutes < 60 * 48:
        return t(request, "%(n)d h ago") % {"n": minutes // 60}
    return t(request, "%(n)d days ago") % {"n": minutes // 1440}


def _aware(value: datetime) -> datetime:
    """SQLite gives stored times back without a zone; they were stored in UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def sync_status(request: Request, now: datetime) -> tuple[str, str]:
    """(long, short) words for how this computer syncs."""
    state = request.app.state
    if not (state.settings.online and getattr(state, "enrolled", False)):
        return t(request, "Solo · works offline"), t(request, "Works offline")
    try:
        with state.session_factory() as session:
            enrolment = device.current(session)
    except OperationalError:
        enrolment = None
    if enrolment is None:
        return t(request, "Not connected"), t(request, "Not connected")
    if enrolment.revoked_at is not None:
        return t(request, "Computer revoked · not syncing"), t(request, "Revoked")
    if enrolment.offline_since is not None:
        since = _aware(enrolment.offline_since).astimezone(INDIA).strftime("%I:%M %p").lstrip("0")
        return t(request, "Offline since %(when)s") % {"when": since}, t(request, "Offline")
    if enrolment.backfilled_at is None or enrolment.last_contact_at is None:  # no push yet
        return t(request, "Not synced yet"), t(request, "Not synced")
    ago = _ago(request, now, _aware(enrolment.last_contact_at))
    return t(request, "Synced %(when)s") % {"when": ago}, t(request, "Synced")


def device_status(request: Request, now: datetime) -> dict[str, Any]:
    settings = request.app.state.settings
    latest = backup.latest_snapshot_time(settings.backup_dir)
    if latest is None:
        long = short = t(request, "No backup yet")
    else:
        ago = _ago(request, now, latest)
        long = t(request, "Last backup %(when)s") % {"when": ago}
        short = t(request, "Backup %(when)s") % {"when": ago}
    mode, short_mode = sync_status(request, now)
    return {"mode": mode, "short": short_mode, "backup": long, "short_backup": short}
