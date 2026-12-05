"""First-start screen: the run script's ``.env`` questions, asked in the app instead.

When the app reads its own settings and finds no ``.env`` (a new install, or the run script
started with ``-NoQuestions``), every page opened on this computer goes to ``/first-start`` until
the questions are answered or skipped. The answers are checked with the same rules as the
terminal questions (``vshms.envfile``) and written to ``.env``; the app must then be started
again to use them, because the device code and hospital details are read once, at start-up.

Safety:
- Only a browser on this computer (127.0.0.1) is sent here or may answer. On a hospital LAN,
  another PC sees the normal app.
- The form is always CSRF-checked, even before anyone has signed in (``auth.csrf_protect``), so
  a web page open in the same browser cannot post its own answers (a cloud address, say).
- Only the questions' own settings can be written, and an existing ``.env`` is never replaced.
"""

import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vshms import envfile
from vshms.i18n import LANGUAGES
from vshms.ui.routes import render

PATH = "/first-start"
LOCAL_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost"})
# Pages that work during first start: the screen itself, its styles and the health check.
PASSED = ("/static/", "/health", PATH)

router = APIRouter()


def env_to_ask(cwd: Path, environ: Mapping[str, str]) -> Path | None:
    """The ``.env`` the first-start screen should write, or ``None`` if there is nothing to ask:
    the file exists already, or settings come from ``VSHMS_`` environment variables instead."""
    path = cwd / ".env"
    if path.exists() or any(key.startswith("VSHMS_") for key in environ):
        return None
    return path


def pending(request: Request) -> Path | None:
    """The ``.env`` still to be written, if this request comes from this computer."""
    path: Path | None = getattr(request.app.state, "first_start_env", None)
    if path is None or request.client is None or request.client.host not in LOCAL_CLIENTS:
        return None
    if path.exists():  # written some other way (by hand, or setup-env in a terminal)
        request.app.state.first_start_env = None
        return None
    return path


def install_first_start(app: FastAPI, env_path: Path | None) -> None:
    app.state.first_start_env = env_path

    @app.middleware("http")
    async def send_to_first_start(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if (
            request.method == "GET"
            and not request.url.path.startswith(PASSED)
            and pending(request) is not None
        ):
            return RedirectResponse(PATH, status_code=303)
        return await call_next(request)

    app.include_router(router)


def _page(
    request: Request,
    values: Mapping[str, str],
    problems: Mapping[str, str],
    *,
    cloud: bool,
    status_code: int = 200,
) -> Response:
    defaults = {q.key: q.default for q in [*envfile.HOSPITAL, *envfile.COMPUTER, *envfile.CLOUD]}
    return render(
        request, "first_start.html",
        {"values": {**defaults, **values}, "problems": problems, "cloud": cloud,
         "env_name": ".env", "languages": LANGUAGES},
        status_code=status_code,
    )  # fmt: skip


@router.get(PATH, response_class=HTMLResponse)
def first_start_page(request: Request) -> Response:
    if pending(request) is None:
        return RedirectResponse("/", status_code=303)
    return _page(request, {}, {}, cloud=False)


@router.post(PATH, response_class=HTMLResponse)
async def first_start_answers(request: Request) -> Response:
    path = pending(request)
    if path is None:
        return RedirectResponse("/", status_code=303)
    form = await request.form()
    values = {key: value for key, value in form.items() if isinstance(value, str)}
    if values.get("action") == "skip":
        # Like pressing Ctrl+C at the terminal questions: nothing is written, and the questions
        # come back the next time the app starts.
        request.app.state.first_start_env = None
        return RedirectResponse("/", status_code=303)
    cloud = values.get("cloud") == "yes"
    answers, problems = envfile.check_answers(values, cloud=cloud)
    if problems:
        return _page(request, values, problems, cloud=cloud, status_code=422)
    try:
        envfile.write_new(path, envfile.render(answers))
    except FileExistsError:
        request.app.state.first_start_env = None
        return render(request, "first_start_done.html", {"written": False, "path": str(path)})
    request.app.state.first_start_env = None
    return render(request, "first_start_done.html", {"written": True, "path": str(path)})


def env_for_this_start() -> Path | None:
    """For an app that reads its own settings: the ``.env`` to ask for in the current folder."""
    return env_to_ask(Path.cwd(), os.environ)
