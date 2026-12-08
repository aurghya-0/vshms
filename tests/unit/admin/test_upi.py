"""The hospital's UPI ID and the payment QR printed on bills (owner's decisions, 08-12-2026).
Synthetic data only: the UPI IDs here are made up."""

import json
import re
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
import segno
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin import upi
from vshms.core.audit import AuditEvent

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


def test_until_an_administrator_sets_it_there_is_no_upi_id(session: Session) -> None:
    assert upi.current(session) is None


def test_setting_the_upi_id_is_kept_and_audited(session: Session) -> None:
    upi.set_payee(session, vpa=" testhospital@okbank ", name=" Test  Hospital ", actor_id="admin",
                  now=NOW)  # fmt: skip

    payee = upi.current(session)
    event = session.scalars(select(AuditEvent)).one()

    assert payee == upi.Payee("testhospital@okbank", "Test Hospital")
    assert event.action == "admin.upi_changed"
    assert json.loads(event.detail) == {"vpa": "testhospital@okbank"}


def test_a_blank_upi_id_turns_the_qr_off(session: Session) -> None:
    upi.set_payee(session, vpa="testhospital@okbank", name="Test Hospital", actor_id="a", now=NOW)

    upi.set_payee(session, vpa="", name="", actor_id="a", now=NOW)

    assert upi.current(session) is None


@pytest.mark.parametrize(
    "vpa", ["testhospital", "test hospital@okbank", "@okbank", "a@b@c", "x" * 101]
)
def test_a_upi_id_that_cannot_be_right_is_refused(session: Session, vpa: str) -> None:
    with pytest.raises(upi.UpiError, match="UPI ID"):
        upi.set_payee(session, vpa=vpa, name="Test Hospital", actor_id="a", now=NOW)


def test_the_payee_name_is_needed_with_a_upi_id(session: Session) -> None:
    with pytest.raises(upi.UpiError, match="name"):
        upi.set_payee(session, vpa="testhospital@okbank", name=" ", actor_id="a", now=NOW)


def test_the_payment_link_carries_the_id_name_amount_and_bill_number() -> None:
    link = upi.payment_link(upi.Payee("testhospital@okbank", "Test Hospital & Clinic"), 35_050,
                            "Bill R1/26-27/00012")  # fmt: skip

    parts = urlsplit(link)
    query = parse_qs(parts.query)
    assert (parts.scheme, parts.netloc) == ("upi", "pay")
    assert "pa=testhospital@okbank&" in link  # the UPI ID as typed
    assert query == {"pa": ["testhospital@okbank"], "pn": ["Test Hospital & Clinic"],
                     "am": ["350.50"], "cu": ["INR"], "tn": ["Bill R1/26-27/00012"]}  # fmt: skip


def test_the_qr_is_drawn_offline_as_a_square_of_path_squares_only() -> None:
    shape = upi.qr_shape("upi://pay?pa=testhospital%40okbank&am=350.00&cu=INR")

    assert shape.size >= 21 + 2 * upi.QUIET  # version 1 is 21 modules wide
    assert re.fullmatch(r"(M\d+ \d+h1v1h-1z)+", shape.path)  # nothing a page could misread


def test_the_qr_reads_back_as_the_same_link() -> None:
    link = "upi://pay?pa=testhospital%40okbank&pn=Test%20Hospital&am=350.00&cu=INR"
    shape = upi.qr_shape(link)

    dark = {tuple(map(int, square.split()))
            for square in re.findall(r"M(\d+ \d+)h", shape.path)}  # fmt: skip
    code = segno.make_qr(link, error="m")
    assert dark == {(x + upi.QUIET, y + upi.QUIET) for y, row in enumerate(code.matrix)
                    for x, on in enumerate(row) if on}  # fmt: skip
