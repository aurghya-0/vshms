"""The main menu (Tally calls it the Gateway): every job this person can do here, grouped, each
with its own letter. Arrow keys and Enter, or the letter, open it; Esc from a top-level screen
comes back here, and Esc here asks to quit.

Which items show follows the modules that are on and the person's permissions, the same rules
as the navigation pane in ``base.html``.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from vshms.api.deps import enabled_for
from vshms.core.permissions import Principal, current_user


def _(text: str) -> str:  # marks a name for message extraction; the template translates it
    return text


@dataclass(frozen=True)
class Seen:
    """What decides whether an item shows: modules on, permissions held, cloud connection."""

    modules: frozenset[str]
    permissions: frozenset[str]
    online: bool

    def on(self, *codes: str) -> bool:
        return any(code in self.modules for code in codes)

    def may(self, *codes: str) -> bool:
        return set(codes) <= self.permissions


@dataclass(frozen=True)
class Item:
    letter: str  # one letter, unique across the whole menu
    label: str  # translated in the template
    href: str
    shown: Callable[[Seen], bool]


@dataclass(frozen=True)
class Section:
    title: str
    items: tuple[Item, ...]


SECTIONS: tuple[Section, ...] = (
    Section(_("Daily work"), (
        Item("Q", _("OPD queue"), "/", lambda s: s.on("opd")),
        Item("N", _("Register patient"), "/patients/new", lambda s: s.on("opd", "ipdbill")),
        Item("B", _("Billing"), "/billing/new", lambda s: s.on("opd") and s.may("billing.create")),
        Item("H", _("IPD bill"), "/ipd-bills/new",
             lambda s: s.on("ipdbill") and s.may("billing.create")),
        Item("P", _("Sell medicines"), "/pharmacy", lambda s: s.on("pharmacy")),
        Item("R", _("Goods received"), "/stock/receive", lambda s: s.on("stock")),
        Item("O", _("Orders to suppliers"), "/stock/orders", lambda s: s.on("stock")),
        Item("I", _("Ward requests"), "/stock/indents", lambda s: s.on("stock")),
        Item("D", _("Bed board"), "/ipd", lambda s: s.on("ipd")),
        Item("A", _("Admit a patient"), "/ipd/admit", lambda s: s.on("ipd")),
        Item("E", _("Enter a past stay"), "/ipd/stay", lambda s: s.on("ipd")),
    )),
    Section(_("Records"), (
        Item("K", _("Stock in hand"), "/stock", lambda s: s.on("stock")),
        Item("L", _("Bills"), "/billing/bills",
             lambda s: s.on("opd", "ipdbill") and s.may("billing.view")),
        Item("J", _("Close the day"), "/billing/closing",
             lambda s: s.on("opd", "ipd", "ipdbill") and s.may("billing.close")),
        Item("V", _("Reports"), "/reports",
             lambda s: s.may("reports.view")
             or (s.may("pharmacy.dispense_scheduled") and s.on("pharmacy"))),
        Item("G", _("Opening stock"), "/stock/opening/enter",
             lambda s: s.on("stock") and s.may("stock.masters", "stock.adjust")),
        Item("M", _("Medicine list"), "/stock/masters",
             lambda s: s.on("stock") and s.may("stock.masters")),
    )),
    Section(_("Settings"), (
        Item("F", _("Staff"), "/settings/staff", lambda s: s.may("admin.masters")),
        Item("C", _("Computers"), "/settings/computers",
             lambda s: s.online and s.may("admin.masters")),
        Item("T", _("Doctors"), "/settings/doctors",
             lambda s: s.on("opd", "ipd", "ipdbill") and s.may("admin.masters")),
        Item("W", _("Wards and beds"), "/settings/wards",  # also the IPD day-count rule
             lambda s: s.on("opd", "ipd", "ipdbill") and s.may("admin.masters")),
        Item("U", _("Nursing"), "/settings/nursing",
             lambda s: s.on("ipd") and s.may("admin.masters")),
        Item("X", _("Tariff card"), "/settings/tariff",
             lambda s: s.on("ipdbill") and s.may("admin.masters")),
        Item("S", _("Modules"), "/settings/modules", lambda s: s.may("settings.modules")),
        Item("Y", _("My account"), "/account", lambda s: True),
    )),
)  # fmt: skip


def visible(seen: Seen) -> list[tuple[Section, list[Item]]]:
    """The sections with the items this person can open; empty sections are left out."""
    shown = [(section, [i for i in section.items if i.shown(seen)]) for section in SECTIONS]
    return [(section, items) for section, items in shown if items]


router = APIRouter()
Signed = Annotated[Principal, Depends(current_user)]


@router.get("/menu", response_class=HTMLResponse)
def main_menu(request: Request, user: Signed) -> Response:
    from vshms.ui.routes import render

    settings = request.app.state.settings
    seen = Seen(
        modules=frozenset(enabled_for(request)),
        permissions=frozenset(user.permissions),
        online=bool(settings.online and getattr(request.app.state, "enrolled", False)),
    )
    return render(request, "menu.html", {"sections": visible(seen), "nav": "menu"})
