"""Finding a medicine for a delivery or an order to a supplier.

Under the search box, in this order: the hospital's own medicines; then, for a pharmacy store,
the medicine catalogue (vshms.masters.catalogue), where a pick adds the medicine to the Medicine
list and to the lines in one step; last, a short form to add a medicine that is not listed. The
catalogue and the form need ``stock.masters`` as well, since they add a medicine; without it,
only the hospital's own medicines are listed.

The routes using this stay thin: they pass the request's values in and render the result.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vshms.core.permissions import Principal
from vshms.masters import catalogue
from vshms.stock import services
from vshms.stock.errors import StockError
from vshms.stock.models import Item, Store, StoreKind
from vshms.ui.masters_routes import next_item_code
from vshms.ui.routes import render

ADD = "stock.masters"  # adding a medicine to the Medicine list
SHOWN = 8
NEW_FIELDS = ("new_name", "new_composition", "new_unit", "new_pack")


def can_add(user: Principal, store: Store | None) -> bool:
    return store is not None and store.kind == StoreKind.PHARMACY and ADD in user.permissions


def suggestions(
    db: Session, now: datetime, user: Principal, store: Store | None, q: str
) -> dict[str, Any]:
    """What the shared list under the search box (stock/_suggest.html) shows."""
    typed = q.strip()
    items: list[Item] = []
    entries: list[catalogue.Entry] = []
    adding = bool(typed) and can_add(user, store)
    if typed and store is not None:
        items = services.items_like(db, typed, store_kind=store.kind, limit=SHOWN)
    if adding:
        catalogue.ensure_loaded(db, now)
        entries = catalogue.search(
            db, typed, limit=SHOWN, leave_out=services.catalogue_codes_in_use(db)
        )
    return {"items": items, "entries": entries, "query": q, "can_add": adding,
            "loading": adding and catalogue.loading()}  # fmt: skip


@dataclass
class Added:
    item: Item | None = None
    problem: str = ""
    values: dict[str, str] = field(default_factory=dict)


def add_medicine(
    db: Session, user: Principal, store: Store | None, *, pick: str, values: dict[str, str]
) -> Added:
    """Add the medicine a line asks for to the Medicine list: catalogue entry ``pick`` (its row
    number), or, with ``pick == "new"``, the one typed in ``values`` (``NEW_FIELDS``).
    Commits, so the medicine stays even if the delivery or order is never saved."""
    if store is None or not can_add(user, store):
        return Added(problem="You may not add medicines to the Medicine list")
    if pick == "new":
        fields = dict(
            name=values.get("new_name", ""), generic_name=values.get("new_composition", ""),
            catalogue_code="", unit=values.get("new_unit", "") or "tablet",
            pack=values.get("new_pack", "") or "1",
        )  # fmt: skip
    else:
        entry = catalogue.get(db, int(pick)) if pick.isdigit() else None
        if entry is None:
            return Added(problem="That catalogue entry is no longer there; search again")
        existing = db.scalars(select(Item).where(Item.catalogue_code == entry.key)).first()
        if existing is not None:  # added since the list was shown
            return Added(item=existing)
        fields = dict(
            name=entry.brand or entry.composition, generic_name=entry.composition,
            catalogue_code=entry.key, unit=entry.unit or "piece", pack=str(entry.pack_size),
        )  # fmt: skip
    try:
        if not fields["pack"].isdigit():
            raise StockError("Pack size must be a whole number")
        item = services.create_item(
            db, code=next_item_code(db), name=fields["name"], generic_name=fields["generic_name"],
            catalogue_code=fields["catalogue_code"], store_kind=store.kind,
            unit=fields["unit"].lower()[:16], pack_size=int(fields["pack"]),
        )  # fmt: skip
        db.commit()
    except (StockError, ValueError) as error:
        db.rollback()
        return Added(problem=str(error), values=values)
    except IntegrityError:
        db.rollback()
        return Added(problem="That medicine could not be added; try again", values=values)
    return Added(item=item)


def from_form(db: Session, user: Principal, store: Store | None, form: Any, pick: str) -> Added:
    """``add_medicine`` with the hand-typed values read from the posted form."""
    values = {name: " ".join(str(form.get(name) or "").split()) for name in NEW_FIELDS}
    return add_medicine(db, user, store, pick=pick, values=values)


def refused(
    request: Request, db: Session, now: datetime, user: Principal, store: Store | None,
    *, target: str, q: str, added: Added,
) -> Response:  # fmt: skip
    """The list under the search box again, saying why the medicine was not added; the lines
    are left as they were."""
    context = suggestions(db, now, user, store, q) | {
        "target": target, "problem": added.problem, "values": added.values,
    }  # fmt: skip
    response = render(request, "stock/_suggest.html", context)
    response.headers["HX-Retarget"] = "#suggest"
    response.headers["HX-Reswap"] = "innerHTML"
    return response
