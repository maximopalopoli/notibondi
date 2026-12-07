"""Write src/notibondi/line_colors.csv: the color of each line, from
OpenStreetMap's bus routes (their `colour` tag).

    uv run python scripts/osm_line_colors.py            # download from Overpass
    uv run python scripts/osm_line_colors.py routes.json  # an earlier download

The data is © OpenStreetMap contributors, under the ODbL. Rows with
source=manual (your corrections) are kept as they are; the rest are
rewritten.

OSM gives one color per route (a branch), often a name like "red" and not
the real shade. A number takes the color most of its branches have; the
`osm` column keeps all of them, to check by hand.
"""

import collections
import csv
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

CSV = Path(__file__).parent.parent / "src/notibondi/line_colors.csv"
OVERPASS = "https://overpass-api.de/api/interpreter"
# Buenos Aires and its suburbs (south, west, north, east)
QUERY = """[out:json][timeout:150];
relation["type"="route"]["route"="bus"](-35.2,-59.2,-34.3,-57.8);
out tags;"""
FIELDS = ["number", "color", "color2", "source", "osm"]

# The names OSM uses, as a shade that reads on the map
NAMED = {
    "red": "#d32f2f",
    "blue": "#1e5bb8",
    "green": "#2e7d32",
    "yellow": "#f2c200",
    "gray": "#6b7280",
    "brown": "#7a4a2a",
    "teal": "#0f766e",
    "khaki": "#c3b091",
    "orange": "#ea7317",
    "white": "#ffffff",
    "black": "#1f1f1f",
    "lightblue": "#4fa3d9",
}


def download() -> list[dict]:
    """The bus routes' tags. Overpass is often full: wait and retry."""
    data = urllib.parse.urlencode({"data": QUERY}).encode()
    for attempt in range(5):
        request = urllib.request.Request(
            OVERPASS, data=data, headers={"User-Agent": "notibondi-dev"}
        )
        try:
            with urllib.request.urlopen(request, timeout=200) as response:
                return json.load(response)["elements"]
        except (OSError, ValueError) as error:
            print(f"overpass failed ({error}), retrying", file=sys.stderr)
            time.sleep(30 * (attempt + 1))
    raise SystemExit("overpass kept failing: try again later")


def line_number(tags: dict) -> str | None:
    """'108' from ref '108A' or '328-A', or from a name 'Línea 108: ...'."""
    found = re.match(r"\d+", tags.get("ref", "")) or re.search(
        r"L[ií]nea (\d+)", tags.get("name", "")
    )
    if not found:
        return None
    return str(int(found.group(found.lastindex or 0)))


def hex_color(value: str) -> str | None:
    value = value.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{6}", value):
        return value
    return NAMED.get(value)


def colours_by_number(elements: list[dict]) -> dict[str, collections.Counter]:
    """Each number's OSM colors, counted over its routes."""
    found: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for element in elements:
        tags = element.get("tags", {})
        number = line_number(tags)
        if number and "colour" in tags:
            found[number][tags["colour"].strip().lower()] += 1
    return found


def rows(elements: list[dict], manual: dict[str, dict]) -> list[dict]:
    result = dict(manual)
    for number, colours in colours_by_number(elements).items():
        if number in manual:
            continue
        # The most common one that we can turn into a hex
        usable = [c for c, _ in colours.most_common() if hex_color(c)]
        if not usable:
            continue
        result[number] = {
            "number": number,
            "color": hex_color(usable[0]),
            "color2": "",
            "source": "osm",
            "osm": " ".join(f"{c}x{n}" for c, n in colours.most_common()),
        }
    return sorted(result.values(), key=lambda row: int(row["number"]))


def main() -> None:
    if len(sys.argv) > 1:
        elements = json.loads(Path(sys.argv[1]).read_text())["elements"]
    else:
        elements = download()
    manual = {}
    if CSV.exists():
        with CSV.open() as f:
            manual = {
                r["number"]: r for r in csv.DictReader(f) if r["source"] == "manual"
            }
    out = rows(elements, manual)
    with CSV.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(out)
    print(f"{len(out)} lines ({len(manual)} manual) in {CSV}")


if __name__ == "__main__":
    main()
