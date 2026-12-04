import uuid

from hypothesis import given
from hypothesis import strategies as st

from vshms.core.ids import uuid7


def test_uuid7_is_a_version_7_rfc4122_uuid() -> None:
    value = uuid.UUID(uuid7())

    assert value.version == 7
    assert value.variant == uuid.RFC_4122


@given(st.integers(min_value=2, max_value=200))
def test_uuid7_ids_are_unique_and_time_ordered_by_prefix(count: int) -> None:
    """Invariant: ids never repeat, and the 48-bit time prefix never goes backwards."""
    ids = [uuid7() for _ in range(count)]

    assert len(set(ids)) == count
    prefixes = [i.replace("-", "")[:12] for i in ids]
    assert prefixes == sorted(prefixes)
