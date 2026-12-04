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
