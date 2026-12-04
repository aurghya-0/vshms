"""Helpers for reading repeated form rows (one value per row, same field name)."""

from fastapi.datastructures import FormData


def text(form: FormData, key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


def column(form: FormData, key: str) -> list[str]:
    return [str(v).strip() for v in form.getlist(key)]


def merge_quantities(
    ids: list[str], quantities: list[str], *, cap: int = 100_000
) -> list[tuple[str, int]]:
    """(item id, units) pairs from parallel columns. Repeats add up; blank or bad counts are 1."""
    merged: dict[str, int] = {}
    for index, item_id in enumerate(ids):
        raw = quantities[index].replace(",", "") if index < len(quantities) else "1"
        count = int(raw) if raw.isdigit() else 1
        merged[item_id] = min(cap, merged.get(item_id, 0) + max(count, 1))
    return list(merged.items())
