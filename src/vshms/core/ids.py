"""UUIDv7 identifiers: time-ordered, so new rows append to the end of indexes and sort by age."""

import os
import time
import uuid


def uuid7() -> str:
    """A new UUIDv7 as a 36-character string (48-bit millisecond timestamp, then random bits)."""
    millis = time.time_ns() // 1_000_000
    value = (millis & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76  # version 7
    random_bits = int.from_bytes(os.urandom(10), "big")
    value |= ((random_bits >> 62) & 0xFFF) << 64  # rand_a (12 bits)
    value |= 0b10 << 62  # RFC 4122 variant
    value |= random_bits & ((1 << 62) - 1)  # rand_b (62 bits)
    return str(uuid.UUID(int=value))


# Fixed namespace for ``fixed_id``: never change it, or rows made before and after won't match.
_FIXED = uuid.UUID("6f2c9d1e-3b7a-5c48-9e0d-2a1b4c6d8e0f")


def fixed_id(name: str) -> str:
    """The same id on every computer for a row the hospital has only one of (a setting such as
    the IPD policy or one module's switch). Two computers that each make it make the same row,
    and sync keeps the later edit, instead of two rows that clash (docs/SYNC.md)."""
    return str(uuid.uuid5(_FIXED, name))
