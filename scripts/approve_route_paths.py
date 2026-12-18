"""Review the candidate 2026 paths and write the approved ones into
src/notibondi/route_paths.geojson.

    uv run python scripts/approve_route_paths.py map     # -> data/route_paths_review.html
    uv run python scripts/approve_route_paths.py write   # -> src/notibondi/route_paths.geojson

The candidates come from scripts/route_path_candidates.py
(data/route_path_candidates.geojson, not in git). `map` draws each one next
to its 2021 path (from data/gtfs.zip), the IDE path if route_paths.geojson
has one, and the OSM route it was checked against, with its numbers. The
directions OSM disagrees with are there too, to look at, but can't be
approved.

A person approves: route_paths_approved.csv, next to this script, has one
row per approved branch and direction, with an optional note of the
reviewer (the map writes those rows for you to paste). `write` keeps the
ide_2026 paths of route_paths.geojson and replaces all the traces ones
with the approved list, so a row taken out of the list goes out of the
file too. An IDE path wins: approving a direction that has one is an error.
"""

import argparse
import csv
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from ide_route_paths import dumps
from route_path_candidates import (
    ANALYSIS,
    gtfs_shapes,
    number,
)
from route_path_candidates import OUT as CANDIDATES

ROOT = Path(__file__).parent.parent
APPROVED = Path(__file__).parent / "route_paths_approved.csv"
ROUTE_PATHS = ROOT / "src" / "notibondi" / "route_paths.geojson"
TEMPLATE = Path(__file__).parent / "approve_route_paths.html"
REVIEW = ROOT / "data" / "route_paths_review.html"
GTFS = ROOT / "data" / "gtfs.zip"
OSM = ANALYSIS / "osm_bus_routes.json"

TRACES = {"traces_osm", "traces"}
REVIEWED = {"candidate", "osm_disagrees", "direction_unclear"}
THIN_M = 15  # the map draws a point of a line every 15 m at most


def key(feature: dict) -> tuple[str, int]:
    p = feature["properties"]
    return p["route_short_name"], p["direction_id"]


def read_approved(path: Path) -> dict[tuple[str, int], str]:
    """{(branch, direction_id): the reviewer's note, maybe empty}."""
    out = {}
    with path.open(newline="") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):
            branch = (row["route_short_name"] or "").strip()
            direction = (row["direction_id"] or "").strip()
            if direction not in ("0", "1") or not branch:
                raise ValueError(f"{path.name}, line {n}: needs a branch and 0 or 1")
            if (branch, int(direction)) in out:
                raise ValueError(f"{path.name}, line {n}: {branch} {direction} twice")
            out[branch, int(direction)] = (row.get("note") or "").strip()
    return out


def approved_feature(candidate: dict, reviewer_note: str) -> dict:
    """The candidate as route_paths.geojson wants it: its path alone, and its
    note followed by the reviewer's."""
    p = candidate["properties"]
    line = candidate["geometry"]["geometries"][0]
    note = p["note"] + (f". {reviewer_note}" if reviewer_note else "")
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": line["coordinates"]},
        "properties": {
            "route_short_name": p["route_short_name"],
            "direction_id": p["direction_id"],
            "source": p["source"],
            "confidence": p["confidence"],
            "checked_on": p["checked_on"],
            "note": note,
        },
    }


def merge(
    current: list[dict], candidates: list[dict], approved: dict[tuple[str, int], str]
) -> list[dict]:
    """The features of route_paths.geojson: the ones not from traces as they
    are, and one per approved direction. Raises ValueError with every
    problem of the list."""
    kept = [f for f in current if f["properties"]["source"] not in TRACES]
    other = {key(f): f["properties"]["source"] for f in kept}
    by_key = {key(c): c for c in candidates}
    problems, added = [], []
    for k, reviewer_note in approved.items():
        c = by_key.get(k)
        where = f"{k[0]} {k[1]}"
        if k in other:
            problems.append(f"{where}: already has a {other[k]} path, which wins")
        elif c is None:
            problems.append(f"{where}: not among the candidates")
        elif c["properties"]["status"] != "candidate":
            problems.append(f"{where}: is {c['properties']['status']}, not a candidate")
        else:
            added.append(approved_feature(c, reviewer_note))
    if problems:
        raise ValueError("\n".join(problems))
    # The order of ide_route_paths.py, so neither script reorders the file
    return sorted(kept + added, key=key)


def thin(line: list, metres: float = THIN_M) -> list:
    """The line with a point every `metres` at most, rounded to 5 decimals
    (about 1 m), so the map's page stays small."""
    if not line:
        return []
    out = [line[0]]
    for lon, lat in line[1:-1]:
        dx = (lon - out[-1][0]) * 111_320 * math.cos(math.radians(lat))
        dy = (lat - out[-1][1]) * 110_540
        if dx * dx + dy * dy >= metres * metres:
            out.append((lon, lat))
    out.append(line[-1])
    return [[round(x, 5), round(y, 5)] for x, y, *_ in out]


def review_data(
    candidates: list[dict],
    old: dict[tuple[str, int], list[list]],
    current: list[dict],
    osm: dict[int, list],
    approved: dict[tuple[str, int], str],
) -> list[dict]:
    """One case per direction to review, candidates first and the biggest
    changes on top. Lines are (lon, lat)."""
    ide = {
        key(f): f["geometry"]["coordinates"]
        for f in current
        if f["properties"]["source"] not in TRACES
    }
    cases = []
    for c in candidates:
        p = c["properties"]
        if p["status"] not in REVIEWED:
            continue
        k = key(c)
        path, new = c["geometry"]["geometries"]
        cases.append(
            {
                "b": k[0],
                "d": k[1],
                "status": p["status"],
                "source": p["source"],
                "note": p["note"],
                "nums": {
                    n: p.get(n)
                    for n in (
                        "runs",
                        "variant_runs",
                        "variant_share",
                        "variants",
                        "km",
                        "new_km",
                        "other_branch_km",
                        "osm_path",
                        "osm_new",
                    )
                },
                "osm_name": p.get("osm_name"),
                "osm_edited": p.get("osm_edited"),
                "other_branches": p.get("other_branches") or [],
                "ide": k in ide,
                "approved": approved.get(k),
                "path": thin(path["coordinates"]),
                "new": new["coordinates"],
                "old": [thin(line) for line in old.get(k, [])],
                "ide_path": thin(ide[k]) if k in ide else [],
                "osm": [thin(line) for line in osm.get(p.get("osm_id"), [])],
            }
        )
    order = {"candidate": 0, "direction_unclear": 1, "osm_disagrees": 2}
    cases.sort(key=lambda x: (order[x["status"]], -(x["nums"]["new_km"] or 0)))
    return cases


def read_candidates() -> list[dict]:
    if not CANDIDATES.exists():
        sys.exit(f"{CANDIDATES} is missing: run scripts/route_path_candidates.py first")
    return json.loads(CANDIDATES.read_text())["features"]


def write_map() -> None:
    candidates = read_candidates()
    current = json.loads(ROUTE_PATHS.read_text())["features"]
    numbers = {number(key(c)[0]) for c in candidates}
    old = gtfs_shapes(GTFS, numbers)
    wanted = {c["properties"].get("osm_id") for c in candidates}
    osm = {
        o["id"]: o["lines"] for o in json.loads(OSM.read_text()) if o["id"] in wanted
    }
    cases = review_data(candidates, old, current, osm, read_approved(APPROVED))
    data = json.dumps(cases, ensure_ascii=False, separators=(",", ":"))
    REVIEW.write_text(TEMPLATE.read_text().replace("/*DATA*/[]", data))
    counts = {}
    for c in cases:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    print(
        f"{len(cases)} directions {counts} -> {REVIEW} ({REVIEW.stat().st_size // 1024} KB)"
    )


def write_paths() -> None:
    current = json.loads(ROUTE_PATHS.read_text())["features"]
    try:
        features = merge(current, read_candidates(), read_approved(APPROVED))
    except ValueError as e:
        sys.exit(f"{APPROVED.name}:\n{e}")
    ROUTE_PATHS.write_text(dumps(features))
    counts = {}
    for f in features:
        counts[f["properties"]["source"]] = counts.get(f["properties"]["source"], 0) + 1
    print(f"{len(features)} paths {counts} -> {ROUTE_PATHS}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["map", "write"])
    args = parser.parse_args()
    write_map() if args.command == "map" else write_paths()


if __name__ == "__main__":
    main()
