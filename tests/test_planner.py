from notibondi.planner import stop_place, stops_near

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
