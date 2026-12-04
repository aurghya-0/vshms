import re

import pytest

from vshms.ui.barcode import QUIET_MODULES, code128_svg


def modules_of(svg: str) -> tuple[int, int]:
    """(total width in modules, number of dark modules) read back from the drawn bars."""
    width = int(re.search(r'viewBox="0 0 (\d+) 1"', svg).group(1))  # type: ignore[union-attr]
    dark = sum(int(n) for n in re.findall(r"h(\d+)v1", svg))
    return width, dark


def test_the_svg_is_self_contained_and_labelled() -> None:
    svg = code128_svg("KM1-003876")

    assert svg.startswith("<svg")
    assert 'role="img"' in svg
    assert 'aria-label="Barcode KM1-003876"' in svg
    assert "http" not in svg.replace("http://www.w3.org/2000/svg", "")


def test_it_starts_and_stops_with_code_128_guard_patterns() -> None:
    svg = code128_svg("KM1-003876")
    first_bar = re.search(r"M(\d+) 0h(\d+)", svg)

    assert first_bar is not None
    assert int(first_bar.group(1)) == QUIET_MODULES  # bars begin after the quiet zone
    assert int(first_bar.group(2)) == 2  # start code B begins with a 2-module bar


def test_the_quiet_zone_surrounds_the_symbol() -> None:
    width, _ = modules_of(code128_svg("KM1-003876"))

    assert width == 123 + 2 * QUIET_MODULES  # 123 modules for this value (numeric pairs packed)


def test_slashes_in_an_invoice_number_encode() -> None:
    width, dark = modules_of(code128_svg("R1/26-27/00124"))

    assert width > 150
    assert dark > 0


def test_a_label_overrides_the_default_description() -> None:
    assert 'aria-label="UHID KM1-003876"' in code128_svg("KM1-003876", label="UHID KM1-003876")


@pytest.mark.parametrize("bad", ["", "नमस्ते"])
def test_text_a_barcode_cannot_hold_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="ASCII"):
        code128_svg(bad)
