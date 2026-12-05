"""The background sync loop of an online install (docs/SYNC.md, parts 5 and 6).

One daemon thread per app, started and stopped with the app (``main.lifespan``). Every
``interval`` seconds, or at once when ``wake()`` is called, it pushes what is waiting, then
pulls and applies what other computers sent. While the
relay can't be reached it waits longer each time (doubling up to ``max_wait``), so a computer
offline for days costs nothing. No screen waits for it (CLAUDE.md rule 1).

This is a plain thread rather than a job queue: a desktop install is one process, and sync
needs no persistence beyond the outbox itself.
"""

import logging
import threading
from datetime import UTC, datetime
from typing import Any

from vshms.sync import device
from vshms.sync.inbox import pull_pending
from vshms.sync.push import Pushed, push_pending
from vshms.sync.relay import RelayClient

log = logging.getLogger(__name__)


class SyncRunner:
    def __init__(self, state: Any, *, interval: float = 60.0, max_wait: float = 1800.0) -> None:
        self.state = state  # the app's state: read afresh each round, as connecting replaces it
        self.interval = interval
        self.max_wait = max_wait
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="vshms-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=30)

    def wake(self) -> None:
        """Sync now, without waiting for the next round."""
        self._wake.set()

    def run_once(self) -> Pushed:
        state = self.state
        with state.session_factory() as session:
            enrolment = device.current(session)
            if enrolment is None:
                return Pushed(0, "not_connected")
            client = RelayClient(enrolment.relay_url, token=enrolment.token,
                                 transport=getattr(state, "relay_transport", None))  # fmt: skip
            pushed = push_pending(session, client, state.hlc, datetime.now(UTC))
            if pushed.error:
                return pushed
            pulled = pull_pending(session, client, state.hlc, datetime.now(UTC))
            return Pushed(pushed.sent, pulled.error)

    def _loop(self) -> None:
        wait = 0.0  # first round straight away
        while not self._stop.is_set():
            self._wake.wait(wait)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                result = self.run_once()
            except Exception as error:
                # Only the kind of failure: a database error's text can hold row values.
                log.error("sync round failed: %s", type(error).__name__)
                result = Pushed(0, "error")
            failing = result.error not in ("", "not_connected")
            wait = min(max(wait * 2, self.interval), self.max_wait) if failing else self.interval
