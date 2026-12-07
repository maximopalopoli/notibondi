"""scripts/osm_line_colors.py and the CSV it writes."""

import csv
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location(
    "osm_line_colors", ROOT / "scripts" / "osm_line_colors.py"
)
osm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(osm)


def route(ref="", name="", colour=None):
    tags = {"ref": ref, "name": name}
    if colour:
        tags["colour"] = colour
    return {"type": "relation", "tags": tags}


def test_the_number_comes_from_the_ref_or_the_name():
    assert osm.line_number({"ref": "108A"}) == "108"
    assert osm.line_number({"ref": "328-A"}) == "328"
    assert osm.line_number({"ref": "", "name": "Línea 17: Facultad → Wilde"}) == "17"
    assert osm.line_number({"ref": "X", "name": "Expreso"}) is None


def test_names_become_a_hex_and_odd_values_are_skipped():
    assert osm.hex_color("Red") == osm.NAMED["red"]
    assert osm.hex_color("#007DC5") == "#007dc5"
    assert osm.hex_color("rojo") is None


def test_a_number_takes_the_color_most_of_its_branches_have():
    elements = [
        route("130M", colour="green"),
        route("130B", colour="green"),
        route("130C", colour="red"),
        route("60A"),  # no colour: nothing
    ]
    [row] = osm.rows(elements, {})
    assert row["number"] == "130"
    assert row["color"] == osm.NAMED["green"]
    assert row["source"] == "osm"
    assert row["osm"] == "greenx2 redx1"


def test_manual_rows_are_kept():
    manual = {
        "108": {
            "number": "108",
            "color": "#14213d",
            "color2": "",
            "source": "manual",
            "osm": "",
        }
    }
    rows = osm.rows([route("108A", colour="#007dc5")], manual)
    assert rows == [manual["108"]]


def test_the_csv_has_a_hex_per_line():
    with (ROOT / "src/notibondi/line_colors.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert rows
    for row in rows:
        assert re.fullmatch(r"\d+", row["number"])
        assert re.fullmatch(r"#[0-9a-f]{6}", row["color"])
        assert re.fullmatch(r"(#[0-9a-f]{6})?", row["color2"])
        assert row["source"] in {"osm", "manual"}
