import contextlib
from datetime import datetime

import pytest
from test_address import FakeGeocoder

from notibondi.config import END_MAX_WALK_M
from notibondi.db import get_conn, get_engine
from notibondi.geocode import Place
from notibondi.main import app, current_time, get_geocoder
from notibondi.planner import Access, Ride, plan, stops_near
from notibondi.schedules import BUENOS_AIRES, Arrival, from_gtfs_time
from notibondi.trips import (
    arrival_min,
    arrive_at,
    bus_paths,
    distance_m,
    first_bus,
    option_geojson,
)

# The planner's GTFS (test_planner.py): A1 -> HUB on the 10A every 15 min
# from 07:00, HUB -> B3 on the 20A every 15 min from 07:05. A Tuesday of
# its service, 07:55: the next 10A at A1 comes at 08:00
TUESDAY = datetime(2019, 10, 1, 7, 55, tzinfo=BUENOS_AIRES)
A1 = {"lat": -34.600, "lon": -58.500}
B3 = {"lat": -34.600, "lon": -58.460}


def access(stop_id: str, walk_min: int = 0) -> Access:
    return Access(
        stop_id=stop_id,
        stop_name=stop_id,
        lat=0,
        lon=0,
        distance_m=walk_min * 70,
        walk_min=walk_min,
    )


def ride(line="10A", direction_id=0, walk_min=0) -> Ride:
    return Ride(
        route_id="L1",
        line=line,
        direction_id=direction_id,
        headsign="a Cambio",
        board=access("A1", walk_min),
        alight=access("HUB"),
        ride_min=10,
        cost=10,
    )


def arrival(minutes, line="10A", **kwargs) -> Arrival:
    return Arrival(line=line, headsign="", minutes=minutes, **kwargs)


# first_bus


def test_first_bus_is_the_first_you_can_walk_to():
    arrivals = [arrival(2), arrival(9), arrival(20)]

    # 5 minutes walking: the one in 2 is gone, leave in 4 for the one in 9
    assert first_bus(arrivals, ride(walk_min=5)) == (arrivals[1], 4)


def test_first_bus_leaves_out_other_lines_directions_and_branches():
    arrivals = [
        arrival(1, line="20A"),
        arrival(2, direction_id=1),
        arrival(3, branch_known=False, source="realtime"),
        arrival(4, direction_id=0),
    ]

    assert first_bus(arrivals, ride()) == (arrivals[3], 4)


def test_first_bus_takes_a_live_bus_without_direction():
    arrivals = [arrival(3, source="realtime")]

    assert first_bus(arrivals, ride()) == (arrivals[0], 3)


def test_first_bus_none_when_none_comes():
    assert first_bus([arrival(1)], ride(walk_min=5)) == (None, None)


# distance_m, arrive_at


def test_distance_m_between_two_places():
    a = Place(lat=-34.6, lon=-58.5, label="")
    b = Place(lat=-34.6, lon=-58.49, label="")

    # 0.01 degrees of longitude at 34.6° S
    assert distance_m(a, b) == 915
    assert distance_m(a, a) == 0


def test_arrival_min_uses_the_real_first_bus(planner_conn):
    [option] = plan(
        planner_conn, [access("A1", 2)], [access("B3")], "1", from_gtfs_time("07:55:00")
    )
    walk, wait = option.legs[0].ride.board.walk_min, option.legs[0].wait_min

    assert arrival_min(option, None) == option.total_min
    # The bus in 12: 12 minutes instead of walking and the half interval
    assert arrival_min(option, arrival(12)) == option.total_min - walk - wait + 12


def test_arrive_at_adds_the_minutes():
    assert arrive_at(TUESDAY, 75) == "09:10"


# bus_paths, option_geojson


def test_bus_paths_cut_the_shape_between_the_stops(planner_conn):
    paths = bus_paths(
        planner_conn,
        [
            Ride(**{**ride().model_dump(), "alight": access("A2")}),
        ],
    )

    assert len(paths) == 1
    assert paths[0]["type"] == "LineString"
    coordinates = paths[0]["coordinates"]
    assert coordinates[0] == pytest.approx([-58.5, -34.6], abs=1e-5)
    assert coordinates[-1] == pytest.approx([-58.49, -34.6], abs=1e-5)


def test_bus_paths_without_rides():
    assert bus_paths(None, []) == []


def test_option_geojson_walks_buses_and_stops(planner_conn):
    origin = Place(lat=-34.601, lon=-58.5, label="Casa")
    destination = Place(lat=-34.601, lon=-58.46, label="Trabajo")
    options = plan(
        planner_conn,
        stops_near(planner_conn, origin.lat, origin.lon),
        stops_near(planner_conn, destination.lat, destination.lon),
        "1",
        from_gtfs_time("07:55:00"),
    )
    best = options[0]
    rides = [leg.ride for leg in best.legs]

    geojson = option_geojson(origin, destination, best, bus_paths(planner_conn, rides))

    kinds = [
        (f["properties"]["kind"], f["properties"].get("line"))
        for f in geojson["features"]
    ]
    assert kinds == [
        ("walk", None),
        ("bus", "10A"),
        ("board", "10A"),
        ("alight", "10A"),
        ("bus", "20A"),
        ("board", "20A"),
        ("alight", "20A"),
        ("walk", None),
        ("origin", None),
        ("destination", None),
    ]
    bus = geojson["features"][1]["properties"]
    assert bus["color"].startswith("#")
    # Changing at the same stop: no walk between the buses, and the last
    # walk ends at the destination
    assert geojson["features"][7]["geometry"]["coordinates"][-1] == [-58.46, -34.601]


# /api/v1/trips


@pytest.fixture
def planner_client(client, planner_conn):
    """The app on the planner's GTFS, on a Tuesday at 07:55."""
    app.dependency_overrides[get_conn] = lambda: planner_conn
    app.dependency_overrides[get_engine] = lambda: FakeEngine(planner_conn)
    app.dependency_overrides[current_time] = lambda: TUESDAY
    return client


class FakeEngine:
    """engine.connect() on the test's connection, so the partial sees the
    planner's GTFS inside the test's transaction."""

    def __init__(self, conn):
        self.conn = conn

    def connect(self):
        return contextlib.nullcontext(self.conn)


def api(client, **params):
    return client.get("/api/v1/trips", params=params)


def test_api_gives_the_options(planner_client):
    response = api(
        planner_client,
        from_lat=A1["lat"],
        from_lon=A1["lon"],
        to_lat=B3["lat"],
        to_lon=B3["lon"],
    )

    assert response.status_code == 200
    [option] = response.json()
    assert [leg["ride"]["line"] for leg in option["legs"]] == ["10A", "20A"]
    assert option["labels"] == ["best", "fastest", "least_walk"]
    # The 08:00 at A1, from the schedule (the feed is empty in tests)
    assert option["first_bus"]["minutes"] == 5
    assert option["first_bus"]["source"] == "scheduled"
    assert option["leave_in_min"] == 5
    # The 08:00 instead of the planner's half interval
    first = option["legs"][0]
    assert option["arrive_at"] == arrive_at(
        TUESDAY, option["total_min"] - first["wait_min"] + 5
    )
    assert option["geojson"]["type"] == "FeatureCollection"


def test_api_to_a_stop(planner_client):
    response = api(planner_client, from_lat=A1["lat"], from_lon=A1["lon"], to_stop="B3")

    assert response.status_code == 200
    assert len(response.json()) == 1


def test_api_unknown_stop_is_404(planner_client):
    response = api(
        planner_client, from_lat=A1["lat"], from_lon=A1["lon"], to_stop="NOPE"
    )

    assert response.status_code == 404


def test_api_without_destination_is_422(planner_client):
    response = api(planner_client, from_lat=A1["lat"], from_lon=A1["lon"])

    assert response.status_code == 422


def test_api_far_from_any_stop_is_empty(planner_client):
    response = api(planner_client, from_lat=-34.7, from_lon=-58.3, to_stop="B3")

    assert response.status_code == 200
    assert response.json() == []


# /partials/trips


def partial(client, answer, **params):
    geocoder = FakeGeocoder(answer)
    app.dependency_overrides[get_geocoder] = lambda: geocoder
    return client.get("/partials/trips", params=params), geocoder


def test_partial_from_the_location(planner_client):
    destination = Place(**B3, label="Destino 4000")

    response, geocoder = partial(
        planner_client, destination, to="Destino 4000", lat=A1["lat"], lon=A1["lon"]
    )

    assert response.status_code == 200
    assert geocoder.searched == ["Destino 4000"]
    text = response.text
    assert "De <strong>Tu ubicación</strong> a <strong>Destino 4000</strong>" in text
    assert "La mejor · Llegás antes · Menos caminata" in text
    assert "Salí en 5 min" in text
    assert "programado" in text
    assert "1 cambio en CAMBIO 2000" in text
    assert "Cambiá en la misma parada." in text
    assert "data-geojson=" in text


def test_partial_from_an_address(planner_client):
    place = Place(**B3, label="Destino 4000")

    response, geocoder = partial(
        planner_client, place, to="Destino 4000", **{"from": "Origen 100"}
    )

    assert geocoder.searched == ["Origen 100", "Destino 4000"]
    # The same place at both ends: a walk, no bus
    assert "Queda a 0 min caminando." in response.text


def test_partial_needs_a_destination(planner_client):
    response, geocoder = partial(
        planner_client, None, to="ab", lat=A1["lat"], lon=A1["lon"]
    )

    assert "Escribí a dónde vas" in response.text
    assert geocoder.searched == []


def test_partial_needs_where_you_are(planner_client):
    response, _ = partial(planner_client, None, to="Destino 4000")

    assert "No sabemos dónde estás" in response.text


def test_partial_destination_not_found(planner_client):
    response, _ = partial(
        planner_client, None, to="Calle Falsa 123", lat=A1["lat"], lon=A1["lon"]
    )

    assert "No encontramos a dónde vas." in response.text


def test_partial_no_stops_at_the_destination(planner_client):
    far = Place(lat=-34.7, lon=-58.3, label="Lejos")

    response, _ = partial(planner_client, far, to="Lejos", lat=A1["lat"], lon=A1["lon"])

    assert (
        f"No hay paradas a menos de {END_MAX_WALK_M} m de a dónde vas." in response.text
    )


# /trips


def test_trips_page(client):
    response = client.get("/trips", params={"to": "Corrientes 1200"})

    assert response.status_code == 200
    assert 'id="trip-to" name="to" value="Corrientes 1200"' in response.text
    assert "trips.js" in response.text
