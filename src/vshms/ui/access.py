"""Who may use the screens, and what a refused request looks like.

The signed-in person comes from the session (``vshms.core.auth``); ``require_ui`` checks one
permission code. A request from nobody signed in goes to the sign-in page (an HTMX request is
told to redirect there); a signed-in person without the permission gets the "not allowed" page.
The JSON API keeps its JSON errors.
"""

from collections.abc import Callable
from urllib.parse import quote

from fastapi import FastAPI, Request, Response, status
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import RedirectResponse

from vshms.core.auth import CSRF_DETAIL
from vshms.core.permissions import Principal, require

require_ui: Callable[[str], Callable[[Principal], Principal]] = require


def install_denied_page(app: FastAPI) -> None:
    """Refused screens show a plain page or go to sign-in; the JSON API keeps its JSON error."""

    @app.exception_handler(StarletteHTTPException)
    async def handle(request: Request, error: StarletteHTTPException) -> Response:
        if request.url.path.startswith("/api/"):
            return await http_exception_handler(request, error)
        if error.status_code == status.HTTP_401_UNAUTHORIZED:
            if request.headers.get("hx-request"):
                return Response(status_code=401, headers={"HX-Redirect": "/login"})
            target = "/login"
            if request.method == "GET" and request.url.path != "/":
                target += f"?next={quote(request.url.path)}"
            return RedirectResponse(target, status_code=303)
        if error.status_code == status.HTTP_403_FORBIDDEN:
            from vshms.ui.routes import render

            page = "errors/session.html" if error.detail == CSRF_DETAIL else "errors/denied.html"
            return render(request, page, {"nav": ""}, status_code=403)
        return await http_exception_handler(request, error)
