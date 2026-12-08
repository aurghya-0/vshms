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
    "opd.triage": "Take OPD vitals before the doctor sees the patient",
    "opd.consult": "Write and sign OPD consultations and prescriptions",
    "billing.create": "Make OPD bills and take payment",
    "billing.view": "Open and reprint bills",
    "billing.refund": "Refund or cancel a bill",
    "billing.close": "Close the day's takings on this computer",
    "reports.view": "See reports: collections, census, doctor-wise revenue, dues, closings",
    "stock.view": "See stock, batches and alerts",
    "stock.quantities": "See stock quantities, prices and values (else status and expiry only)",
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
    "pharmacy.dispense_scheduled": "Dispense Schedule H, H1, X and narcotic drugs",
    "pharmacy.return": "Take back medicines from a sale",
    "ipd.view": "See admitted patients and the bed board",
    "ipd.admit": "Admit patients to a bed",
    "ipd.transfer": "Move admitted patients between beds",
    "ipd.discharge": "Discharge patients",
    "ipd.enter_late": "Enter admissions, transfers and discharges after the event, with a reason",
    "ipd.charge": "Add charges to an inpatient's account",
    "ipd.deposit": "Take deposits from inpatients' families",
    "ipd.bill": "Make interim and final inpatient bills",
    "ipd.clear": "Tick discharge clearance items (medicines, nursing, belongings)",
    "nursing.chart": "Chart vitals, intake and output, nursing notes and care plans",
    "nursing.transcribe": "Transcribe the doctor's written drug orders into the drug chart",
    "settings.modules": "Turn modules on and off",
    "admin.masters": "Open the master-data screens (users, roles, departments)",
    "audit.view": "See the audit log: who did what and when",
}

# Who holds what by default. A small hospital gives one person several roles; what they may do
# is the union. Workflow defaults, not statutory values, except where marked.
_PHARMACY = {
    "stock.view", "stock.quantities", "stock.masters", "stock.receive", "stock.issue",
    "stock.adjust", "purchasing.order", "indent.request", "indent.issue", "pharmacy.dispense",
    "pharmacy.return", "pharmacy.dispense_scheduled", "patient.view",
}  # fmt: skip
# Nurses and reception may dispense and see stock, but not scheduled drugs.
# TODO(compliance): verify with the mentor. The Drugs and Cosmetics Rules 1945 and the Pharmacy
# Act 1948 expect Schedule H, H1, X and narcotic drugs to be dispensed by or under a registered
# pharmacist; a hospital can grant "pharmacy.dispense_scheduled" to other roles if it decides so.
_COUNTER = {"pharmacy.dispense", "stock.view"}
# Seeing how much stock there is (quantities, prices, values) is for the pharmacy and the
# manager; others see only whether a medicine is in stock, low or out, and batch expiry.
# Admitting and moving patients is done at the desk and on the ward; discharging is the doctor's
# decision; entering a stay after the event, or cancelling one, can change a bill, so only the
# manager (and the administrator) may.
_IPD_DESK = {"ipd.view", "ipd.admit", "ipd.transfer"}
# Refunds and cancelling inpatient receipts or bills reuse "billing.refund", as for OPD bills.
# Discharge clearance is ticked on the ward and at the desk ("ipd.clear"); letting a patient go
# with an item not met (an unpaid balance, say) is the manager's call ("ipd.enter_late").

# Role code -> (display name, permission codes). One user can hold several roles.
DEFAULT_ROLES: dict[str, tuple[str, frozenset[str]]] = {
    "reception": (
        "Reception",
        frozenset({"patient.register", "patient.view", "queue.manage", "billing.create",
                   "billing.view", "billing.close", "ipd.deposit", "ipd.clear", "opd.triage"}
                  | _COUNTER | _IPD_DESK),
    ),
    "doctor": (
        "Doctor",
        frozenset({"patient.view", "queue.manage", "stock.view", "ipd.view", "ipd.discharge",
                   "opd.consult"}),
    ),
    "nurse": (
        "Nurse",
        frozenset({"patient.view", "indent.request", "ipd.charge", "ipd.clear", "nursing.chart",
                   "nursing.transcribe", "opd.triage"}
                  | _COUNTER | _IPD_DESK),
    ),
    "pharmacist": ("Pharmacist", frozenset(_PHARMACY | {"ipd.view"})),
    "manager": (
        "Manager",
        frozenset({"patient.view", "billing.view", "stock.view", "stock.quantities",
                   "purchasing.approve",
                   "indent.approve", "ipd.view", "ipd.enter_late", "reports.view"}),
    ),
    "lab": ("Laboratory", frozenset({"patient.view"})),
    "billing": (
        "Billing",
        frozenset({"patient.view", "billing.create", "billing.view", "billing.refund",
                   "billing.close", "ipd.view", "ipd.charge", "ipd.deposit", "ipd.bill",
                   "ipd.clear", "reports.view"}),
    ),
    "admin": ("Administrator", frozenset(CATALOGUE)),
}  # fmt: skip
# Held by the administrator role only, by design: staff and system settings, and voiding stock.
ADMIN_ONLY = frozenset({"settings.modules", "admin.masters", "stock.void"})
