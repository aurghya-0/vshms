"""JSON API for the pharmacy: dispense and return a sale.

The Schedule H1 / X / NDPS register is written by ``dispense`` itself. A route that *reads* the
register is deliberately not here: every read must be audited, and the audit log (task A2)
does not exist yet.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from vshms.api.deps import DbSession, Now, Today, require_module
from vshms.core.permissions import Principal, require
from vshms.pharmacy import schemas as s
from vshms.pharmacy import services
from vshms.stock import schemas as stock_schemas

router = APIRouter(
    prefix="/api/pharmacy", tags=["pharmacy"], dependencies=[Depends(require_module("pharmacy"))]
)

Dispenser = Annotated[Principal, Depends(require("pharmacy.dispense"))]
Returner = Annotated[Principal, Depends(require("pharmacy.return"))]


@router.post("/dispense", response_model=s.DispenseOut, status_code=status.HTTP_201_CREATED)
def dispense(
    body: s.DispenseIn, user: Dispenser, db: DbSession, today: Today, now: Now
) -> s.DispenseOut:
    result = services.dispense(
        db,
        store_id=body.store_id,
        requests=[services.DispenseRequest(x.item_id, x.quantity) for x in body.lines],
        pharmacist_id=user.user_id,
        may_dispense_scheduled="pharmacy.dispense_scheduled" in user.permissions,
        today=today,
        now=now,
        patient=(
            services.PatientRef(body.patient.patient_id, body.patient.name, body.patient.address)
            if body.patient
            else None
        ),
        prescriber=(
            services.Prescriber(body.prescriber.name, body.prescriber.registration_no)
            if body.prescriber
            else None
        ),
        prescription_ref=body.prescription_ref,
        second_signer_id=body.second_signer_id,
    )
    db.commit()
    return s.DispenseOut(
        dispense_id=result.dispense_id,
        total_paise=result.total_paise,
        lines=[s.DispensedLineOut.model_validate(x, from_attributes=True) for x in result.lines],
    )


@router.post(
    "/returns", response_model=stock_schemas.MovementOut, status_code=status.HTTP_201_CREATED
)
def return_sale(
    body: s.SaleReturnIn, user: Returner, db: DbSession, today: Today, now: Now
) -> stock_schemas.MovementOut:
    movement = services.return_sale(
        db,
        sale_movement_id=body.sale_movement_id,
        quantity=body.quantity,
        reason=body.reason,
        pharmacist_id=user.user_id,
        today=today,
        now=now,
    )
    db.commit()
    return stock_schemas.MovementOut.model_validate(movement)
