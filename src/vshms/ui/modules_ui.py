"""Module switches in the UI: the gate on each module's routes, the "not turned on" page, and
the Modules settings screen."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from vshms.api.deps import DbSession, ModuleOff, Now, enabled_for
from vshms.core import modules
from vshms.core.permissions import Principal
from vshms.ui import formparse
from vshms.ui.access import require_ui

router = APIRouter()
Manager = Annotated[Principal, Depends(require_ui("settings.modules"))]


def install_module_handler(app: FastAPI) -> None:
    @app.exception_handler(ModuleOff)
    async def off(request: Request, error: ModuleOff) -> Response:
        name = modules.BY_CODE[error.code].name
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": f"{name} is not turned on"}, status_code=404)
        from vshms.ui.routes import render

        return render(
            request,
            "errors/module_off.html",
            {"module": modules.BY_CODE[error.code], "nav": ""},
            status_code=404,
        )


@router.get("/settings/modules", response_class=HTMLResponse)
def modules_page(request: Request, _: Manager, done: str = "", problem: str = "") -> Response:
    from vshms.ui.routes import render

    on = enabled_for(request)
    return render(
        request, "settings/modules.html",
        {
            "registry": modules.REGISTRY, "by_code": modules.BY_CODE, "on": on, "done": done,
            "presets": modules.PRESETS,
            "problem": problem, "nav": "settings",
        },
    )  # fmt: skip


@router.post("/settings/modules")
async def modules_save(request: Request, db: DbSession, user: Manager, now: Now) -> Response:
    form = await request.form()
    wanted = set(formparse.column(form, "on"))
    built = [m for m in modules.REGISTRY if m.available]
    # Turn on first (what a module needs before the module), then turn off (the module before
    # what it needs), so a valid end state never trips over the order of the changes.
    turn_on = sorted((m for m in built if m.code in wanted), key=lambda m: len(m.requires))
    turn_off = sorted((m for m in built if m.code not in wanted), key=lambda m: -len(m.requires))
    try:
        changed = False
        for module in turn_on:
            changed |= modules.set_enabled(
                db, code=module.code, enabled=True, actor_id=user.user_id, now=now
            )
        for module in turn_off:
            changed |= modules.set_enabled(
                db, code=module.code, enabled=False, actor_id=user.user_id, now=now
            )
        db.commit()
    except modules.ModuleError as error:
        db.rollback()
        return RedirectResponse(f"/settings/modules?problem={quote(str(error))}", status_code=303)
    message = "Saved." if changed else "No changes."
    return RedirectResponse(f"/settings/modules?done={quote(message)}", status_code=303)


@router.post("/settings/modules/preset")
async def modules_preset(request: Request, db: DbSession, user: Manager, now: Now) -> Response:
    """One click for a whole set-up: the whole hospital, or the pharmacy and stock only."""
    form = await request.form()
    code = form.get("preset")
    try:
        changed = modules.apply_preset(
            db, code=code if isinstance(code, str) else "", actor_id=user.user_id, now=now
        )
        db.commit()
    except modules.ModuleError as error:
        db.rollback()
        return RedirectResponse(f"/settings/modules?problem={quote(str(error))}", status_code=303)
    message = "Saved." if changed else "No changes."
    return RedirectResponse(f"/settings/modules?done={quote(message)}", status_code=303)
