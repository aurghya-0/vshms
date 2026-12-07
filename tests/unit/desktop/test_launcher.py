import multiprocessing
import os
import socket
from pathlib import Path
from urllib.request import urlopen

import pytest

from desktop import launcher
from vshms.config import Settings


def test_a_free_port_can_be_bound_straight_away() -> None:
    port = launcher.free_port()

    with socket.socket() as s:
        s.bind((launcher.HOST, port))


def test_the_wait_stops_as_soon_as_the_server_answers() -> None:
    answers = iter([False, False, True])
    waits: list[float] = []

    ok = launcher.wait_until_healthy("http://x", probe=lambda _u: next(answers), wait=waits.append)

    assert ok and len(waits) == 2


def test_the_wait_gives_up_after_the_timeout() -> None:
    assert not launcher.wait_until_healthy(
        "http://x", timeout=0.05, probe=lambda _u: False, wait=lambda _s: None
    )


def test_a_second_start_finds_the_running_instance(tmp_path: Path) -> None:
    launcher.record_instance(tmp_path, "http://127.0.0.1:1234")

    assert launcher.running_instance(tmp_path, probe=lambda _u: True) == "http://127.0.0.1:1234"


def test_a_stale_record_from_a_crashed_run_is_ignored(tmp_path: Path) -> None:
    launcher.record_instance(tmp_path, "http://127.0.0.1:1234")

    assert launcher.running_instance(tmp_path, probe=lambda _u: False) is None
    assert launcher.running_instance(tmp_path / "none", probe=lambda _u: True) is None
    (tmp_path / launcher.STATE_FILE).write_text("not json")
    assert launcher.running_instance(tmp_path, probe=lambda _u: True) is None


def test_the_record_is_removed_on_exit(tmp_path: Path) -> None:
    launcher.record_instance(tmp_path, "http://127.0.0.1:1")

    launcher.forget_instance(tmp_path)
    launcher.forget_instance(tmp_path)  # idempotent

    assert not (tmp_path / launcher.STATE_FILE).exists()


def test_the_server_runs_in_its_own_process_answers_and_stops_cleanly(tmp_path: Path) -> None:
    """In its own process the server never waits for the window (they used to share one
    process, and Python's single lock, and screen changes were slow)."""
    settings = Settings(data_dir=tmp_path, hospital_name="Test Nursing Home")
    assert launcher.prepare_database(settings, tell=print)  # as the window does first
    port = launcher.free_port()
    server = launcher.Server(settings, port)

    server.start()
    try:
        assert launcher.wait_until_healthy(f"http://{launcher.HOST}:{port}", timeout=30)
        page = urlopen(f"http://{launcher.HOST}:{port}/login", timeout=10).read().decode()
        assert server.process.pid != os.getpid()
    finally:
        server.stop()

    assert "Test Nursing Home" in page  # the window's settings, handed over as they are
    assert not server.process.is_alive() and server.process.exitcode == 0  # stopped, not killed
    assert not launcher.healthy(f"http://{launcher.HOST}:{port}", timeout=0.3)


def _exit_at_once() -> None:
    return None


def test_the_server_can_tell_when_the_windows_process_is_gone() -> None:
    """A crashed window must not leave a server behind holding the port."""
    gone = multiprocessing.get_context("spawn").Process(target=_exit_at_once)
    gone.start()
    gone.join(30)

    assert launcher.window_alive(os.getpid())
    assert gone.pid is not None and not launcher.window_alive(gone.pid)


def test_check_mode_starts_the_server_and_records_the_result(tmp_path: Path) -> None:
    result = tmp_path / "result.txt"

    code = launcher.check(result, Settings(data_dir=tmp_path / "data"))

    assert code == 0
    assert result.read_text().startswith("ok start_seconds=")


def test_the_same_port_is_used_each_start_when_it_is_free() -> None:
    preferred = launcher.free_port()

    assert launcher.free_port(preferred) == preferred


def test_another_port_is_used_when_the_usual_one_is_taken() -> None:
    with socket.socket() as busy:
        busy.bind((launcher.HOST, 0))
        busy.listen()
        taken = busy.getsockname()[1]

        port = launcher.free_port(taken)

    assert port != taken


def test_the_window_is_named_after_the_hospital() -> None:
    assert launcher.window_title("Sunrise Nursing Home") == "Sunrise Nursing Home - VSHMS"
    assert launcher.window_title("  ") == "VSHMS"


def test_the_page_sees_only_the_windows_two_actions_never_the_window_itself() -> None:
    """pywebview hands every public attribute of the js_api object to the page, walking into
    it from a background thread. A public ``window`` attribute made it walk the whole native
    window (WebView2 refuses that off its own thread), which froze and crashed the app on
    every screen change."""
    api = launcher.WindowApi()

    launcher.attach(api, object())

    public = {name for name in dir(api) if not name.startswith("_")}
    assert public == {"quit", "toggle_full_screen"}
    assert not [name for name in vars(api) if not name.startswith("_")]


def test_exit_closes_the_window_and_does_nothing_before_it_exists() -> None:
    closed: list[bool] = []

    class Window:
        def destroy(self) -> None:
            closed.append(True)

    api = launcher.WindowApi()
    api.quit()
    launcher.attach(api, Window())
    api.quit()

    assert closed == [True]


def test_the_window_opens_at_sign_in_and_then_resumes_the_last_screen() -> None:
    assert launcher.start_url("http://127.0.0.1:8710") == "http://127.0.0.1:8710/login?resume=1"


def test_f11_switches_full_screen_and_does_nothing_before_the_window_exists() -> None:
    switched: list[bool] = []

    class Window:
        def toggle_fullscreen(self) -> None:
            switched.append(True)

    api = launcher.WindowApi()
    api.toggle_full_screen()
    launcher.attach(api, Window())
    api.toggle_full_screen()

    assert switched == [True]


def test_the_catalogue_is_loaded_in_advance_so_the_first_search_does_not_wait(
    tmp_path: Path,
) -> None:
    from sqlalchemy import func, select

    from tests.conftest import SAMPLE_BRANDS
    from vshms.db import Base
    from vshms.main import create_app
    from vshms.masters.models import GenericDrug

    app = create_app(Settings(data_dir=tmp_path))
    Base.metadata.create_all(app.state.engine)

    launcher.load_catalogue(app, SAMPLE_BRANDS)

    with app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(GenericDrug)) == 5
    app.state.engine.dispose()


def test_a_catalogue_that_cannot_load_in_advance_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from vshms.main import create_app

    app = create_app(Settings(data_dir=tmp_path))  # no tables: the load fails

    launcher.load_catalogue(app, tmp_path / "missing.csv.gz")
    launcher.load_catalogue(app)

    assert "not loaded in advance" in caplog.text
    app.state.engine.dispose()
