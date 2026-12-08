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

from notibondi.config import (
    MAX_WALK_M,
    TRANSFER_PENALTY,
    TWO_BUS_CANDIDATES,
    WAIT_WEIGHT,
    WALK_WEIGHT,
)
from notibondi.geocode import Place
from notibondi.schedules import WINDOW_SECONDS, from_gtfs_time, to_gtfs_time
from notibondi.walk import DETOUR, SPEED_M_PER_MIN, walk_minutes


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


class TwoBuses(BaseModel):
    """Two buses, changing at a stop (or walking to one nearby).

    first.alight is where you get off the first bus (0 m: the walk comes
    after) and second.board the stop of the second one, with the walk from
    first.alight. Each ride's cost is its own walking and riding.
    """

    first: Ride
    second: Ride
    # Seconds since the start of the service day (past 24 h after midnight),
    # from the schedule
    first_at_s: int  # the first bus comes to first.board
    second_at_s: int  # the second bus comes to second.board
    wait_min: int  # at second.board, after walking there
    # Both rides + WAIT_WEIGHT x wait_min + TRANSFER_PENALTY
    cost: float


def two_buses(
    conn: Connection,
    origins: list[Access],
    destinations: list[Access],
    service_id: str,
    start_s: int,
    candidates: int = TWO_BUS_CANDIDATES,
) -> list[TwoBuses]:
    """Trips with two buses, best first, leaving at start_s (seconds since
    midnight) on one service.

    First the candidates, in one query that meets in the middle: forward,
    every stop each line from the origins reaches, with its best cost from
    the origin; backward, every stop before the destinations of each line
    that gets there, with its best cost to the destination; and the two
    joined through stop_transfers. Of each pair of branches only its best
    change is kept, and of those the `candidates` best. Then each one is
    timed against the schedule: the first bus after walking to its stop,
    its arrival at the change, and the second bus after walking to its
    stop. That wait counts in the cost; a bus not coming in the next
    WINDOW_SECONDS leaves the candidate out.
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
            forward AS (
                -- each stop a line from the origins gets to, from its best boarding
                SELECT DISTINCT ON (a.route_id, a.direction_id, x.stop_id)
                    a.route_id, a.direction_id, a.trip_id,
                    a.stop_id AS board_id, x.stop_id AS off_id,
                    x.offset_s - a.offset_s AS ride_s,
                    :walk_weight * o.walk_min + (x.offset_s - a.offset_s) / 60.0 AS cost
                FROM o
                JOIN route_offsets a ON a.stop_id = o.stop_id AND a.service_id = :service_id
                JOIN route_offsets x
                    ON x.route_id = a.route_id
                    AND x.direction_id = a.direction_id
                    AND x.service_id = a.service_id
                    AND x.stop_sequence > a.stop_sequence
                ORDER BY a.route_id, a.direction_id, x.stop_id, cost, a.stop_id
            ),
            backward AS (
                -- each stop before the destinations of a line that gets there,
                -- to its best stop to get off
                SELECT DISTINCT ON (b.route_id, b.direction_id, y.stop_id)
                    b.route_id, b.direction_id, b.trip_id,
                    y.stop_id AS board_id, b.stop_id AS off_id,
                    b.offset_s - y.offset_s AS ride_s,
                    (b.offset_s - y.offset_s) / 60.0 + :walk_weight * d.walk_min AS cost
                FROM d
                JOIN route_offsets b ON b.stop_id = d.stop_id AND b.service_id = :service_id
                JOIN route_offsets y
                    ON y.route_id = b.route_id
                    AND y.direction_id = b.direction_id
                    AND y.service_id = b.service_id
                    AND y.stop_sequence < b.stop_sequence
                ORDER BY b.route_id, b.direction_id, y.stop_id, cost, b.stop_id
            ),
            -- Only the pairs between a stop where the first bus can leave you
            -- and one where the second can pick you up, through the primary
            -- key: joined straight, Postgres hashed all ~480k pairs (~180 ms)
            links AS MATERIALIZED (
                SELECT t.* FROM stop_transfers t
                WHERE t.from_stop_id IN (SELECT off_id FROM forward)
                    AND t.to_stop_id IN (SELECT board_id FROM backward)
            ),
            changes AS (
                SELECT f.route_id AS a_route, f.direction_id AS a_dir, f.trip_id AS a_trip,
                    f.board_id AS a_board, f.off_id AS a_off, f.ride_s AS a_ride_s,
                    bk.route_id AS b_route, bk.direction_id AS b_dir, bk.trip_id AS b_trip,
                    bk.board_id AS b_board, bk.off_id AS b_off, bk.ride_s AS b_ride_s,
                    t.distance_m,
                    ceil(t.distance_m * :detour / :speed)::int AS change_walk,
                    f.cost AS a_cost,
                    bk.cost + :walk_weight * ceil(t.distance_m * :detour / :speed) AS b_cost,
                    ra.route_short_name AS a_line, rb.route_short_name AS b_line
                FROM forward f
                JOIN links t ON t.from_stop_id = f.off_id
                JOIN backward bk ON bk.board_id = t.to_stop_id
                JOIN routes ra ON ra.route_id = f.route_id
                JOIN routes rb ON rb.route_id = bk.route_id
                -- Not two branches of one line ("59B" then "59A"): the same
                -- branch would be the direct trip, and its other branches
                -- go mostly the same way
                WHERE coalesce(substring(ra.route_short_name FROM '^[0-9]+'), ra.route_short_name)
                    <> coalesce(substring(rb.route_short_name FROM '^[0-9]+'), rb.route_short_name)
            ),
            best AS (
                SELECT DISTINCT ON (a_route, a_dir, b_route, b_dir) *
                FROM changes
                ORDER BY a_route, a_dir, b_route, b_dir, a_cost + b_cost, a_off, b_board
            ),
            -- The best few first, and only then their names: joined before
            -- the LIMIT, Postgres hashed all of trips and stops (~250 ms)
            top AS MATERIALIZED (
                SELECT * FROM best
                ORDER BY a_cost + b_cost, a_route, b_route
                LIMIT :candidates
            )
            SELECT top.*,
                ta.trip_headsign AS a_headsign, tb.trip_headsign AS b_headsign,
                sa.stop_name AS a_off_name,
                ST_Y(sa.geom::geometry) AS a_off_lat, ST_X(sa.geom::geometry) AS a_off_lon,
                sb.stop_name AS b_board_name,
                ST_Y(sb.geom::geometry) AS b_board_lat, ST_X(sb.geom::geometry) AS b_board_lon
            FROM top
            JOIN trips ta ON ta.trip_id = top.a_trip
            JOIN trips tb ON tb.trip_id = top.b_trip
            JOIN stops sa ON sa.stop_id = top.a_off
            JOIN stops sb ON sb.stop_id = top.b_board
            ORDER BY top.a_cost + top.b_cost, top.a_route, top.b_route
        """),
        {
            "o_ids": list(by_id),
            "o_walk": [a.walk_min for a in by_id.values()],
            "d_ids": list(to_by_id),
            "d_walk": [a.walk_min for a in to_by_id.values()],
            "service_id": service_id,
            "walk_weight": WALK_WEIGHT,
            "detour": DETOUR,
            "speed": SPEED_M_PER_MIN,
            "candidates": candidates,
        },
    ).all()
    if not rows:
        return []

    # The first bus after walking to its stop, then the second one after
    # getting to the change and walking to its stop
    first_at = next_buses(
        conn,
        [
            (r.a_board, r.a_route, r.a_dir, start_s + by_id[r.a_board].walk_min * 60)
            for r in rows
        ],
        service_id,
    )
    ready_at = [
        None if t is None else t + r.a_ride_s + r.change_walk * 60
        for r, t in zip(rows, first_at, strict=True)
    ]
    second_at = next_buses(
        conn,
        [
            (r.b_board, r.b_route, r.b_dir, ready)
            for r, ready in zip(rows, ready_at, strict=True)
            if ready is not None
        ],
        service_id,
    )
    second_iter = iter(second_at)

    trips = []
    for r, first, ready in zip(rows, first_at, ready_at, strict=True):
        if ready is None:
            continue
        second = next(second_iter)
        if second is None:
            continue
        wait_min = (second - ready) // 60
        first_ride = Ride(
            route_id=r.a_route,
            line=r.a_line,
            direction_id=r.a_dir,
            headsign=r.a_headsign,
            board=by_id[r.a_board],
            alight=Access(
                stop_id=r.a_off,
                stop_name=r.a_off_name,
                lat=r.a_off_lat,
                lon=r.a_off_lon,
                distance_m=0,
                walk_min=0,
            ),
            ride_min=round(r.a_ride_s / 60),
            cost=r.a_cost,
        )
        second_ride = Ride(
            route_id=r.b_route,
            line=r.b_line,
            direction_id=r.b_dir,
            headsign=r.b_headsign,
            board=Access(
                stop_id=r.b_board,
                stop_name=r.b_board_name,
                lat=r.b_board_lat,
                lon=r.b_board_lon,
                distance_m=r.distance_m,
                walk_min=r.change_walk,
            ),
            alight=to_by_id[r.b_off],
            ride_min=round(r.b_ride_s / 60),
            cost=r.b_cost,
        )
        trips.append(
            TwoBuses(
                first=first_ride,
                second=second_ride,
                first_at_s=first,
                second_at_s=second,
                wait_min=wait_min,
                cost=r.a_cost + r.b_cost + WAIT_WEIGHT * wait_min + TRANSFER_PENALTY,
            )
        )
    trips.sort(key=lambda t: (t.cost, t.first.line, t.second.line))
    return trips


def next_buses(
    conn: Connection,
    asks: list[tuple[str, str, int, int]],
    service_id: str,
) -> list[int | None]:
    """For each (stop_id, route_id, direction_id, seconds), when the next bus
    of that branch and direction comes to the stop at or after those
    seconds, in the same order; None if none comes within WINDOW_SECONDS.
    One query for all of them, each a search on stop_times_stop_arrival_idx.
    """
    if not asks:
        return []
    rows = conn.execute(
        text("""
            SELECT ask.n, next.arrival_time
            FROM unnest(
                CAST(:stops AS text[]), CAST(:routes AS text[]),
                CAST(:dirs AS int[]), CAST(:froms AS text[]), CAST(:untils AS text[])
            ) WITH ORDINALITY AS ask(stop_id, route_id, direction_id, from_t, until_t, n)
            LEFT JOIN LATERAL (
                SELECT st.arrival_time
                FROM stop_times st
                JOIN trips t ON t.trip_id = st.trip_id
                WHERE st.stop_id = ask.stop_id
                    AND st.arrival_time >= ask.from_t
                    AND st.arrival_time < ask.until_t
                    AND t.route_id = ask.route_id
                    AND t.direction_id = ask.direction_id
                    AND t.service_id = :service_id
                ORDER BY st.arrival_time
                LIMIT 1
            ) next ON TRUE
            ORDER BY ask.n
        """),
        {
            "stops": [stop for stop, _, _, _ in asks],
            "routes": [route for _, route, _, _ in asks],
            "dirs": [direction for _, _, direction, _ in asks],
            "froms": [to_gtfs_time(s) for _, _, _, s in asks],
            "untils": [to_gtfs_time(s + WINDOW_SECONDS) for _, _, _, s in asks],
            "service_id": service_id,
        },
    )
    return [
        None if row.arrival_time is None else from_gtfs_time(row.arrival_time)
        for row in rows
    ]
