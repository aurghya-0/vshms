"""Plain words for the relay's refusals on the staff and computers screens (docs/SYNC.md)."""

from fastapi import Request

from vshms.i18n import t

MESSAGES = {
    "wrong_password": "Your own password is not right. It is the password you use the first "
    "time on a computer.",
    "locked": "Too many wrong passwords. Your account is locked until %(until)s.",
    "bad_request": "Fill in the temporary password and your own password.",
    "too_short": "A password needs at least 8 characters.",
    "username_taken": "Someone else in the hospital already has this username. Ask your VSHMS "
    "provider.",
    "inactive": "Your account is switched off.",
    "offline": "This needs the internet, and the cloud could not be reached. Nothing was "
    "changed. Try again when the internet is back.",
    "device_revoked": "This computer has been disconnected from the hospital, so it can't "
    "change anything online. Nothing was changed.",
    "unknown_device": "That computer is not one of this hospital's.",
}


def message(request: Request, code: str, until: str = "") -> str:
    text = MESSAGES.get(code, "The cloud refused the change (%(code)s). Nothing was changed.")
    return t(request, text) % {"until": until[:16].replace("T", " "), "code": code}
