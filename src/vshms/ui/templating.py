"""Jinja2 environment shared by every screen: templates directory, filters and globals."""

from pathlib import Path

from fastapi.templating import Jinja2Templates

from vshms.ui import filters

PACKAGE_DIR = Path(__file__).resolve().parent.parent


def _(text: str) -> str:
    """Translation hook. Returns the text unchanged until task B5 adds Babel and language packs.

    Every user-visible string in a template goes through ``_()`` so it can be translated later.
    """
    return text


templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
templates.env.filters["inr"] = filters.inr
templates.env.filters["dmy"] = filters.dmy
templates.env.filters["hm"] = filters.hm
templates.env.globals["_"] = _


def static(path: str) -> str:
    """Root-relative URL of a vendored asset. Relative, so it works under any hostname."""
    return f"/static/{path}"


templates.env.globals["static"] = static
