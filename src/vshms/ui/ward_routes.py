"""Wards and beds setup (permission ``admin.masters``): bed categories with their daily rates,
wards, and beds. Routes stay thin: the rules live in ``vshms.ipd.beds``."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vshms.api.deps import DbSession, Now
from vshms.core.permissions import Principal
from vshms.ipd import beds, charges
from vshms.ipd.beddays import CountRule, Policy
from vshms.ipd.models import BillingMode
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter()
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]
PAGE = "/settings/wards"


def _back(done: str = "", problem: str = "") -> RedirectResponse:
    if problem:
        return RedirectResponse(f"{PAGE}?problem={quote(problem)}", status_code=303)
    return RedirectResponse(f"{PAGE}?done={quote(done)}" if done else PAGE, status_code=303)


def _rates(form: FormData) -> beds.Rates:
    return beds.Rates(
        bed_paise=beds.parse_rupees(formparse.text(form, "bed_rate"), what="bed charge per day",
                                    required=True),
        nursing_paise=beds.parse_rupees(formparse.text(form, "nursing_rate"),
                                        what="nursing charge per day"),
        visit_paise=beds.parse_rupees(formparse.text(form, "visit_rate"),
                                      what="doctor's visit charge per day"),
    )  # fmt: skip


@router.get(PAGE, response_class=HTMLResponse)
def wards_page(
    request: Request, db: DbSession, _: Admin, done: str = "", problem: str = ""
) -> Response:
    context = {
        "categories": beds.categories(db), "wards": beds.wards(db),
        "in_service": beds.bed_count(db), "done": done, "problem": problem, "nav": "wards",
        "ipd": charges.settings(db), "rules": list(CountRule), "modes": list(BillingMode),
    }  # fmt: skip
    return render(request, "settings/wards.html", context)


@router.post(f"{PAGE}/categories")
async def add_category(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    try:
        category = beds.add_category(
            db, name=formparse.text(form, "name"), icu=formparse.text(form, "icu") == "1",
            rates=_rates(form), actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except beds.WardError as error:
        db.rollback()
        return _back(problem=str(error))
    return _back(done=f"Bed category {category.name} added.")


@router.post(f"{PAGE}/categories/{{category_id}}")
async def change_rates(
    request: Request, db: DbSession, admin: Admin, now: Now, category_id: str
) -> Response:
    form = await request.form()
    try:
        category = beds.change_rates(
            db, category_id=category_id, rates=_rates(form), actor_id=admin.user_id, now=now
        )
        db.commit()
    except beds.WardError as error:
        db.rollback()
        return _back(problem=str(error))
    return _back(done=f"Rates for {category.name} saved. Bills already made keep the old rates.")


@router.post(PAGE)
async def add_ward(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    try:
        ward = beds.add_ward(db, name=formparse.text(form, "name"), actor_id=admin.user_id, now=now)
        db.commit()
    except beds.WardError as error:
        db.rollback()
        return _back(problem=str(error))
    return _back(done=f"Ward {ward.name} added. Now add its beds.")


@router.post(f"{PAGE}/{{ward_id}}/beds")
async def add_beds(
    request: Request, db: DbSession, admin: Admin, now: Now, ward_id: str
) -> Response:
    form = await request.form()
    raw_count = formparse.text(form, "count") or "1"
    try:
        if not raw_count.isdigit():
            raise beds.WardError("Enter how many beds to add, like 4")
        added = beds.add_beds(
            db, ward_id=ward_id, first_label=formparse.text(form, "label"),
            count=int(raw_count), room=formparse.text(form, "room"),
            category_id=formparse.text(form, "category_id"), actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except beds.WardError as error:
        db.rollback()
        return _back(problem=str(error))
    names = added[0].label if len(added) == 1 else f"{added[0].label} to {added[-1].label}"
    return _back(done=f"Added {len(added)} bed(s): {names}.")


@router.post(f"{PAGE}/beds/{{bed_id}}/service")
async def bed_service(
    request: Request, db: DbSession, admin: Admin, now: Now, bed_id: str
) -> Response:
    form = await request.form()
    try:
        bed = beds.set_bed_in_service(
            db, bed_id=bed_id, in_service=formparse.text(form, "in_service") == "1",
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except beds.WardError as error:
        db.rollback()
        return _back(problem=str(error))
    state = "back in service" if bed.active else "out of service"
    return _back(done=f"Bed {bed.label} is {state}.")


@router.post(f"{PAGE}/policy")
async def change_policy(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    try:
        rule = CountRule(formparse.text(form, "rule"))
        mode = BillingMode(formparse.text(form, "billing_mode"))
        cutoff, grace = formparse.text(form, "cutoff_hour"), formparse.text(form, "grace_hours")
        if not (cutoff.isdigit() and grace.isdigit()):
            raise charges.ChargeError("Enter the hours as whole numbers, like 12")
        charges.change_settings(
            db, policy=Policy(rule, int(cutoff), int(grace)), billing_mode=mode,
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except ValueError:
        db.rollback()
        return _back(problem="Choose how bed days are counted and the usual billing")
    except charges.ChargeError as error:
        db.rollback()
        return _back(problem=str(error))
    return _back(done="IPD settings saved. Days already charged are not recounted.")
