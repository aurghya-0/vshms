"""Small colour helpers. WCAG contrast for the print accent, so a pale colour cannot be chosen."""


def contrast_with_white(hex_colour: str) -> float:
    """WCAG contrast ratio of a ``#RRGGBB`` colour against white (1.0 to 21.0)."""
    digits = hex_colour.lstrip("#")
    channels = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    return 1.05 / (luminance + 0.05)
