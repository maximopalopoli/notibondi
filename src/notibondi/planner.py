"""The trip planner: from A to B with one bus or two (ROADMAP, "qué bondi
me lleva"). First where you can get on and off: the stops near the origin
and near the destination, each with its walking minutes. Then the lines
that join them.

The origin is the user's location or an address, the destination an
address or a stop. Addresses come from geocode.py and a stop is turned into
a Place here, so from this point on both ends are just a point.
"""

from pydantic import BaseModel
from sqlalchemy import Connection, text

from notibondi.config import MAX_WALK_M, WALK_WEIGHT
from notibondi.geocode import Place
from notibondi.walk import walk_minutes


class Access(BaseModel):
    """A stop near one end of the trip: where to get on, or off."""

    stop_id: str
    stop_name: str
    lat: float
    lon: float
    distance_m: int  # straight line
    walk_min: int


def stops_near(
    conn: Connection, lat: float, lon: float, max_m: int = MAX_WALK_M
) -> list[Access]:
    """The stops with lines within max_m, nearest first. The radius is the
    straight-line distance; the minutes add walk.py's detour."""
    rows = conn.execute(
        text("""
            SELECT s.stop_id,
                s.stop_name,
                ST_Y(s.geom::geometry) AS lat,
                ST_X(s.geom::geometry) AS lon,
                ROUND(ST_Distance(s.geom, p.geom))::int AS distance_m
            FROM stops s
            CROSS JOIN (SELECT ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography AS geom) p
            WHERE ST_DWithin(s.geom, p.geom, :max_m)
                AND EXISTS (SELECT 1 FROM stop_routes r WHERE r.stop_id = s.stop_id)
            ORDER BY distance_m, s.stop_id
        """),
        {"lat": lat, "lon": lon, "max_m": max_m},
    )
    return [
        Access(**row._mapping, walk_min=walk_minutes(row.distance_m)) for row in rows
    ]


def stop_place(conn: Connection, stop_id: str) -> Place | None:
    """A stop as a trip end, or None if there's no such stop. As a point, so
    the stop itself comes first in stops_near (0 m) and the ones around it
    count too: another line may stop across the street."""
    row = conn.execute(
        text("""
            SELECT ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lon,
                stop_name AS label
            FROM stops
            WHERE stop_id = :stop_id
        """),
        {"stop_id": stop_id},
    ).one_or_none()
    return Place(**row._mapping) if row else None


class Ride(BaseModel):
    """One bus from a stop near the origin to a stop near the destination."""

    route_id: str
    line: str  # "108A"
    direction_id: int
    headsign: str  # "a Retiro"
    board: Access
    alight: Access
    ride_min: int
    # WALK_WEIGHT x walking minutes + minutes on the bus: lower is better
    cost: float


def one_bus(
    conn: Connection,
    origins: list[Access],
    destinations: list[Access],
    service_id: str,
) -> list[Ride]:
    """The branches that go from one of the origins to one of the
    destinations, best first, on one service (schedules.service_for).

    The direction comes from the stop order: in route_offsets the stop you
    get on has a lower stop_sequence than the one you get off at, so the
    other way of the line, which stops at the same corners, never matches. A
    branch that doesn't run on that service isn't in route_offsets for it.
    Each branch and direction gives one ride: the pair of stops with the
    lowest cost, so a stop a little farther away wins if the bus gets there
    sooner enough.
    """
    if not origins or not destinations:
        return []
    by_id = {a.stop_id: a for a in origins}
    to_by_id = {a.stop_id: a for a in destinations}
    rows = conn.execute(
        text("""
            WITH o AS (
                SELECT * FROM unnest(CAST(:o_ids AS text[]), CAST(:o_walk AS int[]))
                    AS o(stop_id, walk_min)
            ),
            d AS (
                SELECT * FROM unnest(CAST(:d_ids AS text[]), CAST(:d_walk AS int[]))
                    AS d(stop_id, walk_min)
            ),
            pairs AS (
                SELECT a.route_id, a.direction_id, a.trip_id,
                    a.stop_id AS board_id, b.stop_id AS alight_id,
                    round((b.offset_s - a.offset_s) / 60.0)::int AS ride_min,
                    o.walk_min + d.walk_min AS walk_min
                FROM o
                JOIN route_offsets a ON a.stop_id = o.stop_id AND a.service_id = :service_id
                JOIN route_offsets b
                    ON b.route_id = a.route_id
                    AND b.direction_id = a.direction_id
                    AND b.service_id = a.service_id
                    AND b.stop_sequence > a.stop_sequence
                JOIN d ON d.stop_id = b.stop_id
            ),
            best AS (
                SELECT DISTINCT ON (route_id, direction_id) *,
                    :walk_weight * walk_min + ride_min AS cost
                FROM pairs
                ORDER BY route_id, direction_id,
                    :walk_weight * walk_min + ride_min, ride_min, board_id, alight_id
            )
            SELECT best.*, r.route_short_name AS line, t.trip_headsign AS headsign
            FROM best
            JOIN routes r ON r.route_id = best.route_id
            JOIN trips t ON t.trip_id = best.trip_id
            ORDER BY best.cost, r.route_short_name, best.direction_id
        """),
        {
            "o_ids": list(by_id),
            "o_walk": [a.walk_min for a in by_id.values()],
            "d_ids": list(to_by_id),
            "d_walk": [a.walk_min for a in to_by_id.values()],
            "service_id": service_id,
            "walk_weight": WALK_WEIGHT,
        },
    )
    return [
        Ride(
            route_id=row.route_id,
            line=row.line,
            direction_id=row.direction_id,
            headsign=row.headsign,
            board=by_id[row.board_id],
            alight=to_by_id[row.alight_id],
            ride_min=row.ride_min,
            cost=row.cost,
        )
        for row in rows
    ]
