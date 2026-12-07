"""The color of each line, for its chip in the lists and its path on the map.

The GTFS has no route_color, so the color comes from the line's number: a
stable hash picks one of PALETTE. All branches of a number share it ("152A"
and "152B" are the same buses to a rider). The CSS has the same palette as
--line-0 .. --line-7 (tests/test_line_colors.py checks they match), and the
map gets the hex in the GeoJSON, so the color is decided only here.
"""

import zlib

from notibondi.realtime import line_number

# White text on each one is >= 4.5:1 (tested). No red and no green: they'd
# be told apart only by hue, and red reads as an error
PALETTE = (
    "#c2410c",  # orange
    "#a16207",  # mustard
    "#0f766e",  # teal
    "#0369a1",  # sky
    "#4338ca",  # indigo
    "#7e22ce",  # purple
    "#be185d",  # pink
    "#57534e",  # stone
)


def line_color_index(name: str) -> int:
    """Where in PALETTE the line's color is. crc32, not hash(): Python
    salts str hashes per process, so hash() would change on every restart."""
    key = line_number(name) or name.strip().upper()
    return zlib.crc32(key.encode()) % len(PALETTE)


def line_color(name: str) -> str:
    """The line's color as a hex string, for the map."""
    return PALETTE[line_color_index(name)]


def outline_color(color: str) -> str:
    """The ring around a bus of this color on the map: white on a dark color,
    black on a light one, whichever stands out more (WCAG contrast)."""
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    # Contrast with white is 1.05 / (L + 0.05); with black, (L + 0.05) / 0.05
    return (
        "#ffffff"
        if 1.05 / (luminance + 0.05) >= (luminance + 0.05) / 0.05
        else "#000000"
    )


def number_chips(
    lines: list[str], current: str | None = None
) -> list[tuple[str, bool]]:
    """The chips of a stop's panel: one per number, not per branch (the 96
    has 17 branches at some stops; the arrivals say which one). The current
    line (?line, the panel of one line) keeps its branch: [("96G", True)].
    """
    current_number = (line_number(current) or current) if current else None
    chips: dict[str, tuple[str, bool]] = {}
    for line in lines:
        number = line_number(line) or line
        if number not in chips:
            is_current = number == current_number
            chips[number] = (current if is_current else number, is_current)
    return list(chips.values())


def chip_class(name: str) -> str:
    """The classes of a line's chip in the templates: a class, not an inline
    style, so the CSP of stage 11 doesn't need 'unsafe-inline' for styles."""
    return f"line-chip line-c{line_color_index(name)}"
