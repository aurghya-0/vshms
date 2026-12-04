"""IPD pages. For now only the printed bill; the bed board and admission pages come in part 6,
which also puts every IPD page behind the IPD module switch."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from vshms.api.deps import DbSession
from vshms.ipd import bills
from vshms.ui.access import require_ui
from vshms.ui.printing import SEX_WORDS, context
from vshms.ui.routes import Desk, render
from vshms.ui.stockfmt import paise_to_rupees
from vshms.ui.words import rupees_in_words

router = APIRouter()


@router.get(
    "/ipd/bills/{bill_id}/print",
    response_class=HTMLResponse,
    dependencies=[Depends(require_ui("ipd.view"))],
)
def print_ipd_bill(request: Request, db: DbSession, store: Desk, bill_id: str) -> Response:
    found = bills.sheet(db, bill_id)
    patient = store.get(found.patient_uhid) if found else None
    if found is None or patient is None:
        return Response("Bill not found.", status_code=404)
    ctx = context(
        request, "/", sheet=found, patient=patient,
        sex_word=SEX_WORDS.get(patient.sex, patient.sex),
        total_words=rupees_in_words(paise_to_rupees(found.bill.total_paise)),
    )  # fmt: skip
    return render(request, "print/ipd_bill_a4.html", ctx)
