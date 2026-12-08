from notibondi.planner import Access, one_bus, stop_place, stops_near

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


def test_one_bus_without_stops_at_one_end_is_empty(conn):
    assert one_bus(conn, [], [access(YRIGOYEN)], "1") == []
