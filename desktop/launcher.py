"""Desktop launcher (task C1): starts the local server and opens it in a native window.

1. Allow one running instance: a second start finds the first one's address in
   ``<data_dir>/launcher.json`` and opens the existing server in a window instead.
2. Bring the database up to this version (``vshms.dbupgrade``), copying it first if it holds
   records. If that fails, say so in a message box and stop: never run on a half-updated file.
3. Pick a free port on 127.0.0.1 and run Uvicorn (``vshms.main:create_app``) in a process of
   its own (``serve``), so the window and the server never wait for each other.
4. Wait until ``/health`` answers, then open a pywebview window on it. With no ``.env`` next to
   the program yet, the window opens on the first-start questions (``vshms.ui.first_start``).
5. When the window closes, stop the server and exit, leaving no process behind.

NOT yet verified on Windows 10/11 (this was written and tested on Linux without a display).
The pure parts (port, health wait, single-instance record) are unit-tested; the window itself
needs a manual check. ``pywebview`` (extra ``desktop``) is imported only when the window opens.
"""

import http.client
import json
import logging
import multiprocessing
import os
import socket
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import uvicorn
from pydantic import ValidationError

from vshms import dbupgrade
from vshms.config import Settings
from vshms.i18n import load_translations, translate
from vshms.ui.first_start import env_for_this_start

HOST = "127.0.0.1"
STATE_FILE = "launcher.json"
START_TIMEOUT = 20.0
TITLE = "VSHMS"
LOG_FILE = "launcher.log"
# Before the settings are read there is no language to translate into, so this one is English.
SETTINGS_WRONG = "VSHMS could not read its settings file. Ask your VSHMS provider to check it."

log = logging.getLogger("vshms.launcher")


class EventLike(Protocol):
    """A multiprocessing Event, as the server process sees it."""

    def wait(self, timeout: float | None = None) -> bool: ...


def free_port(preferred: int = 0) -> int:
    """``preferred`` if it is free, else a port the operating system has just confirmed is free.
    The same port every start keeps the window's saved choices (text size), which belong to the
    page's address."""
    for port in ([preferred] if preferred else []) + [0]:
        with socket.socket() as probe:
            try:
                probe.bind((HOST, port))
            except OSError:
                continue
            return int(probe.getsockname()[1])
    raise OSError("no free port")  # pragma: no cover - port 0 always binds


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


STOP_WAIT = 10.0  # seconds a server is given to finish its requests before it is stopped


class Server:
    """Uvicorn in its own process, so the window and the server never wait for each other (in
    one process they share Python's single lock, and every screen change waited for the
    window). The window's settings are handed over as they are: both use the same ones."""

    def __init__(self, settings: Settings, port: int, first_start_env: Path | None = None) -> None:
        context = multiprocessing.get_context("spawn")
        self.stopping = context.Event()
        self.process = context.Process(
            target=serve, args=(settings, port, first_start_env, self.stopping, os.getpid()),
            name="vshms-server", daemon=True,
        )  # fmt: skip

    def start(self) -> None:
        self.process.start()

    def stop(self, *, timeout: float = STOP_WAIT) -> None:
        """Ask the server to finish its requests and wait; stop it if it does not."""
        self.stopping.set()
        self.process.join(timeout)
        if self.process.is_alive():
            log.warning("the server did not stop within %s s; stopping it", timeout)
            self.process.terminate()
            self.process.join(timeout)


def window_alive(pid: int) -> bool:
    """Whether the window's process is still running (a crashed window leaves no server)."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined,unused-ignore]
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return bool(kernel32.WaitForSingleObject(handle, 0) == 0x102)  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:  # pragma: no cover - Windows is where it runs
        os.kill(pid, 0)
    except OSError:  # pragma: no cover
        return False
    return True  # pragma: no cover


def load_catalogue(app: Any, paths: Any = None) -> None:
    """Load the medicine catalogue (about a quarter of a million brands, some seconds) so the
    first search on the Medicine list does not wait for it. Problems are logged, never shown:
    the first search then loads it instead."""
    from vshms.masters import catalogue

    try:
        with app.state.session_factory() as session:
            catalogue.ensure_loaded(session, datetime.now(UTC), paths)
    except Exception as error:  # the app works without it; the first search tries again
        log.warning("the medicine catalogue was not loaded in advance: %s", type(error).__name__)


def serve(
    settings: Settings, port: int, first_start_env: Path | None, stopping: EventLike,
    window_pid: int,
) -> None:  # fmt: skip
    """The server process. Stops when asked, or by itself when the window's process is gone."""
    from vshms.main import create_app

    if getattr(sys, "frozen", False):
        start_log(settings.data_dir)
    app = create_app(settings, first_start_env=first_start_env)
    # log_config=None: Uvicorn's own console logging needs a console, and the installed
    # program has none (its formatter calls sys.stdout.isatty(), and sys.stdout is None).
    # Its messages go to the root logger instead: the log file when installed.
    config = uvicorn.Config(
        app, host=HOST, port=port, log_level="warning", log_config=None, lifespan="on"
    )
    server = uvicorn.Server(config)
    threading.Thread(
        target=load_catalogue, args=(app,), name="vshms-catalogue", daemon=True
    ).start()

    def stop_with_the_window() -> None:
        while not stopping.wait(1.0) and window_alive(window_pid):
            pass
        server.should_exit = True

    threading.Thread(target=stop_with_the_window, name="vshms-watch", daemon=True).start()
    server.run()


def start_log(data_dir: Path) -> Path:
    """Write start-up problems to ``<data_dir>/logs/launcher.log``: the installed program has no
    console to print them on. Only versions, paths and error types go in, never patient data."""
    folder = data_dir / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        folder / LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    return folder / LOG_FILE


def prepare_database(
    settings: Settings,
    *,
    tell: Callable[[str], object],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """Bring the database up to date before the server opens it. On failure, ``tell`` the person
    why in the hospital's language, and return False."""
    try:
        result = dbupgrade.upgrade(settings, now=now())
    except dbupgrade.UpgradeError as error:
        log.exception("database update failed")
        tables = load_translations()
        tell(error.words(lambda text: translate(tables, settings.default_language, text)))
        return False
    if result.changed:
        log.info(
            "database updated from %s to %s; copy: %s", result.before, result.after, result.snapshot
        )
    return True


def tell_user(message: str) -> None:  # pragma: no cover - needs a display
    """A message box on Windows (the installed program has no console); printed elsewhere."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x10)  # 0x10: error icon
    else:
        print(message, file=sys.stderr)


# The window's own colour (the app's --bg), shown while a page loads instead of a white flash.
WINDOW_COLOUR = "#F2F3F5"


def window_title(hospital_name: str) -> str:
    """Hospital first, as Windows programs name the open document before the program."""
    return f"{hospital_name} - {TITLE}" if hospital_name.strip() else TITLE


class WindowApi:
    """What the page may ask of the window (``window.pywebview.api`` in app.js): to close, and
    to switch full screen on or off (F11).

    pywebview gives the page every public attribute of this object, walking into each one from
    a background thread. Keep the window private (``_window``, set by ``attach``): a public one
    made it walk the native window, which WebView2 refuses off its own thread, and the app froze
    and crashed on screen changes."""

    def __init__(self) -> None:
        self._window: object | None = None

    def quit(self) -> None:
        destroy = getattr(self._window, "destroy", None)
        if destroy is not None:
            destroy()

    def toggle_full_screen(self) -> None:
        toggle = getattr(self._window, "toggle_fullscreen", None)
        if toggle is not None:
            toggle()


def attach(api: WindowApi, window: object) -> None:
    """Give the page's helper its window, out of the page's sight."""
    api._window = window


def start_url(server_url: str) -> str:
    """Where the window opens: sign-in, then the screen this person last used (app.js)."""
    return f"{server_url}/login?resume=1"


def open_window(  # pragma: no cover - needs a display
    url: str, title: str = TITLE, data_dir: Path | None = None
) -> None:
    import webview  # type: ignore[import-not-found,unused-ignore]

    api = WindowApi()
    window = webview.create_window(
        title, url, js_api=api, width=1366, height=768, min_size=(1024, 640), maximized=True,
        fullscreen=True, background_color=WINDOW_COLOUR, zoomable=False,
    )  # fmt: skip  # full screen like a counter program; F11 or View > Full screen leaves it
    attach(api, window)
    # A kept profile (in the data folder) remembers the text size; sign-in still ends with the
    # window, because the session cookie has no expiry date.
    storage = str(data_dir / "window") if data_dir else None
    webview.start(private_mode=storage is None, storage_path=storage)  # returns when closed


def check(result_file: Path, settings: Settings) -> int:
    """Start the server, wait for /health, record how long that took, stop. No window: used by
    the installer build to prove the packaged program starts, and to time a cold start."""
    started = time.monotonic()
    told: list[str] = []  # the installed program has no console: problems go in the file
    if not prepare_database(settings, tell=told.append):
        result_file.write_text(f"FAILED database update: {' '.join(told)}\n", "utf-8")
        return 1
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
    try:
        settings = Settings()
    except ValidationError as error:
        start_log(Settings.model_fields["data_dir"].get_default(call_default_factory=True))
        log.error("the settings file has mistakes in: %s", [e["loc"] for e in error.errors()])
        tell_user(f"{SETTINGS_WRONG} ({Path('.env').resolve()})")
        return 1
    if getattr(sys, "frozen", False):
        start_log(settings.data_dir)
    if args[:1] == ["--check"] and len(args) == 2:
        return check(Path(args[1]), settings)
    existing = running_instance(settings.data_dir)
    if existing is not None:
        # A second start shows the same hospital data, not a second server.
        open_window(start_url(existing), window_title(settings.hospital_name), settings.data_dir)
        return 0
    if not prepare_database(settings, tell=tell_user):
        return 1
    port = free_port(settings.port)
    url = f"http://{HOST}:{port}"
    server = Server(settings, port, first_start_env=env_for_this_start())
    server.start()
    try:
        if not wait_until_healthy(url):
            log.error("the local server did not answer within %s s", START_TIMEOUT)
            tables = load_translations()
            tell_user(translate(tables, settings.default_language, dbupgrade.START_FAILED))
            return 1
        record_instance(settings.data_dir, url)
        open_window(start_url(url), window_title(settings.hospital_name), settings.data_dir)
    finally:
        forget_instance(settings.data_dir)
        server.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    multiprocessing.freeze_support()  # the installed program also starts its server process
    raise SystemExit(main())
