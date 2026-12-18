"""Candidate 2026 paths from recorded bus positions, for route_paths.geojson.

    uv run --with duckdb python scripts/route_path_candidates.py            # branches 1-200
    uv run --with duckdb python scripts/route_path_candidates.py 67A 21D    # some branches

Needs OSRM with the bus profile (scripts/osrm/bus.lua: car.lua with
access for buses and busways) on localhost:5000. From an OSM extract of the
AMBA in data/osm/amba.osm.pbf, once, and then to serve it:

    cp scripts/osrm/bus.lua data/osm/ && cd data/osm
    I="docker run --rm -u $(id -u):$(id -g) -v $PWD:/data ghcr.io/project-osrm/osrm-backend"
    $I osrm-extract -p /data/bus.lua /data/amba.osm.pbf
    $I osrm-partition /data/amba.osrm && $I osrm-customize /data/amba.osrm
    docker run -d --name osrm -p 127.0.0.1:5000:5000 -u $(id -u):$(id -g) -v $PWD:/data \
        ghcr.io/project-osrm/osrm-backend osrm-routed --algorithm mld \
        --max-matching-size 200 /data/amba.osrm

It also needs the positions as parquet (data/analysis-2026-12-15/pos, one folder per day),
the feed route_id -> branch table (branch_map.json, from the same analysis),
the 2021 GTFS (data/gtfs.zip) and the OSM bus routes (osm_bus_routes.json).
Writes data/route_path_candidates.geojson: one feature per branch and
direction with data, whatever its status, for the review (ROADMAP, item 4).

How, per branch and feed direction:
1. Up to MAX_RUNS runs (one vehicle on one trip_id and day, cut at gaps of
   GAP_S), matched to the streets by OSRM. Cached in CACHE, so the rest can
   be tuned without OSRM.
2. Each run becomes the CELL_M cells it drives through. Runs that use the
   same streets make a variant (group); a variant that lies inside a bigger
   one is that one cut short and joins it. The main variant is the biggest.
3. Its path (footprint) = the cells PATH_SHARE of its runs drive through.
   Against the 2021 direction it looks like most: the stretches farther than
   NEAR_CELLS from it. A stretch is new when it's not on the branch's other
   2021 direction nor on another branch of the same number (the feed mixes
   branches: that's not a new street).
4. Candidate when the main variant has MAIN_SHARE of the runs, MAIN_RUNS
   runs, and NEW_KM of new streets. Source traces_osm when the OSM route of
   the line has OSM_SHARE of the new streets, traces when OSM has no route
   for the line; when OSM has the line but not the new streets, it's left
   out (status osm_disagrees).
5. The geometry is the run of the main variant most like its path
   (Jaccard of cells), as OSRM matched it: it runs the way the bus went.

Distances are counted in cells: NEAR_CELLS = 2 is "within ~60 m".
"""

import argparse
import csv
import gzip
import io
import itertools
import json
import math
import re
import statistics
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
ANALYSIS = ROOT / "data" / "analysis-2026-12-15"
OUT = ROOT / "data" / "route_path_candidates.geojson"
CACHE = ROOT / "data" / "route_path_candidates_cache"
OSRM = "http://localhost:5000"

MAX_RUNS, MIN_POINTS, GAP_S, RADIUS_M = 100, 10, 300, 40
CELL_M, STEP_M = 30, 10
FIT, PATH_SHARE = 0.8, 0.5
MAIN_SHARE, MAIN_RUNS = 0.5, 20
NEAR_CELLS, OSM_NEAR_CELLS = 2, 1
MIN_STRETCH_CELLS, MIN_STRETCH_KM = 10, 0.3
OTHER_SHARE, NEW_KM, OSM_SHARE = 0.5, 0.5, 0.7
MAX_JUMP_M = 150

# The cases the analysis of 2026-12-15 already knew (ROADMAP, item 3)
# 91A was one too, but 0.5 km of its new streets are neither in OSM nor in
# the IDE (a detour?): it's osm_disagrees, and its IDE path wins anyway.
KNOWN_NEW = ["67A", "20B", "24A", "24B", "19A", "22A", "103A", "29A"]
KNOWN_NOT = ["21D", "159C", "188B"]  # the feed mixes in other branches

LAT0, LON0 = -34.6, -58.45
KX, KY = 111_320 * math.cos(math.radians(LAT0)), 110_574


# Cells


def xy(lon: float, lat: float) -> tuple[float, float]:
    return (lon - LON0) * KX, (lat - LAT0) * KY


def lonlat(x: float, y: float) -> tuple[float, float]:
    return x / KX + LON0, y / KY + LAT0


def cells_seq(lines: list[list]) -> list[tuple[int, int]]:
    """The cell of every STEP_M metres along the lines ((lon, lat) lists):
    the path of a run, with repeats, so counting them gives metres."""
    out = []
    for line in lines:
        points = [xy(*p[:2]) for p in line]
        for (x0, y0), (x1, y1) in itertools.pairwise(points):
            n = max(1, math.ceil(math.hypot(x1 - x0, y1 - y0) / STEP_M))
            for i in range(n):
                x, y = x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n
                out.append((int(x // CELL_M), int(y // CELL_M)))
        if points:
            x, y = points[-1]
            out.append((int(x // CELL_M), int(y // CELL_M)))
    return out


def dilate(cells: set, r: int) -> set:
    """The cells within r cells (a square) of these."""
    return {
        (x + dx, y + dy)
        for x, y in cells
        for dx in range(-r, r + 1)
        for dy in range(-r, r + 1)
    }


def components(cells: set, gap: int = 2) -> list[set]:
    """Groups of cells that touch, within gap cells."""
    left, out = set(cells), []
    while left:
        stack = [left.pop()]
        comp = set(stack)
        while stack:
            x, y = stack.pop()
            for dx in range(-gap, gap + 1):
                for dy in range(-gap, gap + 1):
                    k = (x + dx, y + dy)
                    if k in left:
                        left.remove(k)
                        comp.add(k)
                        stack.append(k)
        out.append(comp)
    return out


def share_in(cells: set, area: set) -> float:
    return len(cells & area) / len(cells) if cells else 0.0


# Variants


def footprint(sets: list[set]) -> set:
    """The cells PATH_SHARE of the runs go through."""
    count = Counter(k for s in sets for k in s)
    return {k for k, n in count.items() if n >= PATH_SHARE * len(sets)}


def group(sets: list[set]) -> list[dict]:
    """The runs (sets of cells) grouped by the streets they use: a list of
    {"runs": [index], "path": cells}, the most runs first.

    Longest run first, each joins the first variant whose path holds FIT of
    its cells, or starts one. Then each run goes again to the variant that
    holds most of it, twice. Last, a variant whose path lies FIT inside a
    bigger one's is that one cut short: it joins it, and the path stays the
    bigger one's (the cut runs would thin it out)."""
    groups = []
    for i in sorted(range(len(sets)), key=lambda i: -len(sets[i])):
        for g in groups:
            if len(sets[i] & g["path"]) >= FIT * len(sets[i]):
                g["runs"].append(i)
                g["path"] = footprint([sets[j] for j in g["runs"]]) or g["path"]
                break
        else:
            groups.append({"runs": [i], "path": set(sets[i])})
    for _ in range(2):
        paths = [g["path"] for g in groups]
        members = [[] for _ in paths]
        for i, s in enumerate(sets):
            best = max(
                range(len(paths)),
                key=lambda v: (len(s & paths[v]) / len(s), -len(paths[v])),
            )
            members[best].append(i)
        groups = [
            {"runs": m, "path": footprint([sets[j] for j in m])} for m in members if m
        ]
    groups = [g for g in groups if g["path"]]

    merged = []
    for g in sorted(groups, key=lambda g: -len(g["path"])):
        for big in merged:
            if share_in(g["path"], big["path"]) >= FIT:
                big["runs"] += g["runs"]
                break
        else:
            merged.append(g)
    return sorted(merged, key=lambda g: -len(g["runs"]))


def run_km(runs: list[list], cells: set) -> float:
    """Median km the runs that enter these cells drive inside them."""
    km = [sum(c in cells for c in seq) * STEP_M / 1000 for seq in runs]
    km = [k for k in km if k > 0]
    return statistics.median(km) if km else 0.0


def join(lines: list[list]) -> tuple[list, float]:
    """One line from the pieces OSRM matched in order, and the biggest jump
    between two pieces in metres."""
    out, jump = [], 0.0
    for line in lines:
        if out:
            jump = max(jump, math.dist(xy(*out[-1][:2]), xy(*line[0][:2])))
            if out[-1][:2] == line[0][:2]:
                line = line[1:]
        out += [tuple(p[:2]) for p in line]
    return out, jump


def representative(runs: list[dict], members: list[int], path: set) -> list | None:
    """The line of the member run most like the path (Jaccard of cells),
    among those whose pieces join with no jump over MAX_JUMP_M."""
    best, best_score = None, -1.0
    for i in members:
        line, jump = join(runs[i]["lines"])
        if jump > MAX_JUMP_M or len(line) < 2:
            continue
        cells = set(runs[i]["cells"])
        score = len(cells & path) / len(cells | path)
        if score > best_score:
            best, best_score = line, score
    return best


# The decision


def judge(
    runs: list[dict],
    old: dict[int, set],
    old_all: set,
    others: dict[str, set],
    osm: list[dict],
) -> dict:
    """The main variant of one feed direction, its numbers and its status.

    runs: [{"cells": [...], "lines": [...]}] of this direction.
    old: {direction_id: cells} of the branch's 2021 shapes, already dilated
    by NEAR_CELLS, and old_all their union. others: {branch: dilated cells}
    of the other branches of the number. osm: [{"id", "name", "edited",
    "cells"}] of the OSM routes of the number, dilated by OSM_NEAR_CELLS."""
    sets = [set(r["cells"]) for r in runs]
    variants = group(sets)
    main = variants[0]
    path, members = main["path"], main["runs"]
    seqs = [runs[i]["cells"] for i in members]
    direction = max(old, key=lambda d: (len(path & old[d]), -d))

    stretches = []
    for comp in components(path - old[direction]):
        km = run_km(seqs, comp)
        if len(comp) < MIN_STRETCH_CELLS or km < MIN_STRETCH_KM:
            continue
        other = max(others, key=lambda b: share_in(comp, others[b]), default=None)
        other_share = share_in(comp, others[other]) if other else 0.0
        on_old = share_in(comp, old_all)
        stretches.append(
            {
                "km": round(km, 2),
                "cells": comp,
                "other_branch": other if other_share >= OTHER_SHARE else None,
                "on_other_direction": round(on_old, 2),
                "new": other_share < OTHER_SHARE and on_old < 0.5,
            }
        )
    new_cells = set().union(*(s["cells"] for s in stretches if s["new"]))
    new_km = sum(s["km"] for s in stretches if s["new"])

    result = {
        "direction_id": direction,
        "runs": len(runs),
        "variant_runs": len(members),
        "variant_share": round(len(members) / len(runs), 2),
        "variants": len(variants),
        "km": round(run_km(seqs, path), 1),
        "new_km": round(new_km, 2),
        "other_branch_km": round(
            sum(s["km"] for s in stretches if s["other_branch"]), 2
        ),
        "other_branches": sorted(
            {s["other_branch"] for s in stretches if s["other_branch"]}
        ),
        "new_stretches": [
            [
                lonlat((x + 0.5) * CELL_M, (y + 0.5) * CELL_M)
                for x, y in sorted(s["cells"])
            ]
            for s in stretches
            if s["new"]
        ],
        "line": representative(runs, members, path),
    }

    if osm:
        route = max(osm, key=lambda o: share_in(path, o["cells"]))
        result |= {
            "osm_id": route["id"],
            "osm_name": route["name"],
            "osm_edited": route["edited"],
            "osm_path": round(share_in(path, route["cells"]), 2),
            "osm_new": round(share_in(new_cells, route["cells"]), 2)
            if new_cells
            else None,
        }

    if len(members) < MAIN_RUNS or len(members) < MAIN_SHARE * len(runs):
        result["status"] = "no_main_variant"
    elif new_km < NEW_KM:
        result["status"] = "no_new_streets"
    elif result["line"] is None:
        result["status"] = "no_clean_run"
    elif not osm:
        result |= {"status": "candidate", "source": "traces"}
    elif result["osm_new"] >= OSM_SHARE:
        result |= {"status": "candidate", "source": "traces_osm"}
    else:
        result["status"] = "osm_disagrees"
    return result


def note(r: dict) -> str:
    text = (
        f"{r['variant_runs']} of {r['runs']} runs ({r['variant_share']:.0%}), "
        f"{r['new_km']} km of new streets"
    )
    if r.get("osm_id"):
        new = "" if r["osm_new"] is None else f", {r['osm_new']:.0%} of the new streets"
        text += f"; OSM {r['osm_id']} (edited {r['osm_edited']}){new}"
    return text


# Inputs


def number(branch: str) -> int:
    return int(re.match(r"\d+", branch).group())


def natural(branch: str) -> tuple:
    m = re.match(r"(\d+)(.*)", branch)
    return (int(m.group(1)), m.group(2))


def gtfs_shapes(zip_path: Path, numbers: set[int]) -> dict[tuple[str, int], list[list]]:
    """{(branch, direction_id): its 2021 shapes as (lon, lat) lines} of these
    line numbers, from the GTFS file and not the database: in the database
    the trips of some branches already point to their 2026 path."""

    def rows(z, name):
        return csv.DictReader(io.TextIOWrapper(z.open(name), "utf-8-sig"))

    with zipfile.ZipFile(zip_path) as z:
        names = {
            r["route_id"]: r["route_short_name"]
            for r in rows(z, "routes.txt")
            if re.match(r"\d+", r["route_short_name"])
            and number(r["route_short_name"]) in numbers
        }
        by_shape = {}
        for r in rows(z, "trips.txt"):
            if r["route_id"] in names:
                by_shape.setdefault(r["shape_id"], set()).add(
                    (names[r["route_id"]], int(r["direction_id"]))
                )
        points = {}
        for r in rows(z, "shapes.txt"):
            if r["shape_id"] in by_shape:
                points.setdefault(r["shape_id"], []).append(
                    (
                        int(r["shape_pt_sequence"]),
                        float(r["shape_pt_lon"]),
                        float(r["shape_pt_lat"]),
                    )
                )
    out = {}
    for shape_id, pts in points.items():
        line = [(lon, lat) for _, lon, lat in sorted(pts)]
        for key in by_shape[shape_id]:
            out.setdefault(key, []).append(line)
    return out


def gtfs_cells(zip_path: Path, numbers: set[int]) -> dict[tuple[str, int], set]:
    """{(branch, direction_id): cells of all its 2021 shapes}."""
    return {
        k: set(cells_seq(lines)) for k, lines in gtfs_shapes(zip_path, numbers).items()
    }


def osm_routes(path: Path, numbers: set[int]) -> dict[int, list[dict]]:
    """{line number: OSM bus routes of it, its cells not yet dilated} of
    these numbers, without the municipal lines of the province (their
    numbers repeat the national ones)."""
    out = {}
    for o in json.loads(path.read_text()):
        m = re.match(r"L[ií]nea (\d+)\b", o["name"])
        if (
            not m
            or int(m.group(1)) not in numbers
            or o["network"].startswith("Municipal")
            or o["network"] == "Partido de La Plata"
        ):
            continue
        out.setdefault(int(m.group(1)), []).append(
            {
                "id": o["id"],
                "name": o["name"],
                "edited": o["timestamp"],
                "cells": set(cells_seq(o["lines"])),
            }
        )
    return out


def match(client, lons, lats, times) -> tuple[list, list]:
    """OSRM's street lines for one run (in chunks of 100 points, overlapping
    by one) and its confidence for each."""
    lines, confidences = [], []
    for i in range(0, len(times), 99):
        part = slice(i, i + 100)
        if len(times[part]) < 3:
            continue
        coords = ";".join(
            f"{a:.6f},{b:.6f}" for a, b in zip(lons[part], lats[part], strict=True)
        )
        for attempt in range(3):
            try:
                answer = client.get(
                    f"{OSRM}/match/v1/driving/{coords}",
                    params={
                        "timestamps": ";".join(str(int(t)) for t in times[part]),
                        "radiuses": ";".join([str(RADIUS_M)] * len(times[part])),
                        "geometries": "geojson",
                        "overview": "full",
                        "gaps": "split",
                        "tidy": "true",
                    },
                ).json()
                break
            except Exception:  # OSRM sometimes drops a connection under load
                if attempt == 2:
                    raise
        if answer.get("code") != "Ok":
            continue
        for m in answer["matchings"]:
            lines.append(
                [[round(x, 6), round(y, 6)] for x, y in m["geometry"]["coordinates"]]
            )
            confidences.append(m["confidence"])
    return lines, confidences


def matched_runs(
    duck, pool, client, pos: str, branch: str, route_ids: list[str], cache: Path
) -> dict:
    """{feed direction: [{"lines", "confidences"}]} of the branch, from the
    cache or from the positions and OSRM."""
    file = cache / f"{branch}.json.gz"
    if file.exists():
        return json.loads(gzip.decompress(file.read_bytes()))
    rows = duck.execute(
        f"""
        WITH p AS (SELECT DISTINCT vehicle_id, trip_id, day, ts, lon, lat, direction_id
                   FROM read_parquet('{pos}/*/*.parquet', hive_partitioning = true)
                   WHERE route_id IN (SELECT unnest(?)) AND trip_id IS NOT NULL
                     AND direction_id IS NOT NULL),
        q AS (SELECT *, (ts - lag(ts) OVER (PARTITION BY vehicle_id, trip_id, day ORDER BY ts)
                         > {GAP_S})::int AS cut FROM p),
        g AS (SELECT *, sum(cut) OVER (PARTITION BY vehicle_id, trip_id, day ORDER BY ts) AS part
              FROM q),
        r AS (SELECT vehicle_id, trip_id, day, coalesce(part, 0) AS part, any_value(direction_id) AS d,
                     list(ts ORDER BY ts) AS ts, list(lon ORDER BY ts) AS lon,
                     list(lat ORDER BY ts) AS lat
              FROM g GROUP BY ALL HAVING count(*) >= {MIN_POINTS})
        SELECT d, ts, lon, lat FROM r
        QUALIFY row_number() OVER (PARTITION BY d ORDER BY hash(trip_id, day, part)) <= {MAX_RUNS}
        """,
        [route_ids],
    ).fetchall()
    matched = pool.map(lambda r: match(client, r[2], r[3], r[1]), rows)
    out = {}
    for (d, *_), (lines, confidences) in zip(rows, matched, strict=True):
        if lines:
            out.setdefault(str(d), []).append(
                {"lines": lines, "confidences": confidences}
            )
    cache.mkdir(parents=True, exist_ok=True)
    file.write_bytes(gzip.compress(json.dumps(out).encode()))
    return out


def feature(branch: str, r: dict, checked_on: str, current: dict) -> dict:
    line = r.pop("line") or []
    source = r.pop("source", None)
    stretches = r.pop("new_stretches")
    return {
        "type": "Feature",
        "geometry": {
            "type": "GeometryCollection",
            "geometries": [
                {
                    "type": "LineString",
                    "coordinates": [[round(x, 6), round(y, 6)] for x, y in line],
                },
                {
                    "type": "MultiPoint",
                    "coordinates": [
                        [round(x, 5), round(y, 5)] for s in stretches for x, y in s
                    ],
                },
            ],
        },
        "properties": {
            "route_short_name": branch,
            "direction_id": r["direction_id"],
            "source": source,
            "confidence": None
            if source is None
            else ("strong" if source == "traces_osm" else "likely"),
            "checked_on": checked_on,
            "note": note(r),
            # The source route_paths.geojson already has for it, if any
            "in_route_paths": current.get((branch, r["direction_id"])),
            **r,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "branches", nargs="*", help="default: all the branches up to --upto"
    )
    parser.add_argument("--upto", type=int, default=200, help="highest line number")
    parser.add_argument("--pos", type=Path, default=ANALYSIS / "pos")
    parser.add_argument("--branch-map", type=Path, default=ANALYSIS / "branch_map.json")
    parser.add_argument("--gtfs", type=Path, default=ROOT / "data" / "gtfs.zip")
    parser.add_argument("--osm", type=Path, default=ANALYSIS / "osm_bus_routes.json")
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()

    import duckdb
    import httpx2

    from notibondi.route_paths import load_route_paths

    current = {
        (p.route_short_name, p.direction_id): p.source for p in load_route_paths()
    }
    branch_map = json.loads(args.branch_map.read_text())
    branches = args.branches or sorted(
        {b for b in branch_map.values() if number(b) <= args.upto}, key=natural
    )
    print(f"{len(branches)} branches; reading the 2021 shapes", flush=True)
    numbers = {number(b) for b in branches}
    old = gtfs_cells(args.gtfs, numbers)
    osm = osm_routes(args.osm, numbers)
    checked_on = date.today().isoformat()

    features, status = [], {}
    duck = duckdb.connect(config={"memory_limit": "1GB"})
    with httpx2.Client(timeout=60) as client, ThreadPoolExecutor(6) as pool:
        near_number = None
        for branch in branches:
            # Dilated cells take a lot of memory: those of one number at a time
            if near_number != number(branch):
                near_number = number(branch)
                near = {
                    k: dilate(c, NEAR_CELLS)
                    for k, c in old.items()
                    if number(k[0]) == near_number
                }
                near_osm = [
                    o | {"cells": dilate(o["cells"], OSM_NEAR_CELLS)}
                    for o in osm.get(near_number, [])
                ]
            mine = {d: c for (b, d), c in near.items() if b == branch}
            if not mine:
                print(f"{branch}: not in the 2021 GTFS", flush=True)
                continue
            others = {}
            for (b, _), c in near.items():
                if b != branch:
                    others.setdefault(b, set()).update(c)
            route_ids = [r for r, b in branch_map.items() if b == branch]
            dirs = matched_runs(
                duck, pool, client, str(args.pos), branch, route_ids, args.cache
            )
            results = []
            for runs in dirs.values():
                for run in runs:
                    run["cells"] = cells_seq(run["lines"])
                runs = [r for r in runs if r["cells"]]
                if runs:
                    results.append(
                        judge(
                            runs,
                            mine,
                            set().union(*mine.values()),
                            others,
                            near_osm,
                        )
                    )
            # Two feed directions that look like the same 2021 one: don't guess
            if len({r["direction_id"] for r in results}) < len(results):
                for r in results:
                    if r["status"] == "candidate":
                        r["status"] = "direction_unclear"
                        r.pop("source")
            for r in sorted(results, key=lambda r: r["direction_id"]):
                status[(branch, r["direction_id"])] = r["status"]
                print(
                    f"{branch}/{r['direction_id']}: {r['status']}"
                    + (f" ({r['source']})" if r.get("source") else "")
                    + f"; {note(r)}"
                    + (
                        f"; also {r['other_branch_km']} km of {','.join(r['other_branches'])}"
                        if r["other_branches"]
                        else ""
                    ),
                    flush=True,
                )
                features.append(feature(branch, r, checked_on, current))

    args.out.write_text(
        '{"type": "FeatureCollection", "features": [\n'
        + ",\n".join(json.dumps(f, ensure_ascii=False) for f in features)
        + "\n]}\n"
    )
    counts = Counter(status.values())
    print(f"\n{args.out}: " + ", ".join(f"{n} {s}" for s, n in counts.most_common()))
    candidates = {b for (b, _), s in status.items() if s == "candidate"}
    seen = {b for b, _ in status}
    for branch in KNOWN_NEW:
        if branch in seen:
            print(
                f"known new path {branch}: {'ok' if branch in candidates else 'MISSING'}"
            )
    for branch in KNOWN_NOT:
        if branch in seen:
            print(
                f"known not new {branch}: {'WRONGLY A CANDIDATE' if branch in candidates else 'ok'}"
            )


if __name__ == "__main__":
    sys.exit(main())
