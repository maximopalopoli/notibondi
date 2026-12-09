from notibondi.planner import (
    Access,
    Leg,
    Option,
    Ride,
    bus_legs,
    bus_times,
    choose,
    one_bus,
    option,
    plan,
    stop_place,
    stops_near,
    two_buses,
)
from notibondi.realtime import LiveArrival
from notibondi.schedules import from_gtfs_time

# Stops of the mini GTFS. Sarmiento 2601 is ~150 m north of Plaza Italia,
# Eva Perón ~300 m east, Hipólito Yrigoyen ~2 km south
PLAZA_ITALIA = {"lat": -34.581, "lon": -58.421}
# Stop 999001, which has no lines
NO_LINES = {"lat": -34.640, "lon": -58.480}


# stops_near


def test_stops_near_orders_by_distance(conn):
    near = stops_near(conn, **PLAZA_ITALIA)

    assert [(a.stop_id, a.distance_m) for a in near] == [
        ("6490106165", 0),
        ("205696", 150),
        ("691100952", 303),
    ]


def test_stops_near_gives_walking_minutes(conn):
    # walk.py: x 1.3 for the streets, 80 m a minute, rounded up
    near = stops_near(conn, **PLAZA_ITALIA)

    assert [a.walk_min for a in near] == [0, 3, 5]


def test_stops_near_respects_the_radius(conn):
    near = stops_near(conn, max_m=200, **PLAZA_ITALIA)

    assert [a.stop_id for a in near] == ["6490106165", "205696"]


def test_stops_near_leaves_out_stops_without_lines(conn):
    assert stops_near(conn, **NO_LINES) == []


def test_stops_near_gives_name_and_position(conn):
    italia = stops_near(conn, **PLAZA_ITALIA)[0]

    assert italia.stop_name == "PLAZA ITALIA"
    assert (italia.lat, italia.lon) == (-34.581, -58.421)


# stop_place


def test_stop_place_is_the_stop_as_a_point(conn):
    place = stop_place(conn, "205696")

    assert place is not None
    assert place.label == "AVENIDA SARMIENTO 2601"
    assert (place.lat, place.lon) == (-34.57965, -58.421)


def test_stop_place_of_a_stop_finds_it_and_its_neighbours(conn):
    place = stop_place(conn, "205696")

    near = stops_near(conn, place.lat, place.lon)

    assert [a.stop_id for a in near][:2] == ["205696", "6490106165"]


def test_stop_place_of_an_unknown_stop_is_none(conn):
    assert stop_place(conn, "nope") is None


# one_bus. In the mini GTFS the 152A (route 1001) goes Sarmiento 2601 ->
# Plaza Italia -> Hipólito Yrigoyen to Olivos (services 1 and 2: 7 and 15
# minutes between them) and back to La Boca (service 9 only). The 505R3
# goes Plaza Italia -> Eva Perón in 6 minutes (service 1).
SARMIENTO = "205696"
ITALIA = "6490106165"
YRIGOYEN = "204229"
EVA_PERON = "691100952"


def access(stop_id: str, walk_min: int = 0) -> Access:
    return Access(
        stop_id=stop_id,
        stop_name=stop_id,
        lat=0,
        lon=0,
        distance_m=walk_min * 60,
        walk_min=walk_min,
    )


def test_one_bus_finds_the_line_between_two_stops(conn):
    rides = one_bus(conn, [access(SARMIENTO)], [access(YRIGOYEN)], "1")

    assert [(r.line, r.headsign, r.ride_min) for r in rides] == [
        ("152A", "a Olivos", 22)
    ]
    assert (rides[0].board.stop_id, rides[0].alight.stop_id) == (SARMIENTO, YRIGOYEN)


def test_one_bus_never_takes_the_other_direction(conn):
    # On service 9 both directions run, and both stop at these two corners:
    # only the one that gets to Yrigoyen after Sarmiento counts
    there = one_bus(conn, [access(SARMIENTO)], [access(YRIGOYEN)], "9")
    back = one_bus(conn, [access(YRIGOYEN)], [access(SARMIENTO)], "9")

    assert [(r.headsign, r.direction_id) for r in back] == [("a La Boca", 1)]
    # Service 9's trip to Olivos ends at Plaza Italia
    assert there == []


def test_one_bus_leaves_out_lines_that_dont_run_that_day(conn):
    # The 152A only goes to La Boca on service 9
    assert one_bus(conn, [access(YRIGOYEN)], [access(SARMIENTO)], "1") == []


def test_one_bus_tells_branches_apart(conn):
    # From Plaza Italia: the 505R3 to Eva Perón, the 152A to Yrigoyen
    rides = one_bus(conn, [access(ITALIA)], [access(EVA_PERON), access(YRIGOYEN)], "1")

    assert [(r.line, r.alight.stop_id, r.ride_min) for r in rides] == [
        ("505R3", EVA_PERON, 6),
        ("152A", YRIGOYEN, 15),
    ]


def test_one_bus_walks_farther_when_the_bus_saves_enough(conn):
    # Boarding at Plaza Italia saves 7 minutes on the bus. Walking there
    # instead of to Sarmiento costs 3 minutes more (x2 = 6): worth it
    rides = one_bus(
        conn, [access(SARMIENTO, 1), access(ITALIA, 4)], [access(YRIGOYEN)], "1"
    )

    assert [(r.board.stop_id, r.cost) for r in rides] == [(ITALIA, 2 * 4 + 15)]


def test_one_bus_does_not_walk_farther_for_too_little(conn):
    # 4 minutes more walking (x2 = 8) to save 7 on the bus: not worth it
    rides = one_bus(
        conn, [access(SARMIENTO, 1), access(ITALIA, 5)], [access(YRIGOYEN)], "1"
    )

    assert [(r.board.stop_id, r.cost) for r in rides] == [(SARMIENTO, 2 * 1 + 22)]


def test_one_bus_weighs_the_walk_at_the_end_less(conn):
    rides = one_bus(conn, [access(SARMIENTO, 2)], [access(YRIGOYEN, 4)], "1")

    assert rides[0].cost == 22 + 2 * 2 + 1.5 * 4


def test_one_bus_without_stops_at_one_end_is_empty(conn):
    assert one_bus(conn, [], [access(YRIGOYEN)], "1") == []


# plan, on a GTFS of its own: stops ~900 m apart along one street,
# A1 -> A2 -> HUB -> B2 -> B3, and Q ~140 m past HUB. 10A goes A1 -> HUB and
# 20A HUB -> B3 (and back), both every 15 min; 30A Q -> B3 is faster but
# hourly, 40A HUB -> B3 only at 11:00, and 10B, a branch of the 10, HUB ->
# B3, and 20B, a branch of the 20, HUB -> B3 slower and once. Elsewhere,
# C1 -> C2 in 10 min: 50A every 10 min, 60A every 30

# (planner_conn, in conftest.py)


def at(hhmm: str) -> int:
    return from_gtfs_time(hhmm + ":00")


def lines(o: Option) -> list[str]:
    return [leg.ride.line for leg in o.legs]


# two_buses


def test_two_buses_finds_the_changes_by_walking_and_riding(planner_conn):
    changes = two_buses(planner_conn, [access("A1")], [access("B3")], "1")

    # 40A rides 5 minutes, 20A 10, and 30A 4 plus 3 walking (x 2): no
    # waits yet, so the 40A at 11:00 comes first
    assert [(c.first.line, c.second.line) for c in changes] == [
        ("10A", "40A"),
        ("10A", "20A"),
        ("10A", "30A"),
    ]
    first, second = changes[1].first, changes[1].second
    assert (first.board.stop_id, first.alight.stop_id, first.ride_min) == (
        "A1",
        "HUB",
        10,
    )
    assert (second.board.stop_id, second.alight.stop_id, second.ride_min) == (
        "HUB",
        "B3",
        10,
    )
    assert second.board.stop_name == "CAMBIO 2000"


def test_two_buses_counts_the_walk_between_stops(planner_conn):
    changes = two_buses(planner_conn, [access("A1")], [access("B3")], "1")

    q = changes[-1].second
    # ~140 m: 3 minutes with walk.py's detour
    assert (q.line, q.board.stop_id, q.board.walk_min) == ("30A", "Q", 3)
    assert q.cost == 4 + 2 * 3


def test_two_buses_weighs_the_walk_at_the_end_less(planner_conn):
    changes = two_buses(planner_conn, [access("A1", 2)], [access("B3", 4)], "1")

    first, second = changes[1].first, changes[1].second
    assert (first.line, second.line) == ("10A", "20A")
    assert (first.cost, second.cost) == (2 * 2 + 10, 10 + 1.5 * 4)


def test_two_buses_counts_the_line_numbers_at_the_change(planner_conn):
    changes = two_buses(planner_conn, [access("A1")], [access("B3")], "1")

    # HUB: the 10 (10A and 10B), 20 and 40; Q: only the 30
    assert [c.lines_at_change for c in changes] == [3, 3, 1]


def test_two_buses_leaves_out_two_branches_of_one_line(planner_conn):
    changes = two_buses(planner_conn, [access("A1")], [access("B3")], "1")

    # 10B goes from HUB to B3 too, but it's the same line as 10A
    assert "10B" not in [c.second.line for c in changes]


def test_two_buses_keeps_one_change_per_pair_of_line_numbers(planner_conn):
    changes = two_buses(planner_conn, [access("A1")], [access("B3")], "1")

    # 20B also goes HUB -> B3, but 12 minutes to 20A's 10: by branch it
    # would take a candidate of its own, a near copy of 10A + 20A
    assert [c.second.line for c in changes].count("20A") == 1
    assert "20B" not in [c.second.line for c in changes]


def test_two_buses_without_stops_at_one_end_is_empty(planner_conn):
    assert two_buses(planner_conn, [access("A1")], [], "1") == []


# plan


def test_plan_gives_both_legs_and_the_change(planner_conn):
    options = plan(planner_conn, [access("A1")], [access("B3")], "1", at("07:55"))

    assert [lines(o) for o in options] == [["10A", "20A"]]
    assert options[0].labels == ["best", "fastest", "least_walk"]


def test_plan_waits_half_the_scheduled_interval(planner_conn):
    best = plan(planner_conn, [access("A1")], [access("B3")], "1", at("07:55"))[0]

    first, second = best.legs
    # Every 15 min: 7.5 minutes, so the 10A gets to HUB at 08:12:30 and
    # the 20A is estimated 7.5 minutes after that
    assert (first.wait_min, first.at_s, first.live) == (7, at("08:02") + 30, False)
    assert (second.wait_min, second.at_s) == (7, at("08:20"))


def test_plan_scores_the_option(planner_conn):
    best = plan(planner_conn, [access("A1")], [access("B3")], "1", at("07:55"))[0]

    assert (best.walk_min, best.wait_min, best.ride_min, best.total_min) == (
        0,
        14,
        20,
        34,
    )
    # 3 line numbers at HUB: 2 more than yours
    assert best.bonus == 2
    assert best.cost == 20 + 1.5 * 14 + 10 - 2


def test_plan_leaves_out_an_option_much_worse_than_the_best(planner_conn):
    # 30A rides 4 minutes, but with 3 walking and an hourly bus it scores
    # 14 + 2 x 3 + 1.5 x 37 + 10 = 85.5, over 1.5 x 49; 40A doesn't come
    options = plan(planner_conn, [access("A1")], [access("B3")], "1", at("07:55"))

    assert [lines(o) for o in options] == [["10A", "20A"]]


def test_plan_leaves_out_a_change_onto_a_direct_branch(planner_conn):
    # Walking 9 minutes to HUB, the 20A goes straight there: taking the 10A
    # to HUB to get on it is pointless
    origins = [access("A1"), access("HUB", walk_min=9)]

    options = plan(planner_conn, origins, [access("B3")], "1", at("07:55"))

    assert [lines(o) for o in options] == [["10B"], ["20A"]]


def test_plan_counts_the_walk_to_the_first_stop(planner_conn):
    best = plan(
        planner_conn, [access("A1", walk_min=6)], [access("B3")], "1", at("07:55")
    )[0]

    # At A1 at 08:01
    assert best.legs[0].at_s == at("08:08") + 30
    assert (best.walk_min, best.total_min) == (6, 40)


def test_plan_respects_the_direction(planner_conn):
    # Nothing goes toward A1: 20A goes back to HUB, but 10A only leaves A1
    assert plan(planner_conn, [access("B3")], [access("A1")], "1", at("07:55")) == []


def test_plan_after_the_last_bus_is_empty(planner_conn):
    assert plan(planner_conn, [access("A1")], [access("B3")], "1", at("11:30")) == []


def test_plan_more_frequent_line_wins(planner_conn):
    best = plan(planner_conn, [access("C1")], [access("C2")], "1", at("08:00"))[0]

    assert lines(best) == ["50A"]
    assert best.wait_min == 5


def test_plan_wait_of_an_equal_line_every_30_minutes(planner_conn):
    rides = one_bus(planner_conn, [access("C1")], [access("C2")], "1")
    legs = bus_legs(planner_conn, [(r, at("08:00")) for r in rides], "1")

    # Same ride, so the wait decides: 5 against 15 minutes
    assert [(leg.ride.line, leg.ride.ride_min, leg.wait_min) for leg in legs] == [
        ("50A", 10, 5),
        ("60A", 10, 15),
    ]


def test_plan_uses_a_live_arrival(planner_conn):
    now_ts = 1_800_000_000
    offset = now_ts - at("07:55")
    live = {
        "A1": [LiveArrival(line="10A", trip_id="x", arrival_time=offset + at("08:00"))]
    }

    best = plan(
        planner_conn, [access("A1")], [access("B3")], "1", at("07:55"), live, now_ts
    )[0]

    first, second = best.legs
    assert (first.wait_min, first.at_s, first.live) == (5, at("08:00"), True)
    assert second.live is False
    assert best.cost == 20 + 1.5 * (5 + 7) + 10 - 2


def test_plan_ignores_a_live_bus_of_an_unknown_branch(planner_conn):
    now_ts = 1_800_000_000
    offset = now_ts - at("07:55")
    live = {
        "A1": [
            LiveArrival(
                line="10",
                trip_id="x",
                arrival_time=offset + at("08:00"),
                branch_known=False,
            )
        ]
    }

    best = plan(
        planner_conn, [access("A1")], [access("B3")], "1", at("07:55"), live, now_ts
    )[0]

    assert (best.legs[0].wait_min, best.legs[0].live) == (7, False)


def test_plan_without_stops_at_one_end_is_empty(planner_conn):
    assert plan(planner_conn, [], [access("B3")], "1", at("07:55")) == []


# bus_times


def test_bus_times_answers_in_order(planner_conn):
    asks = [
        ("HUB", "L2", 0, at("08:10")),
        ("HUB", "L4", 0, at("08:10")),  # 11:00, beyond the window
        ("HUB", "L2", 1, at("08:00")),
    ]

    # The next bus, and how many in the 2 hours around
    assert bus_times(planner_conn, asks, "1") == [
        (at("08:20"), 8),
        (None, 0),
        (at("08:10"), 8),  # back toward HUB, 10 minutes after it starts
    ]


def test_bus_times_without_asks_is_empty(planner_conn):
    assert bus_times(planner_conn, [], "1") == []


# option and choose: the score alone


def ride(line: str, ride_min: int, walk_min: int = 0, end_walk_min: int = 0) -> Ride:
    return Ride(
        route_id=line,
        line=line,
        direction_id=0,
        headsign="",
        board=access("x", walk_min),
        alight=access("y", end_walk_min),
        ride_min=ride_min,
        cost=0,
    )


def leg(
    line: str,
    ride_min: int,
    wait_min: int = 5,
    walk_min: int = 0,
    end_walk_min: int = 0,
) -> Leg:
    return Leg(
        ride=ride(line, ride_min, walk_min, end_walk_min),
        at_s=0,
        wait_min=wait_min,
        live=False,
    )


def test_the_walk_at_the_end_weighs_less_than_the_one_to_the_bus():
    to_the_bus = option([leg("10A", 10, walk_min=6)])
    at_the_end = option([leg("10A", 10, end_walk_min=6)])

    # 10 + 1.5 x 5 of wait, plus 2 x 6 against 1.5 x 6
    assert (to_the_bus.cost, at_the_end.cost) == (29.5, 26.5)
    assert to_the_bus.walk_min == at_the_end.walk_min == 6


def test_a_little_slower_direct_beats_two_buses():
    two = option([leg("10A", 10), leg("20A", 10)])
    direct = option([leg("30A", 25)])

    # 25 + 1.5 x 5 against 20 + 1.5 x 10 + 10
    assert (direct.cost, two.cost) == (32.5, 45)


def test_a_much_slower_direct_loses_to_two_buses():
    two = option([leg("10A", 10), leg("20A", 10)])
    direct = option([leg("30A", 40)])

    assert direct.cost > two.cost


def test_a_change_at_a_stop_with_many_lines_gets_a_bonus():
    plain = option([leg("10A", 10), leg("20A", 10)], lines_at_change=1)
    busy = option([leg("10A", 10), leg("20A", 10)], lines_at_change=4)
    huge = option([leg("10A", 10), leg("20A", 10)], lines_at_change=15)

    assert (plain.bonus, busy.bonus, huge.bonus) == (0, 3, 5)
    assert busy.cost == plain.cost - 3


def test_choose_shows_best_fastest_and_least_walking():
    best = option([leg("10A", 20, walk_min=4)])  # 20 + 8 + 7.5 = 35.5, 29 min
    fastest = option([leg("20A", 10, walk_min=9)])  # 10 + 18 + 7.5 = 35.5, 24 min
    least_walk = option([leg("30A", 30)])  # 30 + 7.5 = 37.5, 35 min

    chosen = choose([least_walk, fastest, best])

    assert [(lines(o), o.labels) for o in chosen] == [
        (["10A"], ["best"]),
        (["20A"], ["fastest"]),
        (["30A"], ["least_walk"]),
    ]


def test_choose_fills_in_with_another_line_number():
    best = option([leg("59A", 15)])
    sibling = option([leg("59B", 16)])
    other = option([leg("10A", 18)])

    chosen = choose([other, sibling, best])

    assert [(lines(o), o.labels) for o in chosen] == [
        (["59A"], ["best", "fastest", "least_walk"]),
        (["10A"], []),
    ]


def test_choose_leaves_out_options_much_worse_than_the_best():
    best = option([leg("10A", 20, walk_min=4)])  # 35.5
    no_walk = option([leg("30A", 50)])  # 57.5, over 1.5 x 35.5

    assert [lines(o) for o in choose([no_walk, best])] == [["10A"]]


def test_choose_nothing_is_empty():
    assert choose([]) == []
