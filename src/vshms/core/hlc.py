"""Hybrid logical clock (PLAN.md section 5.4, task A2).

Every change a device makes is stamped with an ``Hlc``: wall-clock milliseconds, a counter for
changes within the same millisecond, and the device that made it. Sorting the encoded strings
sorts the changes in the order sync should apply them, and the clock never goes backwards, even
when the PC's own clock does (a dead CMOS battery, a manual change, a daylight-saving slip).

The encoded form is fixed width so plain text comparison is correct (it is what SQLite and
PostgreSQL ``ORDER BY`` and ``MAX`` use):

    1796400000000-00007-KM1-------------   wall_ms(13) "-" counter(5) "-" device(16, padded "-")

Nothing here reads the system clock by itself: the wall clock is injected, so tests can jump it
backwards and forwards. A clock is created per app (``app.state``), never as a module global.
"""

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import total_ordering

WALL_DIGITS = 13  # milliseconds since 1970 stay 13 digits until the year 2286
COUNTER_DIGITS = 5
DEVICE_WIDTH = 16  # the width of SyncBase.device_id
MAX_COUNTER = 10**COUNTER_DIGITS - 1
# A remote stamp later than this (1 January 2200) is refused, not followed. A real device cannot
# be that far ahead, and following it would leave no room in the 13 wall digits for a later
# stamp. Anything before it is followed, however far ahead of this PC's own clock.
LATEST_ACCEPTED_WALL_MS = 7_258_118_400_000
ENCODED_LENGTH = WALL_DIGITS + 1 + COUNTER_DIGITS + 1 + DEVICE_WIDTH

_DEVICE = re.compile(rf"[A-Za-z0-9]{{1,{DEVICE_WIDTH}}}")
_ENCODED = re.compile(
    rf"(\d{{{WALL_DIGITS}}})-(\d{{{COUNTER_DIGITS}}})-([A-Za-z0-9]{{1,{DEVICE_WIDTH}}})-*"
)


class HlcError(ValueError):
    """A device id or an encoded timestamp is not valid."""


@total_ordering
@dataclass(frozen=True)
class Hlc:
    wall_ms: int
    counter: int
    device: str

    def __post_init__(self) -> None:
        if not 0 <= self.wall_ms < 10**WALL_DIGITS:
            raise HlcError("wall_ms is out of range")
        if not 0 <= self.counter <= MAX_COUNTER:
            raise HlcError("counter is out of range")
        if not _DEVICE.fullmatch(self.device):
            raise HlcError("a device id is 1 to 16 letters or digits")

    def encode(self) -> str:
        wall = f"{self.wall_ms:0{WALL_DIGITS}d}"
        counter = f"{self.counter:0{COUNTER_DIGITS}d}"
        return f"{wall}-{counter}-{self.device:-<{DEVICE_WIDTH}}"

    @classmethod
    def parse(cls, text: str) -> "Hlc":
        match = _ENCODED.fullmatch(text) if len(text) == ENCODED_LENGTH else None
        if match is None:
            raise HlcError("not a valid HLC timestamp")
        return cls(int(match.group(1)), int(match.group(2)), match.group(3))

    def _key(self) -> str:
        return self.encode()

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Hlc):
            return NotImplemented
        return self._key() < other._key()

    def __str__(self) -> str:
        return self.encode()


def system_wall_ms() -> int:
    return time.time_ns() // 1_000_000


class HybridClock:
    """Issues timestamps for one device. Safe to share between threads."""

    def __init__(
        self,
        device: str,
        wall_ms: Callable[[], int] = system_wall_ms,
        last: "Hlc | str | None" = None,
    ) -> None:
        if not _DEVICE.fullmatch(device):
            raise HlcError("a device id is 1 to 16 letters or digits")
        self.device = device
        self._wall_source = wall_ms
        self._lock = threading.Lock()
        self._wall = 0
        self._counter = 0
        if last is not None:
            self.restore(last)

    def restore(self, last: "Hlc | str") -> None:
        """Start after ``last`` (the newest stamp already stored), so a restart on a PC whose
        clock went backwards cannot reissue a stamp."""
        seen = Hlc.parse(last) if isinstance(last, str) else last
        with self._lock:
            if (seen.wall_ms, seen.counter) > (self._wall, self._counter):
                self._wall, self._counter = seen.wall_ms, seen.counter

    def now(self) -> Hlc:
        """A new timestamp, strictly greater than every one this clock issued or received."""
        with self._lock:
            physical = self._wall_source()
            if physical > self._wall:
                self._wall, self._counter = physical, 0
            else:
                self._advance(self._wall, self._counter + 1)
            return Hlc(self._wall, self._counter, self.device)

    def receive(self, remote: "Hlc | str") -> Hlc:
        """Merge a timestamp from another device and return a new one after both.

        The clock then never issues anything at or below ``remote``, so a change made after
        seeing another device's change always sorts after it. A stamp from after
        ``LATEST_ACCEPTED_WALL_MS`` is refused with ``HlcError`` and the clock is unchanged.
        """
        seen = Hlc.parse(remote) if isinstance(remote, str) else remote
        if seen.wall_ms > LATEST_ACCEPTED_WALL_MS:
            raise HlcError("a timestamp from after the year 2200 cannot be real")
        with self._lock:
            physical = self._wall_source()
            wall = max(self._wall, seen.wall_ms, physical)
            if wall == self._wall == seen.wall_ms:
                counter = max(self._counter, seen.counter) + 1
            elif wall == self._wall:
                counter = self._counter + 1
            elif wall == seen.wall_ms:
                counter = seen.counter + 1
            else:
                counter = 0
            self._advance(wall, counter)
            return Hlc(self._wall, self._counter, self.device)

    def _advance(self, wall: int, counter: int) -> None:
        if counter > MAX_COUNTER:  # 100 000 changes in one millisecond: borrow the next one
            wall, counter = wall + 1, 0
        self._wall, self._counter = wall, counter
