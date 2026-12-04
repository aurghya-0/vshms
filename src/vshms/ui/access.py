"""Who may use the stock and pharmacy screens.

There is no real sign-in yet (tasks B2/B3), so the signed-in "demo user" holds the permissions in
``app.state.ui_permissions``, which ``create_app`` sets to everything the stock screens need.
That is a stand-in: when B3 lands, ``ui_user`` reads the real session instead and nothing else
in the routes changes. Tests set ``ui_permissions`` to a smaller set to check the denied case.
"""

from collections.abc import Callable

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException

from vshms.core.permissions import Principal

DEMO_USER_ID = "demo-user"

# Every permission code the stock and pharmacy screens use (see docs/STOCK.md).
STOCK_PERMISSIONS = frozenset(
    {
        "stock.view", "stock.receive", "stock.issue", "stock.adjust", "stock.void",
        "purchasing.order", "purchasing.approve", "indent.request", "indent.approve",
        "indent.issue", "pharmacy.dispense", "pharmacy.return",
    }
)  # fmt: skip

# Everything the demo user may do: the stock permissions plus switching modules.
UI_PERMISSIONS = STOCK_PERMISSIONS | {"settings.modules"}


def ui_user(request: Request) -> Principal:
    permissions: frozenset[str] = request.app.state.ui_permissions
    return Principal(DEMO_USER_ID, permissions)


def require_ui(permission: str) -> Callable[[Principal], Principal]:
    def check(principal: Principal = Depends(ui_user)) -> Principal:  # noqa: B008
        if permission not in principal.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have permission")
        return principal

    return check


def install_denied_page(app: FastAPI) -> None:
    """A refused screen shows a plain page; the JSON API keeps its JSON error."""

    @app.exception_handler(StarletteHTTPException)
    async def handle(request: Request, error: StarletteHTTPException) -> Response:
        if error.status_code == status.HTTP_403_FORBIDDEN and not request.url.path.startswith(
            "/api/"
        ):
            from vshms.ui.routes import render

            return render(request, "errors/denied.html", {"nav": ""}, status_code=403)
        return await http_exception_handler(request, error)
