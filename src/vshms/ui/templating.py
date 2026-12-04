"""Jinja2 environment shared by every screen: templates directory, filters and globals."""

from pathlib import Path

from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from jinja2.runtime import Context

from vshms import i18n
from vshms.ui import filters, stockfmt
from vshms.ui.barcode import code128_parts
from vshms.ui.words import rupees_in_words

PACKAGE_DIR = Path(__file__).resolve().parent.parent


@pass_context
def _(context: Context, text: str) -> str:
    """Translate ``text`` for the page being rendered (its ``lang``); English if unknown."""
    request = context.get("request")
    tables = getattr(request.app.state, "translations", {}) if request else {}
    return i18n.translate(tables, str(context.get("lang", i18n.DEFAULT_LANGUAGE)), text)


templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
templates.env.filters["inr"] = filters.inr
templates.env.filters["dmy"] = filters.dmy
templates.env.filters["rupees"] = filters.rupees
templates.env.filters["hm"] = filters.hm
templates.env.filters["words"] = rupees_in_words
templates.env.filters["paise"] = lambda p: filters.inr(stockfmt.paise_to_rupees(p))
templates.env.filters["expiry_mmyy"] = stockfmt.expiry_text
templates.env.filters["pack_text"] = stockfmt.pack_text
templates.env.globals["expiry_state"] = stockfmt.expiry_state


templates.env.globals["barcode_parts"] = code128_parts
templates.env.globals["_"] = _


def static(path: str) -> str:
    """Root-relative URL of a vendored asset. Relative, so it works under any hostname."""
    return f"/static/{path}"


templates.env.globals["static"] = static
