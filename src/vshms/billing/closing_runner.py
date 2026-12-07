"""Closes the hospital's days on this computer as they end (docs/CLOSING.md).

One daemon thread per app, started and stopped with the app (``main._lifespan``). Once a minute
it closes every ended day with money taken on this computer and no closing yet: at the end of
the day, or, for a computer that was off then, as soon as it starts. Nothing to do costs a few
small queries. When the hospital closes by hand, ``close_automatically`` does nothing.

A plain thread, like the sync loop: a desktop install is one process, and the closings are the
only state it needs.
"""

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from vshms.billing import closing

log = logging.getLogger(__name__)


class DayCloser:
    def __init__(
        self, state: Any, clock: Callable[[], datetime], *, interval: float = 60.0
    ) -> None:
        self.state = state  # the app's state: its session factory is read afresh each round
        self.clock = clock
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="vshms-closing", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30)

    def run_once(self) -> int:
        """Close what has ended; returns how many days were closed."""
        with self.state.session_factory() as session:
            made = closing.close_automatically(session, now=self.clock())
            session.commit()
        if made:
            log.info("closed %d day(s) automatically", len(made))
        return len(made)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as error:
                # Only the kind of failure: a database error's text can hold row values.
                log.error("automatic day closing failed: %s", type(error).__name__)
            self._stop.wait(self.interval)
