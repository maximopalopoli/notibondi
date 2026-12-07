"""The color of each line: the same in every list and on the map."""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from notibondi import main
from notibondi.line_colors import (
    COLORS,
    CSS,
    PALETTE,
    chip_class,
    line_color,
    line_color_index,
    line_colors_css,
    outline_color,
)
from notibondi.realtime import Vehicle
from notibondi.stops import stop_line_paths
from notibondi.worker import LiveFeed, vehicles_geojson

PLAZA_ITALIA = "6490106165"
STYLE = Path(main.__file__).parent / "static" / "style.css"


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio between two #rrggbb colors."""

    def luminance(color: str) -> float:
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (
            c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        )
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_a_line_has_the_color_of_its_buses():
    # line_colors.csv: the 108's buses are blue
    assert line_color("108A") == "#007dc5"
    assert chip_class("108A") == "line-chip line-n108"


@pytest.mark.parametrize("name", ["707", "Expreso"])
def test_a_line_without_a_known_color_gets_one_of_the_palette(name):
    assert line_color(name) in PALETTE
    assert chip_class(name) == f"line-chip line-c{line_color_index(name)}"


def test_the_branches_of_a_number_share_its_color():
    assert line_color("152A") == line_color("152B") == line_color("152")
    assert line_color("1 B") == line_color("1")
    assert chip_class("505R3") == chip_class("505")


def test_the_css_of_the_line_colors_is_up_to_date():
    # Edited the CSV? `make colors` writes the CSS again
    assert CSS.read_text() == line_colors_css(COLORS)


@pytest.mark.parametrize("number", sorted(COLORS, key=int))
def test_the_number_on_a_chip_is_readable(number):
    color, _ = COLORS[number]
    assert contrast(outline_color(color), color) >= 4.5


def test_the_color_is_the_same_in_another_process():
    # hash() would pass in one process and change after a restart (PYTHONHASHSEED)
    code = "from notibondi.line_colors import line_color_index as i; print(i('152A'))"
    other = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONHASHSEED": "123"},
    )
    assert int(other.stdout) == line_color_index("152A")


def test_the_lines_spread_over_the_palette():
    # Not all in two colors: 100 numbers use every color of the palette
    assert {line_color_index(str(n)) for n in range(1, 101)} == set(range(len(PALETTE)))


@pytest.mark.parametrize("color", PALETTE)
def test_white_text_is_readable_on_every_color(color):
    assert contrast("#ffffff", color) >= 4.5


def test_the_css_has_the_same_palette():
    css = STYLE.read_text()
    found = dict(re.findall(r"--line-(\d+):\s*(#[0-9a-f]{6});", css))
    assert [found[str(i)] for i in range(len(PALETTE))] == list(PALETTE)
    for i in range(len(PALETTE)):
        assert f".line-c{i} {{ --chip: var(--line-{i}); }}" in css


def test_the_path_of_a_line_comes_with_its_color(conn):
    paths = stop_line_paths(conn, PLAZA_ITALIA, "152A")

    assert paths["features"]
    assert {f["properties"]["color"] for f in paths["features"]} == {line_color("152A")}


def test_the_buses_come_with_the_color_of_their_line():
    bus = Vehicle(
        "1",
        lat=-34.58,
        lon=-58.42,
        timestamp=int(time.time()),
        label="1",
        direction_id=0,
    )
    live = LiveFeed(lines={"311": "152A"}, unknown_branch={}, vehicles={"311": [bus]})

    (feature,) = vehicles_geojson(live, "152A", time.time())["features"]

    assert feature["properties"]["color"] == line_color("152A")


def test_a_bus_ring_is_white_on_dark_colors_and_black_on_light_ones():
    assert outline_color("#000000") == "#ffffff"
    assert outline_color("#ffffff") == "#000000"
    assert outline_color("#facc15") == "#000000"  # yellow


def test_every_line_color_gets_a_white_ring():
    # The palette is dark (white text on it), so its buses all ring in white
    assert {outline_color(color) for color in PALETTE} == {"#ffffff"}
