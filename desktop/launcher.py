"""Desktop launcher (task C1): starts the local server and opens it in a native window.

1. Allow one running instance: a second start finds the first one's address in
   ``<data_dir>/launcher.json`` and opens the existing server in a window instead.
2. Pick a free port on 127.0.0.1 and run Uvicorn (``vshms.main:create_app``) in a thread.
3. Wait until ``/health`` answers, then open a pywebview window on it. With no ``.env`` next to
   the program yet, the window opens on the first-start questions (``vshms.ui.first_start``).
4. When the window closes, stop the server and exit, leaving no process behind.

NOT yet verified on Windows 10/11 (this was written and tested on Linux without a display).
The pure parts (port, health wait, single-instance record) are unit-tested; the window itself
needs a manual check. ``pywebview`` (extra ``desktop``) is imported only when the window opens.
"""

import http.client
import json
import os
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from vshms.config import Settings
from vshms.main import create_app
from vshms.ui.first_start import env_for_this_start

HOST = "127.0.0.1"
STATE_FILE = "launcher.json"
START_TIMEOUT = 20.0
TITLE = "VSHMS"


def free_port() -> int:
    """A port the operating system has just confirmed is free."""
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def healthy(url: str, *, timeout: float = 1.0) -> bool:
    """True if ``url``'s /health answers 200. ``url`` is always ``http://127.0.0.1:<port>``."""
    parts = urlsplit(url)
    try:
        connection = http.client.HTTPConnection(
            parts.hostname or HOST, parts.port or 80, timeout=timeout
        )
        try:
            connection.request("GET", "/health")
            return connection.getresponse().status == 200
        finally:
            connection.close()
    except (OSError, http.client.HTTPException):
        return False


def wait_until_healthy(
    url: str,
    *,
    timeout: float = START_TIMEOUT,
    probe: Callable[[str], bool] = healthy,
    wait: Callable[[float], object] = time.sleep,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe(url):
            return True
        wait(0.1)
    return False


def running_instance(data_dir: Path, *, probe: Callable[[str], bool] = healthy) -> str | None:
    """The address of a server a previous launch left running, or ``None`` (also when the
    record is stale because that process is gone)."""
    path = data_dir / STATE_FILE
    try:
        url = json.loads(path.read_text(encoding="utf-8"))["url"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return url if isinstance(url, str) and probe(url) else None


def record_instance(data_dir: Path, url: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / STATE_FILE).write_text(json.dumps({"url": url, "pid": os.getpid()}), "utf-8")


def forget_instance(data_dir: Path) -> None:
    (data_dir / STATE_FILE).unlink(missing_ok=True)


class Server:
    """Uvicorn in a background thread that can be stopped from outside."""

    def __init__(self, settings: Settings, port: int, first_start_env: Path | None = None) -> None:
        app = create_app(settings, first_start_env=first_start_env)
        config = uvicorn.Config(app, host=HOST, port=port, log_level="warning", lifespan="on")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, name="vshms-server", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self, *, timeout: float = 10.0) -> None:
        self.server.should_exit = True
        self.thread.join(timeout)


def open_window(url: str) -> None:  # pragma: no cover - needs a display
    import webview  # type: ignore[import-not-found,unused-ignore]

    webview.create_window(TITLE, url, width=1366, height=768, min_size=(1024, 640))
    webview.start()  # returns when the last window closes


def check(result_file: Path, settings: Settings) -> int:
    """Start the server, wait for /health, record how long that took, stop. No window: used by
    the installer build to prove the packaged program starts, and to time a cold start."""
    started = time.monotonic()
    server = Server(settings, port := free_port())
    server.start()
    try:
        ok = wait_until_healthy(f"http://{HOST}:{port}")
    finally:
        server.stop()
    result_file.write_text(
        f"{'ok' if ok else 'FAILED'} start_seconds={time.monotonic() - started:.2f}\n", "utf-8"
    )
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - needs a display
    args = sys.argv[1:] if argv is None else argv
    if getattr(sys, "frozen", False):
        # The installed program keeps its .env next to VSHMS.exe, whatever folder the shortcut
        # starts in, so the settings are found every time.
        os.chdir(Path(sys.executable).parent)
    settings = Settings()
    if args[:1] == ["--check"] and len(args) == 2:
        return check(Path(args[1]), settings)
    existing = running_instance(settings.data_dir)
    if existing is not None:
        open_window(existing)  # a second start shows the same hospital data, not a second server
        return 0
    port = free_port()
    url = f"http://{HOST}:{port}"
    server = Server(settings, port, first_start_env=env_for_this_start())
    server.start()
    try:
        if not wait_until_healthy(url):
            print("VSHMS could not start its local server.")
            return 1
        record_instance(settings.data_dir, url)
        open_window(url)
    finally:
        forget_instance(settings.data_dir)
        server.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
