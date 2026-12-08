"""What the trip screen and /api/v1/trips show of each of the planner's
options: when to leave, when you get there, and the trip as GeoJSON for the
map (walks as straight lines, each bus along its path).

"Salí en" comes from the same arrivals as the stop's panel (main.py's
arrivals_for), not from the planner's wait: the planner counts half the
interval when there's no live bus, which is right to compare options but
isn't a bus you can run for. So the card and the stop say the same.
"""

import json
import math
from datetime import datetime, timedelta

from sqlalchemy import Connection, text

from notibondi.geocode import Place
from notibondi.line_colors import line_color
from notibondi.planner import Option, Ride
from notibondi.schedules import Arrival
from notibondi.walk import leave_in


class TripOption(Option):
    """An option of the planner, with what the screen says about it."""

    # The first bus of the first leg you can still catch, from the stop's
    # arrivals (live or scheduled); None if none comes in the next 90 min
    first_bus: Arrival | None
    # Minutes until you must leave for it (0: now)
    leave_in_min: int | None
    # "HH:MM", now + total_min: estimated, the waits are
    arrive_at: str
    # The trip on the map: walks, buses and the stops where you get on and off
    geojson: dict


def first_bus(arrivals: list[Arrival], ride: Ride) -> tuple[Arrival | None, int | None]:
    """The first bus of ride's branch, in its direction, that you can catch
    walking from where you are, and the minutes until you must leave: the
    row the stop's panel highlights. A bus of unknown branch doesn't count:
    it may be another one."""
    for a in arrivals:
        if a.line != ride.line or not a.branch_known:
            continue
        if a.direction_id is not None and a.direction_id != ride.direction_id:
            continue
        leave = leave_in(a.minutes, ride.board.walk_min)
        if leave >= 0:
            return a, leave
    return None, None


# Earth's mean radius
EARTH_M = 6_371_000


def distance_m(a: Place, b: Place) -> int:
    """Straight-line meters between two places (haversine): enough to tell
    if they're within walking distance."""
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin(math.radians(b.lon - a.lon) / 2) ** 2
    )
    return round(2 * EARTH_M * math.asin(math.sqrt(h)))


def arrival_min(option: Option, bus: Arrival | None) -> int:
    """Minutes from now until you get there. The planner's total counts the
    walk to the first stop and then its wait (half the interval without a
    live bus); with the stop's real next bus, that part is the bus's
    minutes instead, so "llegás" agrees with "salí en". The change's wait
    stays the planner's."""
    if bus is None:
        return option.total_min
    first = option.legs[0]
    return option.total_min - first.ride.board.walk_min - first.wait_min + bus.minutes


def arrive_at(at: datetime, total_min: int) -> str:
    return (at + timedelta(minutes=total_min)).strftime("%H:%M")


def point(lon: float, lat: float, **properties) -> dict:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": properties,
    }


def walk(start: tuple[float, float], end: tuple[float, float], minutes: int) -> dict:
    """A walk as the planner counts it: a straight line (x 1.3 in walk.py)."""
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [list(start), list(end)]},
        "properties": {"kind": "walk", "minutes": minutes},
    }


def bus_paths(conn: Connection, rides: list[Ride]) -> list[dict]:
    """Each ride along its branch's path, from the stop where you get on to
    the one where you get off, as GeoJSON geometries in the same order.

    The path is the GTFS shape of a trip of that branch and direction, cut
    at the points nearest to each stop. Where that doesn't work (no shape,
    or a loop where the nearest point of the alighting stop comes first), a
    straight line between the two stops: the map is a guide, not the route.
    """
    if not rides:
        return []
    rows = conn.execute(
        text("""
            WITH ask AS (
                SELECT * FROM unnest(
                    CAST(:route_ids AS text[]),
                    CAST(:direction_ids AS int[]),
                    CAST(:board_ids AS text[]),
                    CAST(:alight_ids AS text[])
                ) WITH ORDINALITY AS ask(route_id, direction_id, board_id, alight_id, n)
            ),
            path AS (
                SELECT ask.n, ask.board_id, ask.alight_id,
                    (
                        SELECT ST_MakeLine(sh.geom ORDER BY sh.shape_pt_sequence)
                        FROM shapes sh
                        WHERE sh.shape_id = (
                            SELECT t.shape_id
                            FROM route_stops rs
                            JOIN trips t ON t.trip_id = rs.trip_id
                            WHERE rs.route_id = ask.route_id
                                AND rs.direction_id = ask.direction_id
                                AND t.shape_id IS NOT NULL
                            LIMIT 1
                        )
                    ) AS line
                FROM ask
            ),
            located AS (
                SELECT path.n, path.line,
                    a.geom::geometry AS a_geom, b.geom::geometry AS b_geom,
                    ST_LineLocatePoint(path.line, a.geom::geometry) AS a_at,
                    ST_LineLocatePoint(path.line, b.geom::geometry) AS b_at
                FROM path
                JOIN stops a ON a.stop_id = path.board_id
                JOIN stops b ON b.stop_id = path.alight_id
            )
            SELECT n, ST_AsGeoJSON(
                CASE WHEN line IS NOT NULL AND ST_NPoints(line) > 1 AND a_at < b_at
                    THEN ST_LineSubstring(line, a_at, b_at)
                    ELSE ST_MakeLine(a_geom, b_geom)
                END, 6) AS path
            FROM located
            ORDER BY n
        """),
        {
            "route_ids": [r.route_id for r in rides],
            "direction_ids": [r.direction_id for r in rides],
            "board_ids": [r.board.stop_id for r in rides],
            "alight_ids": [r.alight.stop_id for r in rides],
        },
    )
    return [json.loads(row.path) for row in rows]


def option_geojson(
    origin: Place, destination: Place, option: Option, paths: list[dict]
) -> dict:
    """The option on the map: walks dotted (kind "walk"), each bus in its
    line's color (kind "bus"), the stops where you get on and off, and the
    two ends. paths: bus_paths of the option's rides, in order."""
    features = []
    here = (origin.lon, origin.lat)
    for leg, path in zip(option.legs, paths, strict=True):
        ride = leg.ride
        board = (ride.board.lon, ride.board.lat)
        alight = (ride.alight.lon, ride.alight.lat)
        if here != board:
            features.append(walk(here, board, ride.board.walk_min))
        color = line_color(ride.line)
        features.append(
            {
                "type": "Feature",
                "geometry": path,
                "properties": {"kind": "bus", "line": ride.line, "color": color},
            }
        )
        features.append(
            point(*board, kind="board", name=ride.board.stop_name, line=ride.line)
        )
        features.append(
            point(*alight, kind="alight", name=ride.alight.stop_name, line=ride.line)
        )
        here = alight
    end = (destination.lon, destination.lat)
    if here != end:
        features.append(walk(here, end, option.legs[-1].ride.alight.walk_min))
    features.append(point(origin.lon, origin.lat, kind="origin", name=origin.label))
    features.append(
        point(
            destination.lon, destination.lat, kind="destination", name=destination.label
        )
    )
    return {"type": "FeatureCollection", "features": features}
