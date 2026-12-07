import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby

from pydantic import BaseModel
from sqlalchemy import Connection, text

from notibondi.schedules import (
    BUENOS_AIRES,
    DAY_SECONDS,
    MAX_SERVICE_SECONDS,
    from_gtfs_time,
    service_for,
    to_gtfs_time,
)

# search_routes puts the line name inside a regex, so only letters and digits
LINE_NAME_PATTERN = "^[0-9A-Za-z]{1,10}$"
LINE_NAME = re.compile(LINE_NAME_PATTERN)


class Route(BaseModel):
    route_id: str
    route_short_name: str
    route_desc: str


class RouteStop(BaseModel):
    stop_id: str
    stop_name: str
    lat: float
    lon: float


class Direction(BaseModel):
    direction_id: int
    trip_headsign: str
    shape_id: str
    stops: list[RouteStop]


def search_routes(conn: Connection, q: str) -> list[Route]:
    rows = conn.execute(
        text(
            """
            SELECT route_id, route_short_name, route_desc
            FROM routes
            WHERE route_short_name ~* :pattern
            ORDER BY route_short_name
        """
        ),
        # The endpoint only lets letters and digits in, so q can't add regex
        # syntax. [^0-9] stops "15" from matching 152A.
        {"pattern": f"^{q}([^0-9]|$)"},
    )
    return [Route(**row._mapping) for row in rows]


def route_headsigns(
    conn: Connection, route_ids: list[str]
) -> dict[str, list[tuple[int, str]]]:
    """Each route's directions and where they go: {"1001": [(0, "a Olivos"),
    (1, "a La Boca")]}, so a line can be saved as a favorite one way."""
    rows = conn.execute(
        text("""
            SELECT DISTINCT ON (rs.route_id, rs.direction_id)
                rs.route_id, rs.direction_id, t.trip_headsign
            FROM route_stops rs
            JOIN trips t ON t.trip_id = rs.trip_id
            WHERE rs.route_id = ANY(CAST(:ids AS text[]))
            ORDER BY rs.route_id, rs.direction_id
        """),
        {"ids": route_ids},
    )
    result: dict[str, list[tuple[int, str]]] = {}
    for route_id, direction_id, headsign in rows:
        result.setdefault(route_id, []).append((direction_id, headsign))
    return result


def line_groups(conn: Connection) -> list[tuple[str, list[str]]]:
    """The line numbers by hundreds, for the "Seleccioná la línea" list:
    ("1 a 99", ["1", "2", …]), ("100 a 199", […]), …, and ("Otras", [names
    without a number, like AZUL1]). A number stands for all its branches."""
    names = conn.execute(text("SELECT DISTINCT route_short_name FROM routes")).scalars()
    numbers: set[int] = set()
    others: set[str] = set()
    for name in names:
        number = re.match(r"\d+", name)
        if number:
            numbers.add(int(number[0]))
        # The search only takes letters and digits: R333/9 can't be asked for
        elif LINE_NAME.fullmatch(name):
            others.add(name)

    groups = []
    for hundred, group in groupby(sorted(numbers), key=lambda n: n // 100):
        start = hundred * 100
        label = f"{max(start, 1)} a {start + 99}"
        groups.append((label, [str(n) for n in group]))
    if others:
        groups.append(("Otras", sorted(others)))
    return groups


def route_directions(conn: Connection, route_id: str) -> list[Direction]:
    rows = conn.execute(
        text("""
        SELECT rs.direction_id, t.trip_headsign, t.shape_id,
            s.stop_id, s.stop_name, ST_Y(s.geom::geometry) AS lat, ST_X(s.geom::geometry) AS lon
        FROM route_stops rs
        JOIN trips t ON t.trip_id = rs.trip_id
        JOIN stops s ON s.stop_id = rs.stop_id
        WHERE rs.route_id = :route_id
        ORDER BY rs.direction_id, rs.stop_sequence
    """),
        {"route_id": route_id},
    )

    directions = []
    for direction_id, group in groupby(rows, key=lambda r: r.direction_id):
        group = list(group)
        first = group[0]

        directions.append(
            Direction(
                direction_id=direction_id,
                trip_headsign=first.trip_headsign,
                shape_id=first.shape_id,
                stops=[
                    RouteStop(
                        stop_id=r.stop_id, stop_name=r.stop_name, lat=r.lat, lon=r.lon
                    )
                    for r in group
                ],
            )
        )
    return directions


# A bus farther than this from its line's path is not on its way: at the
# depot, on a detour, or of another branch on other streets (its number's
# when the feed doesn't say the branch). On the path, the GPS puts the bus
# within 30 m (median 5 m, measured on 2026-12-07); 100 m is about a block
ON_PATH_M = 100


def on_path(
    conn: Connection, features: list[dict], shape_ids: list[str], max_m: int = ON_PATH_M
) -> list[dict]:
    """The buses (GeoJSON points) within max_m of any of these paths. All
    of them if none of the paths is in shapes.txt: no path, no guess."""
    if not features:
        return features
    rows = conn.execute(
        text("""
            WITH paths AS (
                SELECT ST_MakeLine(geom::geometry ORDER BY shape_pt_sequence)::geography
                    AS path
                FROM shapes
                WHERE shape_id = ANY(:shape_ids)
                GROUP BY shape_id
            )
            SELECT bus.i
            FROM unnest(CAST(:lons AS float8[]), CAST(:lats AS float8[]))
                WITH ORDINALITY AS bus(lon, lat, i)
            WHERE NOT EXISTS (SELECT 1 FROM paths)
                OR EXISTS (
                    SELECT 1 FROM paths
                    WHERE ST_DWithin(
                        paths.path,
                        ST_SetSRID(ST_MakePoint(bus.lon, bus.lat), 4326)::geography,
                        :max_m
                    )
                )
        """),
        {
            "shape_ids": shape_ids,
            "lons": [f["geometry"]["coordinates"][0] for f in features],
            "lats": [f["geometry"]["coordinates"][1] for f in features],
            "max_m": max_m,
        },
    )
    kept = {row.i for row in rows}
    return [f for i, f in enumerate(features, start=1) if i in kept]


def route_geojson(conn: Connection, route_id: str) -> dict:
    directions = route_directions(conn, route_id)
    route = get_route(conn, route_id) if directions else None

    shape_ids = [d.shape_id for d in directions]

    rows = conn.execute(
        text("""
        SELECT shape_id,
            ST_AsGeoJSON(ST_MakeLine(geom ORDER BY shape_pt_sequence)) AS line
        FROM shapes
        WHERE shape_id = ANY(:shape_ids)
        GROUP BY shape_id
        """),
        {"shape_ids": shape_ids},
    )

    lines = {row.shape_id: json.loads(row.line) for row in rows}

    features = []

    for d in directions:
        # A trip can point to a shape that isn't in shapes.txt: show its stops
        # anyway instead of failing the whole map
        line = lines.get(d.shape_id)
        if line is not None:
            features.append(
                {
                    "type": "Feature",
                    "geometry": line,
                    "properties": {
                        "direction_id": d.direction_id,
                        "trip_headsign": d.trip_headsign,
                    },
                }
            )

        for s in d.stops:
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [s.lon, s.lat],
                    },
                    "properties": {
                        "stop_id": s.stop_id,
                        "stop_name": s.stop_name,
                        "direction_id": d.direction_id,
                        # Tapping the stop shows only this line's arrivals
                        "line": route.route_short_name,
                    },
                }
            )

    return {"type": "FeatureCollection", "features": features}


def route_exists(conn: Connection, route_id: str) -> bool:
    return conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM routes WHERE route_id = :route_id)"),
        {"route_id": route_id},
    ).scalar()


def get_route(conn: Connection, route_id: str) -> Route | None:
    row = conn.execute(
        text("""
            SELECT route_id, route_short_name, route_desc
            FROM routes
            WHERE route_id = :route_id
        """),
        {"route_id": route_id},
    ).one_or_none()
    return Route(**row._mapping) if row else None


# "Pasa cada N min": the scheduled departures of the last hour
HEADWAY_WINDOW_SECONDS = 3600


def _departures_in_service(
    conn: Connection,
    route_id: str,
    direction_id: int,
    service_id: str,
    start: int,
    end: int,
) -> list[int]:
    """Seconds of the trips of one service at the first stop of the
    direction, from start to end (both included). The first stop of
    route_stops, not each trip's own: stop_times has no index by trip
    (29 million rows), and (stop_id, arrival_time) makes this ~3 ms."""
    rows = conn.execute(
        text("""
            SELECT st.arrival_time
            FROM stop_times st
            JOIN trips t ON t.trip_id = st.trip_id
            WHERE st.stop_id = (
                SELECT stop_id FROM route_stops
                WHERE route_id = :route_id AND direction_id = :direction_id
                ORDER BY stop_sequence
                LIMIT 1
            )
            AND t.route_id = :route_id
            AND t.direction_id = :direction_id
            AND t.service_id = :service_id
            AND st.arrival_time >= :start AND st.arrival_time <= :end
        """),
        {
            "route_id": route_id,
            "direction_id": direction_id,
            "service_id": service_id,
            "start": to_gtfs_time(start),
            "end": to_gtfs_time(end),
        },
    ).scalars()
    return [from_gtfs_time(value) for value in rows]


def recent_departures(
    conn: Connection, route_id: str, direction_id: int, at: datetime
) -> list[int]:
    """When the direction's trips left its first stop in the last hour, in
    seconds of the day, sorted. Today's service (holidays included, see
    service_for) and, after midnight, yesterday's one still running
    (its 24:xx times, moved back to today's clock)."""
    at = at.astimezone(BUENOS_AIRES)
    today = at.date()
    end = at.hour * 3600 + at.minute * 60 + at.second
    start = end - HEADWAY_WINDOW_SECONDS

    found = []
    service = service_for(conn, today)
    if service is not None:
        found += _departures_in_service(
            conn, route_id, direction_id, service, max(start, 0), end
        )

    yesterday_start = start + DAY_SECONDS
    yesterday_end = min(end + DAY_SECONDS, MAX_SERVICE_SECONDS)
    if yesterday_start <= yesterday_end:
        service = service_for(conn, today - timedelta(days=1))
        if service is not None:
            found += [
                seconds - DAY_SECONDS
                for seconds in _departures_in_service(
                    conn,
                    route_id,
                    direction_id,
                    service,
                    yesterday_start,
                    yesterday_end,
                )
            ]
    return sorted(found)


def headway_minutes(departures: list[int]) -> int | None:
    """Every how many minutes it leaves: the average gap between the
    departures, rounded. None with fewer than two (nothing to measure)."""
    if len(departures) < 2:
        return None
    gap = (departures[-1] - departures[0]) / (len(departures) - 1)
    return max(1, round(gap / 60))


@dataclass(frozen=True)
class BusOnRoute:
    label: str  # the bus's number in the feed ("interno"), maybe empty
    lat: float
    lon: float
    branch_known: bool


def _distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Good enough to compare: a flat map, with the longitude narrowed"""
    dx = (lon1 - lon2) * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, lat1 - lat2)


def place_buses(
    stops: list[RouteStop], buses: list[BusOnRoute]
) -> list[list[BusOnRoute]]:
    """The buses in the list of stops: result[i] are the ones between stop i
    and stop i + 1 (the last one: at or after the last stop). A bus goes
    next to its nearest stop, on the side of the nearer neighbor. A guess
    from the position only: where both directions share a street, a bus
    may land a stop early or late."""
    after: list[list[BusOnRoute]] = [[] for _ in stops]
    if not stops:
        return after

    def far(i: int, bus: BusOnRoute) -> float:
        return _distance(stops[i].lat, stops[i].lon, bus.lat, bus.lon)

    last = len(stops) - 1
    for bus in buses:
        nearest = min(range(len(stops)), key=lambda i: far(i, bus))
        before, next_ = nearest - 1, nearest + 1
        if before < 0:
            # By the first stop, before or after it: after it
            between_before = False
        elif nearest == last:
            # By the last stop: before it only if it's still on the way,
            # closer to the stop before than the last one is
            far_last = _distance(
                stops[before].lat, stops[before].lon, stops[last].lat, stops[last].lon
            )
            between_before = far(before, bus) < far_last
        else:
            between_before = far(before, bus) < far(next_, bus)
        after[before if between_before else nearest].append(bus)
    return after


def trip_ends(directions: list[tuple[int, str]]) -> str | None:
    """ "Liniers ⇄ Retiro" from "a Retiro" (0) and "a Liniers" (1): where
    each direction goes, the way back first. None without two of them."""
    names = {
        d: re.sub(r"^a\s+", "", headsign or "").strip() for d, headsign in directions
    }
    if len(names) < 2 or not all(names.values()):
        return None
    return f"{names[1]} ⇄ {names[0]}"
