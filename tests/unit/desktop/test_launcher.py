import socket
from pathlib import Path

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


def test_the_server_starts_answers_health_and_stops_cleanly(tmp_path: Path) -> None:
    port = launcher.free_port()
    server = launcher.Server(Settings(data_dir=tmp_path), port)

    server.start()
    try:
        assert launcher.wait_until_healthy(f"http://{launcher.HOST}:{port}", timeout=15)
    finally:
        server.stop()

    assert not server.thread.is_alive()
    assert not launcher.healthy(f"http://{launcher.HOST}:{port}", timeout=0.3)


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
