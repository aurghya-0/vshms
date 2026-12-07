"""Close the day: this computer's money for one hospital day, its closing, and the slip.
Synthetic data only."""

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import ALL_PERMISSIONS, make_user, restrict, sign_in, signed_in_client
from tests.unit.billing.test_closing import bill, services_rate
from tests.unit.ipd.conftest import make_patient
from vshms.billing import closing
from vshms.billing.models import DayClosing
from vshms.core.clock import INDIA
from vshms.db import Base

DAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 18, 0, tzinfo=INDIA)  # 6 pm: the day is still running


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 10, hour, minute, tzinfo=INDIA)


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: NOW.astimezone(UTC)
    with app.state.session_factory() as session:
        services_rate(session)
        patient = make_patient(session, 1)
        bill(session, patient, at(9), "Cash")
        bill(session, patient, at(11), "UPI")
        session.commit()
    with signed_in_client(app) as client:
        yield client


def signed_in_later(app: FastAPI) -> TestClient:
    """A fresh sign-in, for after the clock has moved past the first one's time limit."""
    client = TestClient(app, follow_redirects=False)
    sign_in(client, make_user(app, *ALL_PERMISSIONS, username="late"))
    return client


def manual(app: FastAPI) -> None:
    with app.state.session_factory() as session:
        closing.set_policy(session, day_ends_min=22 * 60, manual=True, actor_id="admin",
                           now=NOW.astimezone(UTC))  # fmt: skip
        session.commit()


def closings(app: FastAPI) -> list[DayClosing]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(DayClosing)))


def test_the_screen_shows_todays_entries_and_totals_by_mode(ui: TestClient) -> None:
    page = ui.get("/billing/closing").text

    assert "Close the day" in page and "10-12-2026" in page
    assert "500.00" in page and "1,000.00" in page  # cash, and the total of cash and UPI
    assert "OPD bill" in page and "still running" in page
    assert "closes the day by itself when it ends" in page
    assert 'name="counted"' not in page  # no cash count unless closing is manual


def test_with_manual_closing_the_day_is_closed_with_the_cash_counted(
    app: FastAPI, ui: TestClient
) -> None:
    manual(app)

    response = ui.post("/billing/closing", data={"day": DAY.isoformat(), "counted": "500"})

    assert response.status_code == 303 and "closed" in response.headers["location"]
    [made] = closings(app)
    assert (made.cash_paise, made.cash_counted_paise, made.automatic) == (50_000, 50_000, False)
    page = ui.get("/billing/closing").text
    assert "Closed by" in page and "Cash counted" in page


def test_a_short_count_without_a_reason_is_refused(app: FastAPI, ui: TestClient) -> None:
    manual(app)

    response = ui.post("/billing/closing", data={"day": DAY.isoformat(), "counted": "450"})

    assert "say%20why" in response.headers["location"] and closings(app) == []


def test_without_manual_closing_a_count_is_refused(app: FastAPI, ui: TestClient) -> None:
    response = ui.post("/billing/closing", data={"day": DAY.isoformat(), "counted": "500"})

    assert "closes%20the%20day%20by%20itself" in response.headers["location"]
    assert closings(app) == []


def test_an_automatic_closing_is_shown_as_not_counted(app: FastAPI, ui: TestClient) -> None:
    with app.state.session_factory() as session:
        closing.close_automatically(session, now=at(22, 1).astimezone(UTC))
        session.commit()
    app.state.clock = lambda: at(22, 30).astimezone(UTC)  # the next day has begun

    with signed_in_later(app) as late:  # hours later: sign in again
        page = late.get("/billing/closing", params={"day": DAY.isoformat()}).text

    assert "Closed by this computer when the day ended" in page and "No cash was counted" in page


def test_manual_closing_lists_the_ended_days_not_closed_yet(app: FastAPI, ui: TestClient) -> None:
    manual(app)
    app.state.clock = lambda: at(22, 30).astimezone(UTC)

    with signed_in_later(app) as late:  # hours later: sign in again
        page = late.get("/billing/closing").text

    assert "Not closed yet on this computer" in page and "?day=2026-12-10" in page


@pytest.mark.parametrize(("paper", "size"), [("80", "80mm"), ("a4", "210mm 297mm")])
def test_the_closing_slip_prints_on_80_mm_and_a4(ui: TestClient, paper: str, size: str) -> None:
    page = ui.get("/billing/closing/print", params={"day": DAY.isoformat(), "paper": paper}).text

    assert "DAY CLOSING" in page and size in page and "1,000.00" in page


def test_closing_needs_the_close_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "billing.view")

    assert ui.get("/billing/closing").status_code == 403
    assert ui.post("/billing/closing", data={"counted": "500"}).status_code == 403
    assert ui.get("/billing/closing/print").status_code == 403


def test_with_manual_closing_the_home_screen_reminds_of_days_left_open(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        services_rate(session)
        bill(session, make_patient(session, 1), at(9))
        session.commit()
    manual(app)
    app.state.clock = lambda: at(22, 30).astimezone(UTC)

    with signed_in_later(app) as client:
        home = client.get("/").text

    assert "Not closed yet on this computer" in home and "10-12-2026" in home


def test_closing_by_itself_needs_no_reminder_on_the_home_screen(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        services_rate(session)
        bill(session, make_patient(session, 1), at(9))
        session.commit()
    app.state.clock = lambda: at(22, 30).astimezone(UTC)

    with signed_in_later(app) as client:
        home = client.get("/").text

    assert "Not closed yet on this computer" not in home


def slip_length(ui: TestClient) -> int:
    page = ui.get("/billing/closing/print", params={"day": DAY.isoformat(), "paper": "80"}).text
    found = re.search(r"size: 80mm (\d+)mm", page)
    assert found
    return int(found.group(1))


def test_the_slip_is_long_enough_for_its_rows_and_a_long_reason(
    app: FastAPI, ui: TestClient
) -> None:
    """Measured in Edge: the slip with two entries and the closing-by-itself note needs 132 mm
    of paper; each entry adds 6.5 mm and each wrapped line of text 4.5 mm. The page must not be
    shorter, or the last lines print on a second slip."""
    app.state.clock = lambda: at(23).astimezone(UTC)
    late = signed_in_later(app)
    with app.state.session_factory() as session:
        closing.close_automatically(session, now=at(22, 1).astimezone(UTC))
        session.commit()
    automatic = slip_length(late)
    manual(app)
    late.post("/billing/closing", data={"day": DAY.isoformat(), "counted": "450",
                                        "reason": "Short by fifty rupees " * 12})  # fmt: skip

    with_reason = slip_length(late)

    assert automatic >= 132
    assert with_reason >= automatic + 6 * 4.5  # the long reason wraps onto at least six lines
