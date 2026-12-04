"""``current_user`` and ``require("permission.code")``: the contract routes build against.

``create_app`` installs the authenticator that reads the signed-in session (``vshms.core.auth``).
An app with none answers 401 on every protected route: closed by default, never open by accident.
The authenticator is a function stored on ``app.state.authenticate`` (no module-level state,
CLAUDE.md rule 10); it takes the request and returns a ``Principal`` or ``None``. API tests may
install their own.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException, Request, status


@dataclass(frozen=True)
class Principal:
    """The signed-in user as far as authorisation is concerned."""

    user_id: str
    permissions: frozenset[str] = field(default_factory=frozenset)
    name: str = ""
    roles: tuple[str, ...] = ()  # role display names, for the header
    language: str = ""  # "" means the hospital default

    @property
    def initials(self) -> str:
        parts = self.name.split()
        return "".join(p[0] for p in parts[:2]).upper() or "?"

    @property
    def role_label(self) -> str:
        return ", ".join(self.roles)


Authenticator = Callable[[Request], Principal | None]


def current_user(request: Request) -> Principal:
    authenticate: Authenticator | None = getattr(request.app.state, "authenticate", None)
    principal = authenticate(request) if authenticate else None
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in required")
    return principal


def require(permission: str) -> Callable[[Principal], Principal]:
    """Dependency factory: the user must hold ``permission`` (for example ``stock.receive``)."""

    def check(principal: Principal = Depends(current_user)) -> Principal:  # noqa: B008
        if permission not in principal.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have permission")
        return principal

    return check


# ---- the permission catalogue and the default roles -------------------------------------------
# Every code a route may require, with a plain description for the role editor. Hospitals can
# change which role holds what; these are the starting points seeded on first run. They are
# workflow defaults, not statutory values.

CATALOGUE: dict[str, str] = {
    "patient.register": "Register patients and issue UHIDs",
    "patient.view": "Search and open patient records",
    "queue.manage": "Issue tokens and manage the OPD queue",
    "billing.create": "Make OPD bills and take payment",
    "billing.view": "Open and reprint bills",
    "billing.refund": "Refund or cancel a bill",
    "stock.view": "See stock, batches and alerts",
    "stock.masters": "Create items, stores and suppliers",
    "stock.receive": "Receive goods against an invoice or order",
    "stock.issue": "Issue and move stock between stores",
    "stock.adjust": "Count stock and write off",
    "stock.void": "Void a stock movement",
    "purchasing.order": "Create purchase orders",
    "purchasing.approve": "Approve, cancel or close purchase orders",
    "indent.request": "Ask the store for stock",
    "indent.approve": "Approve, reject, cancel or close indents",
    "indent.issue": "Issue stock against an indent",
    "pharmacy.dispense": "Dispense medicines at the pharmacy counter",
    "pharmacy.return": "Take back medicines from a sale",
    "settings.modules": "Turn modules on and off",
    "admin.masters": "Open the master-data screens (users, roles, departments)",
}

_STOCK_STAFF = {
    "stock.view", "stock.receive", "stock.issue", "stock.adjust", "purchasing.order",
    "indent.request", "indent.issue",
}  # fmt: skip

# Role code -> (display name, permission codes). One user can hold several roles.
DEFAULT_ROLES: dict[str, tuple[str, frozenset[str]]] = {
    "reception": (
        "Reception",
        frozenset({"patient.register", "patient.view", "queue.manage", "billing.create",
                   "billing.view"}),
    ),
    "doctor": ("Doctor", frozenset({"patient.view", "queue.manage", "stock.view"})),
    "nurse": ("Nurse", frozenset({"patient.view", "stock.view", "indent.request"})),
    "pharmacist": (
        "Pharmacist",
        frozenset(_STOCK_STAFF | {"pharmacy.dispense", "pharmacy.return", "patient.view"}),
    ),
    "lab": ("Laboratory", frozenset({"patient.view"})),
    "billing": (
        "Billing",
        frozenset({"patient.view", "billing.create", "billing.view", "billing.refund"}),
    ),
    "admin": ("Administrator", frozenset(CATALOGUE)),
}  # fmt: skip
# Held by the administrator role only, by design: approvals, voids and system settings.
ADMIN_ONLY = frozenset(
    {"settings.modules", "admin.masters", "purchasing.approve", "indent.approve", "stock.void",
     "stock.masters"}
)  # fmt: skip
