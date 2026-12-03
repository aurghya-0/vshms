"""Scannable Code 128 barcodes as inline SVG, drawn offline.

The library turns text into the bar pattern; the SVG is built here in module units so it scales
to any paper (the caller sets the height and width in CSS).
"""

from barcode import Code128
from barcode.writer import SVGWriter

QUIET_MODULES = 10  # blank margin each side that scanners need


def code128_svg(text: str, label: str = "") -> str:
    """An inline SVG of ``text`` as a Code 128 barcode. Raises ValueError for non-ASCII text."""
    if not text or not text.isascii():
        raise ValueError("Barcodes need plain ASCII text")
    pattern: str = Code128(text, writer=SVGWriter()).build()[0]
    total = len(pattern) + 2 * QUIET_MODULES
    bars: list[str] = []
    start: int | None = None
    for index, module in enumerate([*pattern, "0"]):
        if module == "1" and start is None:
            start = index
        elif module != "1" and start is not None:
            bars.append(f"M{start + QUIET_MODULES} 0h{index - start}v1h-{index - start}z")
            start = None
    title = label or f"Barcode {text}"
    return (
        f'<svg class="barcode" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} 1" '
        f'style="--modules: {total}" '
        f'preserveAspectRatio="none" role="img" aria-label="{_escape(title)}" '
        f'shape-rendering="crispEdges"><path fill="currentColor" d="{"".join(bars)}"/></svg>'
    )


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
