"""A pharmacy-only install: the one-click choice on Settings > Modules, the start-up choice from
the first questions, and a frame that offers the pharmacy's jobs (synthetic data only)."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import restrict, signed_in_client
from vshms.core import modules
from vshms.db import Base


def enabled(app: FastAPI) -> frozenset[str]:
    with app.state.session_factory() as session:
        return modules.enabled_codes(session)


def rail(page: str) -> str:
    return page.split('class="rail"')[1].split("</aside>")[0]


def test_one_click_turns_the_hospital_into_a_pharmacy_and_back(app: FastAPI) -> None:
    client = signed_in_client(app)

    to_pharmacy = client.post("/settings/modules/preset", data={"preset": "pharmacy"})
    after_pharmacy = enabled(app)
    client.post("/settings/modules/preset", data={"preset": "hospital"})

    assert to_pharmacy.status_code == 303
    assert "Saved" in client.get(to_pharmacy.headers["location"]).text
    assert after_pharmacy == {"pharmacy", "stock"}
    assert enabled(app) == {"opd", "pharmacy", "stock"}


def test_the_modules_screen_offers_both_quick_choices(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/settings/modules").text

    assert "Whole hospital" in page and "Pharmacy and stock only" in page
    assert page.count('action="/settings/modules/preset"') == 2


def test_an_unknown_quick_choice_is_refused_with_a_reason(app: FastAPI) -> None:
    client = signed_in_client(app)

    response = client.post("/settings/modules/preset", data={"preset": "clinic"})

    assert "Unknown choice" in client.get(response.headers["location"]).text
    assert enabled(app) == {"opd", "pharmacy", "stock"}


def test_quick_choices_need_the_modules_permission(app: FastAPI) -> None:
    client = signed_in_client(app)
    restrict(app, "stock.view")

    response = client.post("/settings/modules/preset", data={"preset": "pharmacy"})

    assert response.status_code == 403 and "opd" in enabled(app)


def test_a_pharmacy_edition_install_starts_on_the_pharmacy_counter(app: FastAPI) -> None:
    app.state.settings.edition = "pharmacy"
    Base.metadata.create_all(app.state.engine)  # the database is set up before the app starts

    with TestClient(app):  # starting the app applies the first choice
        pass
    client = signed_in_client(app)

    assert enabled(app) == {"pharmacy", "stock"}
    assert client.get("/").headers["location"] == "/pharmacy"


def test_the_pharmacy_frame_offers_the_counter_receiving_and_stock(app: FastAPI) -> None:
    client = signed_in_client(app)
    client.post("/settings/modules/preset", data={"preset": "pharmacy"})

    page = client.get("/stock").text
    toolbar = page.split('class="toolbar"')[1].split("</div>")[0]

    assert 'href="/pharmacy"' in toolbar and 'href="/stock/receive"' in toolbar
    assert "global-search" not in page and "/patients/new" not in page
    assert "/settings/doctors" not in rail(page) and "/settings/wards" not in rail(page)
    assert "/settings/staff" in rail(page) and "/settings/modules" in rail(page)


def test_the_whole_hospital_keeps_doctors_and_wards_in_the_settings(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/stock").text

    assert "/settings/doctors" in rail(page) and "/settings/wards" in rail(page)
    assert "global-search" in page
