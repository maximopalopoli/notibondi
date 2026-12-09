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
    END_WALK_WEIGHT,
    MAX_WALK_M,
    OPTION_MAX_COST_RATIO,
    TRANSFER_BONUS_MAX,
    TRANSFER_BONUS_PER_LINE,
    TRANSFER_PENALTY,
    TWO_BUS_CANDIDATES,
    WAIT_WEIGHT,
    WALK_WEIGHT,
)
from notibondi.geocode import Place
from notibondi.line_colors import number_key
from notibondi.realtime import LiveArrival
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
    # WALK_WEIGHT x walking minutes to the bus (END_WALK_WEIGHT from the
    # bus to the destination) + minutes on the bus: lower is better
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
                    o.walk_min + d.walk_min AS walk_min,
                    :walk_weight * o.walk_min + :end_walk_weight * d.walk_min AS walk_cost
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
                    walk_cost + ride_min AS cost
                FROM pairs
                ORDER BY route_id, direction_id,
                    walk_cost + ride_min, ride_min, board_id, alight_id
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
            "end_walk_weight": END_WALK_WEIGHT,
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


class Change(BaseModel):
    """Two buses, changing at a stop (or walking to one nearby).

    first.alight is where you get off the first bus (0 m: the walk comes
    after) and second.board the stop of the second one, with the walk from
    first.alight. Each ride's cost is its own walking and riding.
    """

    first: Ride
    second: Ride
    # Line numbers at second.board, for the transfer bonus: if you miss
    # your bus, another one may do
    lines_at_change: int


def two_buses(
    conn: Connection,
    origins: list[Access],
    destinations: list[Access],
    service_id: str,
    candidates: int = TWO_BUS_CANDIDATES,
) -> list[Change]:
    """The best `candidates` changes between two buses, by walking and riding
    alone (plan adds the waits), best first, on one service.

    One query that meets in the middle: forward, every stop each line from
    the origins reaches, with its best cost from the origin; backward, every
    stop before the destinations of each line that gets there, with its
    best cost to the destination; and the two joined through
    stop_transfers. Of each pair of branches only its best change is kept.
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
                    (b.offset_s - y.offset_s) / 60.0 + :end_walk_weight * d.walk_min AS cost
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
                    ra.route_short_name AS a_line, rb.route_short_name AS b_line,
                    coalesce(substring(ra.route_short_name FROM '^[0-9]+'), ra.route_short_name)
                        AS a_number,
                    coalesce(substring(rb.route_short_name FROM '^[0-9]+'), rb.route_short_name)
                        AS b_number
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
            -- Of each pair of line numbers only its best change: counted by
            -- branch, a line with 13 branches (the 60) filled the candidates
            -- with near copies and pushed other pairs out
            best AS (
                SELECT DISTINCT ON (a_number, b_number) *
                FROM changes
                ORDER BY a_number, b_number, a_cost + b_cost, a_route, b_route, a_off, b_board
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
                ST_Y(sb.geom::geometry) AS b_board_lat, ST_X(sb.geom::geometry) AS b_board_lon,
                (
                    SELECT count(DISTINCT coalesce(
                        substring(r.route_short_name FROM '^[0-9]+'), r.route_short_name))
                    FROM stop_routes sr JOIN routes r ON r.route_id = sr.route_id
                    WHERE sr.stop_id = top.b_board
                ) AS b_board_numbers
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
            "end_walk_weight": END_WALK_WEIGHT,
            "detour": DETOUR,
            "speed": SPEED_M_PER_MIN,
            "candidates": candidates,
        },
    ).all()
    return [
        Change(
            first=Ride(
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
            ),
            second=Ride(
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
            ),
            lines_at_change=r.b_board_numbers,
        )
        for r in rows
    ]


class Leg(BaseModel):
    """One bus of an option, with its wait."""

    ride: Ride
    # When the bus comes to ride.board, in seconds since the start of the
    # service day (past 24 h after midnight): live, or estimated
    at_s: int
    wait_min: int  # at ride.board, after walking there
    live: bool  # the wait is a live arrival, not half the scheduled interval


class Option(BaseModel):
    """A way to get there: one bus or two, with its minutes and its score."""

    legs: list[Leg]
    walk_min: int  # to the first stop, between stops and from the last one
    wait_min: int
    ride_min: int
    total_min: int  # walk + wait + ride: when you get there
    bonus: float  # for a change at a stop with many lines
    # ride + WALK_WEIGHT x walk (END_WALK_WEIGHT the last one) + WAIT_WEIGHT
    # x wait + TRANSFER_PENALTY per change - bonus: lower is better
    cost: float
    # Why it's shown: "best" (score), "fastest", "least_walk"; none if it's
    # only the second best score
    labels: list[str] = []


# Scheduled buses are counted over this long, centered on when you get to
# the stop, to know how often they come: half the branches come every 20 min
# or less, but 1 in 10 only once an hour
HEADWAY_WINDOW_SECONDS = 2 * 3600


def plan(
    conn: Connection,
    origins: list[Access],
    destinations: list[Access],
    service_id: str,
    start_s: int,
    live: dict[str, list[LiveArrival]] | None = None,
    now_ts: float | None = None,
) -> list[Option]:
    """The 2 or 3 options to show for leaving at start_s (seconds since the
    start of the service day): the best score, the fastest and the one with
    least walking, best first. When one option is two of those, the next
    best score fills in, so there are two when there are two to give.

    Each bus's wait is the live arrival if `live` (LiveFeed.index, at
    now_ts, the Unix time of start_s) has one for that line at that stop,
    and otherwise half the scheduled interval at that hour: the frequency
    turns into waiting, and the 2019 times aren't good enough to the
    minute. A bus that doesn't come within WINDOW_SECONDS rules its option
    out. Two-bus trips are always looked for: on the real feed, both
    searches with their waits take ~60 ms (max ~470).
    """
    rides = one_bus(conn, origins, destinations, service_id)
    changes = two_buses(conn, origins, destinations, service_id)
    offset = None if live is None or now_ts is None else now_ts - start_s

    firsts = [(r, start_s + r.board.walk_min * 60) for r in rides] + [
        (c.first, start_s + c.first.board.walk_min * 60) for c in changes
    ]
    first_legs = bus_legs(conn, firsts, service_id, live, offset)
    direct_legs, change_firsts = first_legs[: len(rides)], first_legs[len(rides) :]

    seconds = []
    for c, first in zip(changes, change_firsts, strict=True):
        if first is not None:
            ready = first.at_s + c.first.ride_min * 60 + c.second.board.walk_min * 60
            seconds.append((c.second, ready))
    second_legs = iter(bus_legs(conn, seconds, service_id, live, offset))

    options = [option([leg]) for leg in direct_legs if leg is not None]
    # A change onto a branch that already goes there, or off one, is
    # pointless: walk to it, or stay on (Liniers -> Caminito gave the 80B
    # for 1 minute, then the 46C of the direct trip)
    direct = {
        (leg.ride.route_id, leg.ride.direction_id) for o in options for leg in o.legs
    }
    for c, first in zip(changes, change_firsts, strict=True):
        if first is None:
            continue
        second = next(second_legs)
        if (
            second is None
            or {
                (c.first.route_id, c.first.direction_id),
                (c.second.route_id, c.second.direction_id),
            }
            & direct
        ):
            continue
        options.append(option([first, second], c.lines_at_change))
    return choose(options)


def option(legs: list[Leg], lines_at_change: int = 0) -> Option:
    end_walk = legs[-1].ride.alight.walk_min
    walk = legs[0].ride.board.walk_min + sum(leg.ride.alight.walk_min for leg in legs)
    walk += sum(leg.ride.board.walk_min for leg in legs[1:])
    wait = sum(leg.wait_min for leg in legs)
    ride = sum(leg.ride.ride_min for leg in legs)
    changes = len(legs) - 1
    bonus = (
        min(TRANSFER_BONUS_MAX, TRANSFER_BONUS_PER_LINE * (lines_at_change - 1))
        if changes and lines_at_change > 1
        else 0.0
    )
    return Option(
        legs=legs,
        walk_min=walk,
        wait_min=wait,
        ride_min=ride,
        total_min=walk + wait + ride,
        bonus=bonus,
        cost=ride
        + WALK_WEIGHT * (walk - end_walk)
        + END_WALK_WEIGHT * end_walk
        + WAIT_WEIGHT * wait
        + TRANSFER_PENALTY * changes
        - bonus,
    )


def choose(options: list[Option]) -> list[Option]:
    """Best score, fastest and least walking (ties by score), without
    repeats, of those up to OPTION_MAX_COST_RATIO times the best score. If that leaves only one, the best score of other line numbers
    fills in: another branch of the same line ("59B" for "59A") is hardly
    another way to go."""

    def name(o: Option) -> tuple:
        return o.cost, tuple(leg.ride.line for leg in o.legs)

    by_cost = sorted(options, key=name)
    if not by_cost:
        return []
    # Not the least walking if it costs much more: Liniers -> Caminito saved
    # 1 minute of walking by waiting 60 for a bus every 2 hours
    limit = by_cost[0].cost * OPTION_MAX_COST_RATIO
    by_cost = [o for o in by_cost if o.cost <= limit]
    picks: dict[int, Option] = {}
    for label, key in [
        ("best", name),
        ("fastest", lambda o: (o.total_min, *name(o))),
        ("least_walk", lambda o: (o.walk_min, *name(o))),
    ]:
        chosen = min(by_cost, key=key)
        picks.setdefault(id(chosen), chosen).labels.append(label)
    if len(picks) == 1:
        numbers = {number_key(leg.ride.line) for leg in by_cost[0].legs}
        other = next(
            (
                o
                for o in by_cost
                if not {number_key(g.ride.line) for g in o.legs} & numbers
            ),
            None,
        )
        if other is not None:
            picks[id(other)] = other
    return sorted(picks.values(), key=name)


def bus_legs(
    conn: Connection,
    asks: list[tuple[Ride, int]],
    service_id: str,
    live: dict[str, list[LiveArrival]] | None = None,
    offset: float | None = None,
) -> list[Leg | None]:
    """For each (ride, seconds you get to its stop), its Leg, in the same
    order; None if its bus doesn't come within WINDOW_SECONDS.

    A live arrival of that line at that stop wins (offset: the Unix time of
    second 0 of the service day). If not, the wait is half the scheduled
    interval, from the buses in HEADWAY_WINDOW_SECONDS around then; if none
    is (a bus every few hours), the wait for the next scheduled one.
    """
    times = bus_times(
        conn,
        [(r.board.stop_id, r.route_id, r.direction_id, at) for r, at in asks],
        service_id,
    )
    legs: list[Leg | None] = []
    for (ride, at), (next_s, count) in zip(asks, times, strict=True):
        live_s = next_live(live, offset, ride, at)
        if live_s is not None:
            legs.append(
                Leg(ride=ride, at_s=live_s, wait_min=(live_s - at) // 60, live=True)
            )
        elif next_s is None:
            legs.append(None)
        else:
            wait = HEADWAY_WINDOW_SECONDS // count // 2 if count else next_s - at
            legs.append(Leg(ride=ride, at_s=at + wait, wait_min=wait // 60, live=False))
    return legs


def next_live(
    live: dict[str, list[LiveArrival]] | None,
    offset: float | None,
    ride: Ride,
    at_s: int,
) -> int | None:
    """The first live bus of the ride's line at its stop, at or after at_s
    and within WINDOW_SECONDS, in seconds of the service day. Only a bus of
    a known branch: a "152" of any branch may go somewhere else."""
    if not live or offset is None:
        return None
    for a in live.get(ride.board.stop_id, []):
        s = int(a.arrival_time - offset)
        if a.line == ride.line and a.branch_known and at_s <= s < at_s + WINDOW_SECONDS:
            return s
    return None


def bus_times(
    conn: Connection,
    asks: list[tuple[str, str, int, int]],
    service_id: str,
) -> list[tuple[int | None, int]]:
    """For each (stop_id, route_id, direction_id, seconds), in the same
    order: when the next bus of that branch and direction comes to the stop
    at or after those seconds (None if not within WINDOW_SECONDS), and how
    many come in HEADWAY_WINDOW_SECONDS centered on them. One query for all,
    each a search on stop_times_stop_arrival_idx.
    """
    if not asks:
        return []
    half = HEADWAY_WINDOW_SECONDS // 2
    rows = conn.execute(
        text("""
            SELECT ask.n, next.arrival_time, around.buses
            FROM unnest(
                CAST(:stops AS text[]), CAST(:routes AS text[]), CAST(:dirs AS int[]),
                CAST(:froms AS text[]), CAST(:untils AS text[]),
                CAST(:afters AS text[]), CAST(:befores AS text[])
            ) WITH ORDINALITY
                AS ask(stop_id, route_id, direction_id, from_t, until_t, after_t, before_t, n)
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
            CROSS JOIN LATERAL (
                SELECT count(*) AS buses
                FROM stop_times st
                JOIN trips t ON t.trip_id = st.trip_id
                WHERE st.stop_id = ask.stop_id
                    AND st.arrival_time >= ask.after_t
                    AND st.arrival_time < ask.before_t
                    AND t.route_id = ask.route_id
                    AND t.direction_id = ask.direction_id
                    AND t.service_id = :service_id
            ) around
            ORDER BY ask.n
        """),
        {
            "stops": [stop for stop, _, _, _ in asks],
            "routes": [route for _, route, _, _ in asks],
            "dirs": [direction for _, _, direction, _ in asks],
            "froms": [to_gtfs_time(s) for _, _, _, s in asks],
            "untils": [to_gtfs_time(s + WINDOW_SECONDS) for _, _, _, s in asks],
            "afters": [to_gtfs_time(max(0, s - half)) for _, _, _, s in asks],
            "befores": [to_gtfs_time(s + half) for _, _, _, s in asks],
            "service_id": service_id,
        },
    )
    return [
        (
            None if row.arrival_time is None else from_gtfs_time(row.arrival_time),
            row.buses,
        )
        for row in rows
    ]
