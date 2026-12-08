"""Printing an IPD bill on A4 (synthetic data only)."""

from datetime import datetime

from fastapi import FastAPI

from tests.helpers import signed_in_client
from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.admin import print_style
from vshms.core import modules
from vshms.core.clock import INDIA
from vshms.db import Base
from vshms.ipd import admissions as adm
from vshms.ipd import beds, bills, charges, deposits
from vshms.ipd.charges import RoomGst
from vshms.ipd.models import BillingMode, BillKind, ChargeKind, DischargeKind

NOW = datetime(2026, 12, 10, 11, 0, tzinfo=INDIA)


def make_bill(app: FastAPI, *, rate: int = 80_000, cancel: bool = False) -> str:
    """A two-day stay with a dressing, a deposit and a final bill. Returns the bill id."""
    Base.metadata.create_all(app.state.engine)
    entry = adm.Entry("a", NOW, may_enter_late=True, late_reason="Ward register")
    with app.state.session_factory() as session:
        modules.set_enabled(session, code="ipd", enabled=True, actor_id="a", now=NOW)
        category = beds.add_category(session, name="Deluxe", icu=False, rates=beds.Rates(rate),
                                     actor_id="a", now=NOW)  # fmt: skip
        ward = beds.add_ward(session, name="First floor", actor_id="a", now=NOW)
        (bed,) = beds.add_beds(session, ward_id=ward.id, first_label="D-01", count=1, room="",
                               category_id=category.id, actor_id="a", now=NOW)  # fmt: skip
        patient = make_patient(session, 7)
        admission = adm.admit(session, patient_id=patient.id, bed_id=bed.id,
                              admitted_at=datetime(2026, 12, 8, 10, 0, tzinfo=INDIA),
                              billing_mode=BillingMode.AT_DISCHARGE, entry=entry,
                              device_code="1", today=TODAY)  # fmt: skip
        charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                           description="Dressing set", qty=1, rate_paise=25_000,
                           charge_date=TODAY.replace(day=9), entry=entry)  # fmt: skip
        deposits.take_deposit(session, admission_id=admission.id, amount_paise=500_000,
                              mode="Cash", entry=entry, device_code="1", today=TODAY)  # fmt: skip
        adm.discharge(session, admission_id=admission.id,
                      discharged_at=datetime(2026, 12, 10, 9, 0, tzinfo=INDIA),
                      kind=DischargeKind.NORMAL, entry=entry)  # fmt: skip
        final = bills.make_bill(session, admission_id=admission.id, kind=BillKind.FINAL,
                                entry=entry, device_code="1", today=TODAY,
                                room_gst=RoomGst(500_000, 500))  # fmt: skip
        if cancel:
            bills.cancel_bill(session, bill_id=final.id, reason="Wrong", entry=entry)
        session.commit()
        return final.id


def test_the_final_bill_prints_the_stay_the_lines_and_the_refund(app: FastAPI) -> None:
    bill_id = make_bill(app)

    with signed_in_client(app, "ipd.view") as client:
        page = client.get(f"/ipd/bills/{bill_id}/print").text

    assert "IPD FINAL BILL" in page and "B1/26-27/00001" in page
    assert "A1/26-27/00001" in page and "D-01 (Deluxe)" in page
    assert "08-12-2026" in page and "Dressing set" in page
    assert "GST ₹" not in page  # a room below the limit carries no GST
    assert "To be refunded" in page and "3,150.00" in page  # 5,000 less 1,850
    assert "CANCELLED" not in page


def test_room_gst_shows_as_its_own_column_and_total(app: FastAPI) -> None:
    bill_id = make_bill(app, rate=600_000)

    with signed_in_client(app, "ipd.view") as client:
        page = client.get(f"/ipd/bills/{bill_id}/print").text

    assert "GST ₹" in page and "(5%)" in page
    assert "600.00" in page  # 5% of 2 days at 6,000
    assert "Balance due" in page and "7,850.00" in page  # 12,250 + 600 - 5,000


def test_a_cancelled_bill_prints_marked_cancelled(app: FastAPI) -> None:
    bill_id = make_bill(app, cancel=True)

    with signed_in_client(app, "ipd.view") as client:
        page = client.get(f"/ipd/bills/{bill_id}/print").text

    assert "CANCELLED" in page


def test_printing_an_ipd_bill_needs_ipd_view(app: FastAPI) -> None:
    bill_id = make_bill(app)

    with signed_in_client(app, "billing.view") as client:
        response = client.get(f"/ipd/bills/{bill_id}/print")

    assert response.status_code == 403


def test_an_unknown_bill_is_not_found(app: FastAPI) -> None:
    make_bill(app)

    with signed_in_client(app, "ipd.view") as client:
        response = client.get("/ipd/bills/missing/print")

    assert response.status_code == 404


def test_the_same_charge_on_several_days_prints_as_one_line(app: FastAPI) -> None:
    bill_id = make_bill(app)

    with signed_in_client(app, "ipd.view") as client:
        page = client.get(f"/ipd/bills/{bill_id}/print").text

    rows = page.split("<tbody>")[1].split("</tbody>")[0].split("<tr>")[1:]
    bed = [r for r in rows if "Bed charges" in r]
    assert len(bed) == 1
    assert "08-12-2026" in bed[0] and "09-12-2026" in bed[0] and ">2<" in bed[0]
    assert "1,600.00" in bed[0]  # two days at 800
    assert rows[0] == bed[0]  # daily charges print first, bed before the rest


def test_the_ipd_bill_takes_the_hospitals_print_style(app: FastAPI) -> None:
    bill_id = make_bill(app)
    with app.state.session_factory() as session:
        print_style.choose(session, header_colour="blue", report_theme="plain", actor_id="a",
                           now=NOW)  # fmt: skip
        session.commit()

    with signed_in_client(app, "ipd.view") as client:
        page = client.get(f"/ipd/bills/{bill_id}/print").text

    assert "sheet--a4 theme--plain" in page
