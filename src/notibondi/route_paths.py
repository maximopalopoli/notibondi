"""route_paths.geojson: the paths of 2026 that win over the GTFS's ones.

The GTFS is from 2021 and some branches changed streets since then. Each
Feature of the file is the path of one branch in one direction: a
LineString with route_short_name, direction_id, source, confidence,
checked_on and note. Only the branches that changed are there; the rest
keep the GTFS's path. Every row is checked by a person before it goes in
(see ROADMAP, "recorridos de 2026").

At import time each path goes into shapes with its own shape_id
(rp_<branch>_<direction>) and every trip of that branch and direction
points to it, so on_path, route_geojson and the planner use it without
knowing. The GTFS's own shape stays in the table, unused: no shape_id is
shared between routes (0 of 2143 in the 2021 feed, measured 2026-12-18),
but a branch and direction can have two (49 of them: 109A, 126A...), and
the new path replaces both.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Connection, text

# Next to route_overrides.csv, inside the package, so the Docker image has it
ROUTE_PATHS_PATH = Path(__file__).parent / "route_paths.geojson"

SOURCES = {"ide_2026", "traces_osm", "traces"}
PROPERTIES = {
    "route_short_name",
    "direction_id",
    "source",
    "confidence",
    "checked_on",
    "note",
}


@dataclass(frozen=True)
class RoutePath:
    route_short_name: str
    direction_id: int
    source: str
    coordinates: list[tuple[float, float]]  # (lon, lat), like GeoJSON

    @property
    def shape_id(self) -> str:
        return f"rp_{self.route_short_name}_{self.direction_id}"


def load_route_paths(path: Path = ROUTE_PATHS_PATH) -> list[RoutePath]:
    """The paths in the file, checked for shape but not against the GTFS
    (apply_route_paths does that, with the database at hand)."""
    data = json.loads(path.read_text())
    if data.get("type") != "FeatureCollection":
        raise ValueError(f"{path.name}: not a FeatureCollection")

    result = []
    seen = set()
    for number, feature in enumerate(data["features"], start=1):
        where = f"{path.name}, feature {number}"
        props = feature.get("properties") or {}
        if missing := PROPERTIES - props.keys():
            raise ValueError(f"{where}: missing {', '.join(sorted(missing))}")

        name = str(props["route_short_name"]).strip()
        direction = props["direction_id"]
        where = f"{path.name}, {name} direction {direction}"
        if direction not in (0, 1):
            raise ValueError(f"{where}: direction_id must be 0 or 1")
        if props["source"] not in SOURCES:
            raise ValueError(
                f"{where}: source {props['source']!r} is not one of {sorted(SOURCES)}"
            )
        if (name, direction) in seen:
            raise ValueError(f"{where}: this branch and direction is there twice")
        seen.add((name, direction))

        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates") or []
        if geometry.get("type") != "LineString" or len(coordinates) < 2:
            raise ValueError(f"{where}: the geometry must be a LineString of 2+ points")

        result.append(
            RoutePath(
                route_short_name=name,
                direction_id=direction,
                source=props["source"],
                coordinates=[(float(lon), float(lat)) for lon, lat, *_ in coordinates],
            )
        )
    return result


def apply_route_paths(conn: Connection, paths: list[RoutePath]) -> None:
    """Put each path in shapes and point its branch's trips to it. Fails,
    so the whole import rolls back, if a branch or direction isn't in the
    GTFS or the name is more than one route (RTr1 is three)."""
    for path in paths:
        where = f"route_paths: {path.route_short_name} direction {path.direction_id}"
        route_ids = (
            conn.execute(
                text("SELECT route_id FROM routes WHERE route_short_name = :name"),
                {"name": path.route_short_name},
            )
            .scalars()
            .all()
        )
        if not route_ids:
            raise ValueError(f"{where}: no route with that name in the GTFS")
        if len(route_ids) > 1:
            raise ValueError(
                f"{where}: the GTFS has {len(route_ids)} routes with that name "
                f"({', '.join(sorted(route_ids))}): can't tell which one"
            )

        conn.execute(
            text("""
                INSERT INTO shapes (shape_id, shape_pt_sequence, geom)
                SELECT :shape_id, p.i, ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326)
                FROM unnest(CAST(:lons AS float8[]), CAST(:lats AS float8[]))
                    WITH ORDINALITY AS p(lon, lat, i)
            """),
            {
                "shape_id": path.shape_id,
                "lons": [lon for lon, _ in path.coordinates],
                "lats": [lat for _, lat in path.coordinates],
            },
        )
        updated = conn.execute(
            text("""
                UPDATE trips SET shape_id = :shape_id
                WHERE route_id = :route_id AND direction_id = :direction_id
            """),
            {
                "shape_id": path.shape_id,
                "route_id": route_ids[0],
                "direction_id": path.direction_id,
            },
        ).rowcount
        if updated == 0:
            raise ValueError(f"{where}: the route has no trips in that direction")
