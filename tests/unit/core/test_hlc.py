"""The hybrid logical clock: monotonic on one device, never backwards on receive, text order
equals logical order."""

import itertools

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vshms.core.hlc import (
    ENCODED_LENGTH,
    LATEST_ACCEPTED_WALL_MS,
    MAX_COUNTER,
    Hlc,
    HlcError,
    HybridClock,
)

walls = st.integers(min_value=0, max_value=10**13 - 1)
devices = st.text(alphabet="ABCDEFabcdef0123456789", min_size=1, max_size=16)
stamps = st.builds(Hlc, walls, st.integers(0, MAX_COUNTER), devices)


class FakeWall:
    """A wall clock the test moves by hand, forwards or backwards."""

    def __init__(self, ms: int = 1_796_400_000_000) -> None:
        self.ms = ms

    def __call__(self) -> int:
        return self.ms


@given(st.lists(walls, min_size=1, max_size=60))
def test_timestamps_strictly_increase_on_one_device_whatever_the_wall_clock_does(
    readings: list[int],
) -> None:
    """Invariant: successive stamps from one clock strictly increase, including when the wall
    clock jumps backwards or stands still."""
    wall = FakeWall()
    clock = HybridClock("DEV1", wall)

    issued = []
    for reading in readings:
        wall.ms = reading
        issued.append(clock.now())

    assert all(a < b for a, b in itertools.pairwise(issued))
    assert [s.encode() for s in issued] == sorted(s.encode() for s in issued)


@given(
    st.lists(st.tuples(st.sampled_from(["now", "receive"]), walls, stamps), min_size=1, max_size=40)
)
@settings(max_examples=80)
def test_receiving_a_remote_stamp_never_moves_the_clock_backwards(
    steps: list[tuple[str, int, Hlc]],
) -> None:
    """Invariant: after any mix of local changes and received stamps, every stamp the clock
    issues is greater than the previous one and greater than any remote stamp just received.
    A remote stamp from after the year 2200 is refused and changes nothing."""
    wall = FakeWall()
    clock = HybridClock("DEV1", wall)
    previous = clock.now()

    for action, reading, remote in steps:
        wall.ms = reading
        if action == "receive" and remote.wall_ms > LATEST_ACCEPTED_WALL_MS:
            with pytest.raises(HlcError):
                clock.receive(remote)  # refused, and the clock is unchanged
            continue
        issued = clock.now() if action == "now" else clock.receive(remote)
        assert issued > previous
        if action == "receive":
            assert issued > remote
        previous = issued


@given(stamps, stamps)
def test_text_order_matches_logical_order(a: Hlc, b: Hlc) -> None:
    """Invariant: comparing the encoded strings gives the same answer as comparing the stamps,
    and (wall, counter) decides before the device does."""
    assert (a.encode() < b.encode()) == (a < b)
    if (a.wall_ms, a.counter) != (b.wall_ms, b.counter):
        assert (a < b) == ((a.wall_ms, a.counter) < (b.wall_ms, b.counter))


@given(stamps)
def test_encoding_round_trips_and_has_a_fixed_width(stamp: Hlc) -> None:
    text = stamp.encode()

    assert len(text) == ENCODED_LENGTH == 36
    assert Hlc.parse(text) == stamp


def test_a_clock_that_jumps_back_an_hour_keeps_counting_up() -> None:
    wall = FakeWall()
    clock = HybridClock("DEV1", wall)
    before = clock.now()

    wall.ms -= 3_600_000  # dead CMOS battery: the PC thinks it is an hour earlier
    after = clock.now()

    assert after > before
    assert after.wall_ms == before.wall_ms  # held at the last known time, counting up


def test_several_changes_in_one_millisecond_get_distinct_increasing_counters() -> None:
    clock = HybridClock("DEV1", FakeWall())

    counters = [clock.now().counter for _ in range(4)]

    assert counters == [0, 1, 2, 3]


def test_the_counter_borrows_the_next_millisecond_instead_of_overflowing() -> None:
    clock = HybridClock("DEV1", FakeWall(), last=Hlc(1_796_400_000_000, MAX_COUNTER, "DEV1"))

    stamp = clock.now()

    assert (stamp.wall_ms, stamp.counter) == (1_796_400_000_001, 0)


def test_a_restart_after_the_clock_went_back_cannot_reissue_a_stamp() -> None:
    last = Hlc(1_796_400_000_000, 5, "DEV1")
    clock = HybridClock("DEV1", FakeWall(1_000), last=last.encode())  # clock now far in the past

    assert clock.now() > last


def test_two_devices_that_exchange_stamps_order_a_reply_after_its_cause() -> None:
    a_wall, b_wall = FakeWall(1_796_400_000_000), FakeWall(1_796_400_000_000 - 90_000)  # B is slow
    a, b = HybridClock("DEVA", a_wall), HybridClock("DEVB", b_wall)

    sent = a.now()
    reply = b.receive(sent)
    next_from_a = a.receive(reply)

    assert sent < reply < next_from_a


def test_a_remote_stamp_far_in_the_future_is_followed_not_ignored() -> None:
    clock = HybridClock("DEV1", FakeWall())
    future = Hlc(1_796_400_000_000 + 10**9, 0, "DEV2")

    assert clock.receive(future) > future
    assert clock.now().wall_ms >= future.wall_ms


@pytest.mark.parametrize(
    "bad", ["", "x" * 36, "1796400000000-00007-KM1", "17964000000-00007-KM1-------------------"]
)
def test_a_malformed_timestamp_is_refused(bad: str) -> None:
    with pytest.raises(HlcError):
        Hlc.parse(bad)


@pytest.mark.parametrize("device", ["", "has space", "a" * 17, "ünï"])
def test_a_bad_device_id_is_refused(device: str) -> None:
    with pytest.raises(HlcError):
        HybridClock(device)
    with pytest.raises(HlcError):
        Hlc(1, 0, device)


@pytest.mark.parametrize("args", [(-1, 0), (10**13, 0), (0, -1), (0, MAX_COUNTER + 1)])
def test_out_of_range_parts_are_refused(args: tuple[int, int]) -> None:
    with pytest.raises(HlcError):
        Hlc(args[0], args[1], "DEV1")


def test_the_system_clock_is_the_default_source() -> None:
    assert HybridClock("DEV1").now().wall_ms > 1_700_000_000_000


def test_a_stamp_from_after_2200_is_refused_and_changes_nothing() -> None:
    clock = HybridClock("DEV1", FakeWall())
    before = clock.now()

    with pytest.raises(HlcError, match="2200"):
        clock.receive(Hlc(9_999_999_999_999, 99_998, "DEV2"))

    after = clock.now()
    assert after > before and after.wall_ms == before.wall_ms  # not pushed to the year 2286


def test_a_stamp_just_before_the_limit_is_still_followed() -> None:
    clock = HybridClock("DEV1", FakeWall())
    edge = Hlc(LATEST_ACCEPTED_WALL_MS, MAX_COUNTER, "DEV2")

    assert clock.receive(edge) > edge
