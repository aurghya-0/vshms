"""The desktop frame every signed-in page shares: menu bar, toolbar, navigation pane and status
bar (synthetic data only)."""

from datetime import UTC, date, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import seed_opd, signed_in_client
from vshms import __version__


def test_a_page_has_the_menu_bar_toolbar_and_status_bar(app: FastAPI) -> None:
    seed_opd(app)
    client = signed_in_client(app)

    html = client.get("/").text

    assert 'role="menubar"' in html and 'data-menu="file"' in html and 'data-menu="help"' in html
    assert 'class="toolbar"' in html and 'id="global-search"' in html
    assert 'class="statusbar"' in html
    assert f"VSHMS {__version__}" in html and "Computer 1" in html


def test_the_view_menu_offers_every_language_with_the_current_one_ticked(app: FastAPI) -> None:
    client = signed_in_client(app)

    html = client.get("/stock").text

    assert html.count('role="menuitemradio"') == 4
    assert 'aria-checked="true" lang="en"' in html


def test_the_window_title_names_the_page_then_the_hospital(app: FastAPI) -> None:
    app.state.settings.hospital_name = "Sunrise Nursing Home"
    client = signed_in_client(app)

    html = client.get("/stock").text

    assert " - Sunrise Nursing Home - VSHMS</title>" in html


def keybar(page: str) -> str:
    return page.split('class="keybar"')[1].split("</aside>")[0]


def test_each_screen_shows_its_own_keys_in_the_key_bar(app: FastAPI) -> None:
    seed_opd(app)
    client = signed_in_client(app)

    counter = keybar(client.get("/pharmacy").text)
    billing = keybar(client.get("/billing/new?uhid=KM1-002871").text)

    assert 'data-key="F5"' in counter and "Dispense" in counter and 'form="bill-form"' in counter
    assert 'data-key="F4"' in billing and "Save bill" in billing


def test_the_go_to_keys_follow_the_modules_that_are_on(app: FastAPI) -> None:
    seed_opd(app)
    client = signed_in_client(app)
    client.post("/settings/modules/preset", data={"preset": "pharmacy"})

    keys = keybar(client.get("/stock").text)

    assert 'data-key="F7"' in keys and 'data-key="F6"' in keys and 'data-key="F8"' in keys
    assert 'data-key="F2"' not in keys  # no registration without OPD


def test_a_saved_message_is_marked_for_the_status_bar(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/settings/modules?done=Saved.").text

    assert "data-statusbar" in page and 'class="statusbar__message"' in page


def test_the_page_knows_who_is_signed_in_for_remembering_their_last_screen(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/stock").text

    assert 'data-user="' in page and "data-leave=" in page


def test_the_main_menu_lists_the_jobs_with_their_letters(app: FastAPI) -> None:
    seed_opd(app)
    client = signed_in_client(app)

    page = client.get("/menu").text

    assert 'data-key="P"' in page and "Pharmacy counter" in page
    assert 'data-key="N"' in page and "Register patient" in page
    assert "data-list-nav" in page and 'data-back=""' in page  # Esc here offers to close


def test_the_main_menu_needs_someone_signed_in(app: FastAPI) -> None:
    seed_opd(app)
    response = TestClient(app, follow_redirects=False).get("/menu")

    assert response.status_code in (303, 307, 401)


def test_every_screen_offers_the_main_menu_key(app: FastAPI) -> None:
    client = signed_in_client(app)

    assert 'data-key="Alt+G"' in keybar(client.get("/stock").text)


def test_one_way_steps_ask_yes_or_no_first(app: FastAPI) -> None:
    from vshms.db import Base
    from vshms.stock import demo_seed

    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        demo_seed.seed(session, date(2026, 12, 3), datetime(2026, 12, 3, 9, tzinfo=UTC), "1")
    client = signed_in_client(app)
    stock = client.get("/stock").text
    batch_id = stock.split('href="/stock/batches/')[1].split('"')[0]
    card = client.get(f"/stock/batches/{batch_id}").text

    assert 'data-ask="Write off this stock?"' in card


def test_screens_change_without_a_white_flash(app: FastAPI) -> None:
    css = TestClient(app).get("/static/css/app.css").text

    assert "@view-transition" in css and "navigation: auto" in css


def test_lists_get_their_translated_open_and_sort_words(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/stock").text

    assert 'data-open-word="Open"' in page and 'data-sort-hint="Click to sort"' in page


def test_master_lists_create_and_change_through_keys_that_open_boxes(app: FastAPI) -> None:
    seed_opd(app)
    client = signed_in_client(app)

    staff = client.get("/settings/staff").text
    doctors = client.get("/settings/doctors").text

    assert 'data-key="Alt+C"' in staff and "dialog === 'person'" in staff
    assert 'action="/settings/staff"' in staff  # the box posts where the old form did
    assert 'data-key="Alt+C"' in doctors and "dialog === 'doctor'" in doctors


def test_a_refused_new_staff_member_reopens_the_box(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/settings/staff?problem=Type+a+name").text

    assert "openDialog('person')" in page
