"""The device status shown in the side rail: working offline, and when the last backup was."""

from datetime import datetime
from typing import Any

from fastapi import Request

from vshms.core import backup
from vshms.i18n import t


def device_status(request: Request, now: datetime) -> dict[str, Any]:
    settings = request.app.state.settings
    latest = backup.latest_snapshot_time(settings.backup_dir)
    if latest is None:
        long = short = t(request, "No backup yet")
    else:
        minutes = max(0, int((now - latest).total_seconds() // 60))
        if minutes < 60:
            ago = t(request, "%(n)d min ago") % {"n": minutes}
        elif minutes < 60 * 48:
            ago = t(request, "%(n)d h ago") % {"n": minutes // 60}
        else:
            ago = t(request, "%(n)d days ago") % {"n": minutes // 1440}
        long = t(request, "Last backup %(when)s") % {"when": ago}
        short = t(request, "Backup %(when)s") % {"when": ago}
    return {
        "mode": t(request, "Solo · works offline"),
        "short": t(request, "Works offline"),
        "backup": long,
        "short_backup": short,
    }
