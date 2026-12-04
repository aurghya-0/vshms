"""Jinja2 environment shared by every screen: templates directory, filters and globals."""

from pathlib import Path

from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from vshms.ui import filters, stockfmt
from vshms.ui.barcode import code128_svg
from vshms.ui.words import rupees_in_words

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
templates.env.filters["words"] = rupees_in_words
templates.env.filters["paise"] = lambda p: filters.inr(stockfmt.paise_to_rupees(p))
templates.env.filters["expiry_mmyy"] = stockfmt.expiry_text
templates.env.filters["pack_text"] = stockfmt.pack_text
templates.env.globals["expiry_state"] = stockfmt.expiry_state


def barcode(text: str, label: str = "") -> Markup:
    """A scannable Code 128 barcode as inline SVG. Safe to mark as markup: the SVG is built from
    numbers and an escaped label only."""
    return Markup(code128_svg(text, label))  # noqa: S704


templates.env.filters["barcode"] = barcode
templates.env.globals["_"] = _


def static(path: str) -> str:
    """Root-relative URL of a vendored asset. Relative, so it works under any hostname."""
    return f"/static/{path}"


templates.env.globals["static"] = static
