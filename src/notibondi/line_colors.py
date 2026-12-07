"""The color of each line, for its chip in the lists and its path on the map.

The GTFS has no route_color. The color is the one of its buses, from
line_colors.csv (OpenStreetMap, plus corrections by hand; see
scripts/osm_line_colors.py). A number not in it gets one of PALETTE, picked
by a stable hash. All branches of a number share it ("152A" and "152B" are
the same buses to a rider).

The chips get it from CSS classes, not inline styles (the CSP of stage 11):
line-c0 .. line-c7 for the palette, in style.css, and line-n<number> for the
CSV, in static/line_colors.css, which `make colors` writes from the CSV. The
map gets the hex in the GeoJSON, so the color is decided only here.
"""

import csv
import zlib
from pathlib import Path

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


CSV = Path(__file__).parent / "line_colors.csv"
CSS = Path(__file__).parent / "static" / "line_colors.css"


def load_colors(path: Path = CSV) -> dict[str, tuple[str, str]]:
    """{"108": ("#007dc5", "")}: each number's color and second color."""
    with path.open(newline="") as f:
        return {r["number"]: (r["color"], r["color2"]) for r in csv.DictReader(f)}


COLORS = load_colors()


def number_key(name: str) -> str:
    """ "108" for "108A"; the name itself if it has no number ("Expreso")."""
    return line_number(name) or name.strip().upper()


def line_color_index(name: str) -> int:
    """Where in PALETTE the line's color is. crc32, not hash(): Python
    salts str hashes per process, so hash() would change on every restart."""
    return zlib.crc32(number_key(name).encode()) % len(PALETTE)


def line_color(name: str) -> str:
    """The line's color as a hex string, for the map: its buses' one, or the
    palette's when we don't know it."""
    known = COLORS.get(number_key(name))
    return known[0] if known else PALETTE[line_color_index(name)]


def outline_color(color: str) -> str:
    """White on a dark color, black on a light one, whichever stands out
    more (WCAG contrast): the ring around a bus on the map, and the number
    on a chip."""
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
    key = number_key(name)
    if key in COLORS:
        return f"line-chip line-n{key}"
    return f"line-chip line-c{line_color_index(name)}"


def line_colors_css(colors: dict[str, tuple[str, str]]) -> str:
    """static/line_colors.css: a class per number of the CSV, with its color
    and the number in white or black, whichever reads on it."""
    lines = [
        "/* Written by `make colors` from line_colors.csv: don't edit by hand */",
        *(
            f".line-n{n} {{ --chip: {color}; --chip-ink: {outline_color(color)}; }}"
            for n, (color, _) in sorted(colors.items(), key=lambda kv: int(kv[0]))
        ),
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    CSS.write_text(line_colors_css(COLORS))
    print(f"{len(COLORS)} lines in {CSS}")
