"""The desktop frame every signed-in page shares: menu bar, toolbar, navigation pane and status
bar (synthetic data only)."""

from fastapi import FastAPI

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
