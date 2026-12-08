"""The trip planner: from A to B with one bus or two (ROADMAP, "qué bondi
me lleva"). This part finds where you can get on and off: the stops near
the origin and near the destination, each with its walking minutes.

The origin is the user's location or an address, the destination an
address or a stop. Addresses come from geocode.py and a stop is turned into
a Place here, so from this point on both ends are just a point.
"""

from pydantic import BaseModel
from sqlalchemy import Connection, text

from notibondi.config import MAX_WALK_M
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
