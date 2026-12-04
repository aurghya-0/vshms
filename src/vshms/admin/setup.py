"""SQLAdmin at /admin for master data (task B4).

* Sign-in reuses the app's own session (B3): there is no second login. Someone not signed in is
  sent to /login; a signed-in person without ``admin.masters`` gets the denied page.
* Nothing can be deleted here: departments and practitioners are switched off with ``Active``,
  users likewise (CLAUDE.md: soft-delete with a tombstone, never hard-delete).
* Password and PIN hashes are never shown or editable; set them with ``vshms set-password``.
* Every create or change is written to the audit log, with the field names that changed (never
  the values: they may be personal data).
"""

import secrets
from typing import Any, ClassVar
from urllib.parse import urlsplit

from fastapi import FastAPI
from sqladmin import Admin, ModelView
from sqladmin.authentication import AuthenticationBackend
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from vshms.admin.models import Department, Practitioner
from vshms.billing.models import ServiceRate
from vshms.core import accounts, audit
from vshms.core.clock import system_clock

PERMISSION = "admin.masters"


UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _same_origin(request: Request) -> bool:
    """A browser states where a form was sent from. If it says another site, refuse; a request
    with no ``Origin`` (some older browsers, scripts) is left to the SameSite=Lax cookie."""
    origin = request.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == request.headers.get("host", "")


def _main(request: Request) -> FastAPI:
    """The admin sub-app, which shares ``app.state`` with VSHMS (see ``mount_admin``)."""
    app: FastAPI = request.app
    return app


class SessionBackend(AuthenticationBackend):
    def __init__(self) -> None:
        super().__init__(secret_key=secrets.token_hex(16))  # never used: see below
        # The app's own SessionMiddleware already wraps this sub-app; a second one would hide
        # the real session behind a different cookie.
        self.middlewares = []

    async def login(self, request: Request) -> Response | bool:
        return RedirectResponse("/login?next=/admin", status_code=303)

    async def logout(self, request: Request) -> Response | bool:
        return RedirectResponse("/", status_code=303)

    async def authenticate(self, request: Request) -> Response | bool:
        principal = _main(request).state.authenticate(request)
        if principal is None:
            return RedirectResponse("/login?next=/admin", status_code=303)
        if request.method in UNSAFE_METHODS and not _same_origin(request):
            return False  # the admin forms carry no CSRF token, so refuse cross-site posts
        return PERMISSION in principal.permissions

    async def get_user_id(self, request: Request) -> Any:
        principal = _main(request).state.authenticate(request)
        return principal.user_id if principal else None


class _Audited(ModelView):
    can_delete = False
    entity = ""

    async def after_model_change(
        self, data: dict[str, Any], model: Any, is_created: bool, request: Request
    ) -> None:
        principal = _main(request).state.authenticate(request)
        with _main(request).state.session_factory() as session:
            audit.record(
                session,
                action=f"{self.entity}.{'created' if is_created else 'changed'}",
                now=system_clock(),
                actor_id=principal.user_id if principal else "",
                entity_type=self.entity,
                entity_id=str(model.id),
                detail={"via": "admin", "fields": ",".join(sorted(data))[:150]},
            )
            session.commit()


class UserAdmin(_Audited, model=accounts.User):
    entity = "user"
    name, name_plural, icon = "User", "Users", "fa-solid fa-user"
    column_list: ClassVar[list[Any]] = [
        accounts.User.username,
        accounts.User.full_name,
        accounts.User.active,
    ]
    column_searchable_list: ClassVar[list[Any]] = [accounts.User.username, accounts.User.full_name]
    form_columns: ClassVar[list[Any]] = [
        accounts.User.username,
        accounts.User.full_name,
        accounts.User.active,
        accounts.User.language,
    ]


class RoleAdmin(_Audited, model=accounts.Role):
    entity = "role"
    name, name_plural, icon = "Role", "Roles", "fa-solid fa-id-badge"
    column_list: ClassVar[list[Any]] = [accounts.Role.code, accounts.Role.name]
    form_columns: ClassVar[list[Any]] = [accounts.Role.code, accounts.Role.name]


class DepartmentAdmin(_Audited, model=Department):
    entity = "department"
    name, name_plural, icon = "Department", "Departments", "fa-solid fa-hospital"
    column_list: ClassVar[list[Any]] = [Department.code, Department.name, Department.active]
    form_columns: ClassVar[list[Any]] = [Department.code, Department.name, Department.active]


class PractitionerAdmin(_Audited, model=Practitioner):
    entity = "practitioner"
    name, name_plural, icon = "Practitioner", "Practitioners", "fa-solid fa-user-doctor"
    column_list: ClassVar[list[Any]] = [
        Practitioner.full_name,
        Practitioner.registration_number,
        Practitioner.department,
        Practitioner.token_prefix,
        Practitioner.active,
    ]
    column_searchable_list: ClassVar[list[Any]] = [
        Practitioner.full_name,
        Practitioner.registration_number,
    ]
    form_columns: ClassVar[list[Any]] = [
        Practitioner.full_name,
        Practitioner.qualification,
        Practitioner.council,
        Practitioner.registration_number,
        Practitioner.department,
        Practitioner.token_prefix,
        Practitioner.queue_note,
        Practitioner.active,
    ]


class ServiceRateAdmin(_Audited, model=ServiceRate):
    entity = "service_rate"
    name, name_plural, icon = "Service rate", "Service rates", "fa-solid fa-indian-rupee-sign"
    column_list: ClassVar[list[Any]] = [
        ServiceRate.code,
        ServiceRate.name,
        ServiceRate.department,
        ServiceRate.rate_paise,
        ServiceRate.active,
    ]
    column_labels: ClassVar[dict[Any, str]] = {ServiceRate.rate_paise: "Rate (paise)"}
    column_searchable_list: ClassVar[list[Any]] = [ServiceRate.code, ServiceRate.name]
    form_columns: ClassVar[list[Any]] = [
        ServiceRate.code,
        ServiceRate.name,
        ServiceRate.department,
        ServiceRate.rate_paise,
        ServiceRate.active,
    ]


def mount_admin(app: FastAPI) -> Admin:
    admin = Admin(
        app,
        session_maker=app.state.session_factory,
        authentication_backend=SessionBackend(),
        title="VSHMS admin",
        base_url="/admin",
    )
    admin.admin.state = app.state  # the sub-app sees the same settings, sessions and sign-in
    for view in (UserAdmin, RoleAdmin, DepartmentAdmin, PractitionerAdmin, ServiceRateAdmin):
        admin.add_view(view)
    return admin
