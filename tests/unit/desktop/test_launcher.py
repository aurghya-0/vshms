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
