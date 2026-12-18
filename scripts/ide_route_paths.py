"""Write the 2026 paths of the IDE's one-line layers into
src/notibondi/route_paths.geojson, with source=ide_2026.

    uv run python scripts/ide_route_paths.py

Needs the GTFS imported (`make import`): each path is turned to run the way
its GTFS direction does, from its first stop to its last.

The IDE (ide.transporte.gob.ar, Ministerio de Transporte) has, besides the
general layers of 2021, one layer per line for a few lines, drawn in 2026.
They are downloaded by hand into data/ide/ (not in git), from its WFS:
https://ide.transporte.gob.ar/geoserver/wfs?service=WFS&version=2.0.0
&request=GetFeature&outputFormat=application/json&typeNames=observ:<layer>
(the certificate chain is incomplete, so a browser does it better than
curl). FILES says which file has which layer.

The IDE's letters are not always the GTFS's: MAPPING pairs them by hand,
checked on 2026-12-18 by how much of each line lies within 40 m of the
other and by where they start and end. SKIPPED lists the rest and why.
Features of other sources in route_paths.geojson are kept; one of
ide_2026 replaces one of another source for the same branch and direction.
"""

import itertools
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
IDE_DIR = ROOT / "data" / "ide"
OUT = ROOT / "src" / "notibondi" / "route_paths.geojson"
CHECKED_ON = "2026-12-18"

# Line number -> (file in data/ide/, the layer inside it or None, its name)
FILES = {
    "28": ("3.json", None, "observ:_28"),
    "29": ("4.json", None, "observ:linea29"),
    "91": ("5.json", None, "observ:linea91"),
    "32": ("ide_lineas_2026.json", "linea32.view", "observ:linea32"),
    "46": ("ide_lineas_2026.json", "linea46.view", "observ:linea46"),
    "71": ("ide_lineas_2026.json", "linea71.view", "observ:linea71"),
    "114": ("ide_lineas_2026.json", "linea114.view", "observ:linea114"),
    "128": ("ide_lineas_2026.json", "linea_128.view", "observ:linea_128"),
    "133": ("ide_lineas_2026.json", "linea133.view", "observ:linea133"),
    "148": ("ide_lineas_2026.json", "linea_148.view", "observ:linea_148"),
    "158": ("ide_lineas_2026.json", "linea_158.view", "observ:linea_158"),
}

# (number, IDE branch) -> (GTFS branch, confidence, note). Both directions
# of the IDE branch go to the GTFS branch: IDA and VUELTA don't say which
# GTFS direction (71A's IDA leaves from Once, 71B's from Villa Adelina), so
# the direction is the one each line shares the most streets with
# (DIRECTIONS) and the script turns the line to match its stops.
MAPPING = {
    ("28", "A"): ("28A", "strong", ""),
    ("28", "B"): ("28B", "strong", ""),
    ("28", "D"): ("28D", "strong", ""),
    ("28", "E"): ("28E", "strong", ""),
    ("28", "F"): ("28G", "likely", "IDE letter F: Pompeya - La Salada, the GTFS 28G"),
    ("28", "H"): ("28I", "likely", "IDE letter H: La Noria - Rivadavia, the GTFS 28I"),
    ("28", "J"): ("28L", "likely", "IDE letter J: Retiro - Liniers, the GTFS 28L"),
    ("29", "A"): ("29A", "strong", ""),
    ("29", "C"): ("29C", "strong", ""),
    ("32", "A"): ("32A", "strong", ""),
    ("46", "A"): ("46A", "strong", ""),
    ("46", "B"): ("46B", "strong", ""),
    ("71", "A"): ("71A", "strong", ""),
    ("71", "B"): ("71B", "strong", ""),
    ("71", "C"): ("71C", "strong", ""),
    ("91", "A"): ("91A", "strong", ""),
    ("91", "C"): ("91F", "likely", "IDE letter C: ends like the GTFS 91F"),
    ("114", "A"): ("114A", "strong", ""),
    ("114", "B"): ("114B", "strong", ""),
    ("133", "A"): (
        "133B",
        "strong",
        "letters swapped since 2021: IDE A is the GTFS 133B",
    ),
    ("133", "B"): (
        "133A",
        "strong",
        "letters swapped since 2021: IDE B is the GTFS 133A",
    ),
    ("148", "B"): ("148B", "strong", ""),
    ("148", "D"): ("148D", "strong", ""),
    ("158", "A"): ("158A", "strong", "goes on ~800 m past the 2021 end at Pompeya"),
}

# (number, IDE branch, IDE direction) -> GTFS direction_id
DIRECTIONS = {
    **{("28", b, "IDA"): 0 for b in "ABFJ"},
    **{("28", b, "VUELTA"): 1 for b in "ABF"},
    ("28", "J", "VUELTA"): 0,
    ("28", "J", "IDA"): 1,
    **{("28", b, "IDA"): 1 for b in "DEH"},
    **{("28", b, "VUELTA"): 0 for b in "DEH"},
    **{("29", b, "IDA"): 0 for b in "AC"},
    **{("29", b, "REGRESO"): 1 for b in "AC"},
    **{(n, b, "IDA"): 0 for n, b in [("32", "A"), ("46", "A"), ("46", "B")]},
    **{(n, b, "VUELTA"): 1 for n, b in [("32", "A"), ("46", "A"), ("46", "B")]},
    **{("71", b, "IDA"): 0 for b in "ABC"},
    **{("71", b, "VUELTA"): 1 for b in "ABC"},
    **{("91", b, "IDA"): 0 for b in "AC"},
    **{("91", b, "VUELTA"): 1 for b in "AC"},
    **{("114", b, "IDA"): 0 for b in "AB"},
    **{("114", b, "VUELTA"): 1 for b in "AB"},
    **{("133", b, "IDA"): 0 for b in "AB"},
    **{("133", b, "VUELTA"): 1 for b in "AB"},
    **{("148", b, "IDA"): 0 for b in "BD"},
    **{("148", b, "VUELTA"): 1 for b in "BD"},
    ("158", "A", "IDA"): 0,
    ("158", "A", "VUELTA"): 1,
}

# IDE branches left out, and why. Those not in the GTFS wait for the stops
# (ROADMAP, item 5); the doubtful ones for the review (item 4).
SKIPPED = {
    (
        "28",
        "C",
    ): "doubtful: today's 28C buses use streets this layer doesn't have (item 4)",
    ("28", "G"): "doubtful: Retiro - La Noria in 42 km, no GTFS branch like it",
    (
        "28",
        "I",
    ): "doubtful: La Noria - Ciudad Universitaria, could be the GTFS 28H or 28J",
    ("29", "B"): (
        "doubtful: drawn 10 km, Plaza Italia - Parque Sarmiento, but in December 2026"
        " the 29B buses still went to La Boca: 12 % of them off this path, 2 % off 2021's"
    ),
    ("32", "B"): "not in the GTFS",
    ("32", "C"): "not in the GTFS",
    ("46", "C"): "doubtful: other ends than the GTFS 46C (26 % of streets shared)",
    ("46", "D"): "not in the GTFS",
    ("71", "B CHA"): "not in the GTFS",
    ("71", "B URQ"): "not in the GTFS",
    (
        "91",
        "B",
    ): "doubtful: ends at Pompeya like the GTFS 91C, but shares few streets with it",
    ("114", "C AEROPARQUE"): "not in the GTFS (the GTFS 114C goes to Roca y Saladillo)",
    ("128", "A"): "same as 2021 (95-100 % of streets shared)",
    ("128", "B"): "not in the GTFS",
    ("133", "B FRACCIONADO"): "not in the GTFS",
    ("148", "A"): "same as 2021 (97-99 %)",
    ("148", "G"): "same as 2021 (100 %)",
    ("148", "H"): "same as 2021 (100 %)",
    ("148", "I"): "same as 2021 (100 %)",
}

LABEL = re.compile(r"^(?:\d+\s+)?(.+?)\s+(IDA|VUELTA|REGRESO)$")


def branch_and_direction(props: dict) -> tuple[str, str]:
    """The IDE branch and direction of a feature. The layers name them in
    two ways: recorrido + sentido, or a label like "32 A IDA" or "A IDA"."""
    if props.get("recorrido"):
        return props["recorrido"].strip(), props["sentido"].strip()
    label = (props.get("Name") or props.get("name") or "").strip()
    match = LABEL.match(label)
    if not match:
        raise ValueError(f"can't read the branch and direction of {label!r}")
    return match.group(1), match.group(2)


def metres(a, b) -> float:
    """Distance between two (lon, lat), flat: fine for a few km in Buenos Aires."""
    x = (b[0] - a[0]) * 111_320 * math.cos(math.radians((a[1] + b[1]) / 2))
    y = (b[1] - a[1]) * 110_574
    return math.hypot(x, y)


def join(parts: list[list]) -> list:
    """One line from pieces that touch but come in any order (the 91 comes
    in ~500 two-point pieces). The pieces are a path with two loose ends,
    which may cross itself: walk it using each piece once (Hierholzer)."""
    if len(parts) == 1:
        return parts[0]

    def key(c):
        return (round(c[0], 5), round(c[1], 5))  # ~1 m

    point, neighbours, count = {}, {}, 0
    for part in parts:
        for a, b in itertools.pairwise(part):
            ka, kb = key(a), key(b)
            if ka == kb:
                continue
            point.setdefault(ka, a)
            point.setdefault(kb, b)
            neighbours.setdefault(ka, []).append((kb, count))
            neighbours.setdefault(kb, []).append((ka, count))
            count += 1

    odd = sorted(k for k, n in neighbours.items() if len(n) % 2)
    if len(odd) not in (0, 2):
        raise ValueError(f"the pieces aren't one line: {len(odd)} loose ends")
    start = odd[0] if odd else min(neighbours)

    used, stack, walk = set(), [start], []
    while stack:
        here = stack[-1]
        while neighbours[here] and neighbours[here][-1][1] in used:
            neighbours[here].pop()
        if neighbours[here]:
            there, edge = neighbours[here].pop()
            used.add(edge)
            stack.append(there)
        else:
            walk.append(stack.pop())
    if len(used) != count:
        raise ValueError("the pieces aren't one line: some don't touch the rest")
    return [point[k] for k in reversed(walk)]


def orient(line: list, first_stop, last_stop) -> list:
    """The line turned, if needed, to go from the first stop to the last.
    Fails if neither way is clearly closer: then the mapping is wrong."""
    forward = metres(line[0], first_stop) + metres(line[-1], last_stop)
    backward = metres(line[-1], first_stop) + metres(line[0], last_stop)
    if min(forward, backward) * 2 > max(forward, backward):
        raise ValueError(
            f"can't tell which way it runs ({forward:.0f} m one way, "
            f"{backward:.0f} m the other)"
        )
    return line if forward < backward else line[::-1]


def read_layer(number: str) -> list[dict]:
    file, layer, _ = FILES[number]
    data = json.loads((IDE_DIR / file).read_text())
    return (data[layer] if layer else data)["features"]


def ide_features() -> list[dict]:
    """The GeoJSON features for route_paths.geojson, one per mapped IDE
    branch and direction."""
    from sqlalchemy import text

    from notibondi.db import get_engine

    with get_engine().connect() as conn:
        # The first and last stop of each branch and direction, as (lon, lat)
        stops = {
            (row.route_short_name, row.direction_id): (
                (row.lons[0], row.lats[0]),
                (row.lons[-1], row.lats[-1]),
            )
            for row in conn.execute(
                text("""
                    SELECT r.route_short_name, rs.direction_id,
                        array_agg(ST_X(s.geom::geometry) ORDER BY rs.stop_sequence) AS lons,
                        array_agg(ST_Y(s.geom::geometry) ORDER BY rs.stop_sequence) AS lats
                    FROM route_stops rs
                    JOIN routes r USING (route_id)
                    JOIN stops s USING (stop_id)
                    GROUP BY 1, 2
                """)
            )
        }

    features, seen = [], set()
    for number, (_, _, layer_name) in FILES.items():
        for feature in read_layer(number):
            branch, direction = branch_and_direction(feature["properties"])
            if (number, branch) in SKIPPED:
                continue
            if (number, branch) not in MAPPING:
                raise ValueError(
                    f"{layer_name}: branch {branch!r} is new, map it or skip it"
                )
            gtfs_branch, confidence, note = MAPPING[(number, branch)]
            direction_id = DIRECTIONS[(number, branch, direction)]
            if (gtfs_branch, direction_id) in seen:
                raise ValueError(f"{gtfs_branch} direction {direction_id} twice")
            seen.add((gtfs_branch, direction_id))

            geometry = feature["geometry"]
            parts = geometry["coordinates"]
            if geometry["type"] == "LineString":
                parts = [parts]
            parts = [[(c[0], c[1]) for c in part] for part in parts if len(part) > 1]
            where = f"{layer_name} {branch} {direction} -> {gtfs_branch}/{direction_id}"
            try:
                line = orient(join(parts), *stops[(gtfs_branch, direction_id)])
            except (KeyError, ValueError) as error:
                raise ValueError(f"{where}: {error!r}") from error

            label = f"{layer_name}, {branch} {direction}"
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[round(x, 6), round(y, 6)] for x, y in line],
                    },
                    "properties": {
                        "route_short_name": gtfs_branch,
                        "direction_id": direction_id,
                        "source": "ide_2026",
                        "confidence": confidence,
                        "checked_on": CHECKED_ON,
                        "note": f"{label}; {note}" if note else label,
                    },
                }
            )
    return features


def merge(old: list[dict], ide: list[dict]) -> list[dict]:
    """The features of other sources kept, the IDE ones replaced. One of
    ide_2026 wins over another source for the same branch and direction."""

    def key(f):
        return (f["properties"]["route_short_name"], f["properties"]["direction_id"])

    covered = {key(f) for f in ide}
    kept = [
        f
        for f in old
        if f["properties"]["source"] != "ide_2026" and key(f) not in covered
    ]
    return sorted(kept + ide, key=key)


def dumps(features: list[dict]) -> str:
    """The FeatureCollection with one feature per line, so a git diff shows
    which branch changed and not one line of half a megabyte."""
    lines = ",\n".join(json.dumps(f, ensure_ascii=False) for f in features)
    return '{"type": "FeatureCollection", "features": [\n' + lines + "\n]}\n"


def main() -> None:
    ide = ide_features()
    old = json.loads(OUT.read_text())["features"]
    features = merge(old, ide)
    OUT.write_text(dumps(features))
    print(
        f"{len(ide)} IDE paths, {len(features) - len(ide)} of other sources, in {OUT.name}"
    )
    print("Left out:", file=sys.stderr)
    for (number, branch), why in SKIPPED.items():
        print(f"  {number} {branch}: {why}", file=sys.stderr)


if __name__ == "__main__":
    main()
