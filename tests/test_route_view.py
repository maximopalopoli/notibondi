"""The line page (route.html): its panel with the directions, the facts
and the stops in order with the buses between them."""

import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from notibondi import main
from notibondi.main import app, get_live
from notibondi.realtime import Vehicle
from notibondi.routes import (
    BusOnRoute,
    RouteStop,
    headway_minutes,
    place_buses,
    recent_departures,
    trip_ends,
)
from notibondi.worker import LiveFeed

STATIC = Path(__file__).parent.parent / "src/notibondi/static"
BA = ZoneInfo("America/Argentina/Buenos_Aires")
# A Tuesday: the fixture runs service 1 on Tuesdays (and Wednesdays have none)
TUESDAY_8 = datetime(2026, 11, 10, 8, 0, tzinfo=BA)


# How often it leaves: a small GTFS made by hand, in the test's transaction
# (the conn fixture never commits, so it's gone after the test)


def add_line_every_10_min(conn, times):
    """Line 999, one direction, a trip at each time (GTFS "HH:MM:SS") from
    the stop AVENIDA SARMIENTO 2601, on service 1."""
    conn.execute(
        text(
            "INSERT INTO routes (route_id, route_short_name, route_desc) "
            "VALUES ('999', '999', 'Desde - Hasta')"
        )
    )
    for n, at in enumerate(times):
        trip = f"999-{n}"
        conn.execute(
            text(
                "INSERT INTO trips (trip_id, route_id, service_id, trip_headsign, "
                "direction_id, shape_id) VALUES (:trip, '999', '1', 'a Hasta', 0, 'S1')"
            ),
            {"trip": trip},
        )
        conn.execute(
            text(
                "INSERT INTO stop_times (trip_id, stop_id, arrival_time, stop_sequence) "
                "VALUES (:trip, '205696', :at, 1)"
            ),
            {"trip": trip, "at": at},
        )
    conn.execute(
        text(
            "INSERT INTO route_stops (route_id, direction_id, stop_sequence, stop_id, "
            "trip_id) VALUES ('999', 0, 1, '205696', '999-0')"
        )
    )


def every_10_min(first_hour, last_hour):
    return [
        f"{h:02d}:{m:02d}:00"
        for h in range(first_hour, last_hour)
        for m in range(0, 60, 10)
    ]


def test_a_line_leaving_every_10_minutes_leaves_every_10_minutes(conn):
    add_line_every_10_min(conn, every_10_min(6, 10))

    departures = recent_departures(conn, "999", 0, TUESDAY_8)

    # The last hour, both ends in: 07:00, 07:10 … 08:00
    assert len(departures) == 7
    assert headway_minutes(departures) == 10


def test_after_midnight_yesterdays_trips_count(conn):
    # Tuesday's service runs past midnight: 23:40 … 24:20
    add_line_every_10_min(
        conn, ["23:40:00", "23:50:00", "24:00:00", "24:10:00", "24:20:00"]
    )
    # Wednesday at 00:30, a day without service in the fixture
    wednesday = datetime(2026, 11, 11, 0, 30, tzinfo=BA)

    departures = recent_departures(conn, "999", 0, wednesday)

    assert len(departures) == 5
    assert headway_minutes(departures) == 10


def test_a_holiday_runs_the_holiday_service(conn):
    add_line_every_10_min(conn, every_10_min(6, 10))
    # The Tuesday is a holiday: service 3, which line 999 doesn't run
    conn.execute(
        text(
            "INSERT INTO holidays (holiday_date, name) VALUES ('2026-11-10', 'Prueba')"
        )
    )

    assert recent_departures(conn, "999", 0, TUESDAY_8) == []


@pytest.mark.parametrize(
    ("departures", "expected"),
    [
        ([], None),
        ([7 * 3600], None),
        ([0, 600, 1200], 10),
        # Not exact: rounded, 7.5 -> 8
        ([0, 450 * 2], 15),
        ([0, 300, 900], 8),
        # Never "cada 0 min"
        ([0, 10], 1),
    ],
)
def test_headway_is_the_average_gap_in_minutes(departures, expected):
    assert headway_minutes(departures) == expected


# The buses between the stops


def stop(n, lat):
    return RouteStop(stop_id=str(n), stop_name=f"Parada {n}", lat=lat, lon=-58.42)


STOPS = [stop(0, -34.600), stop(1, -34.590), stop(2, -34.580), stop(3, -34.570)]


def bus(lat, label="1", known=True):
    return BusOnRoute(label=label, lat=lat, lon=-58.42, branch_known=known)


def test_a_bus_goes_between_its_nearest_stop_and_the_nearer_neighbor():
    # Nearest to stop 1, a bit toward 2: between 1 and 2
    after = place_buses(STOPS, [bus(-34.588)])

    assert [len(gap) for gap in after] == [0, 1, 0, 0]


def test_a_bus_just_before_a_stop_goes_in_the_gap_before_it():
    # Nearest to stop 2, a bit toward 1: between 1 and 2 too
    after = place_buses(STOPS, [bus(-34.582)])

    assert [len(gap) for gap in after] == [0, 1, 0, 0]


def test_buses_at_the_ends_stay_in_the_list():
    after = place_buses(STOPS, [bus(-34.610), bus(-34.560)])

    # Before the first stop: after it; past the last one: after it
    assert [len(gap) for gap in after] == [1, 0, 0, 1]


def test_a_bus_just_before_the_last_stop_is_still_on_the_way():
    after = place_buses(STOPS, [bus(-34.572)])

    assert [len(gap) for gap in after] == [0, 0, 1, 0]


def test_no_stops_no_places():
    assert place_buses([], [bus(-34.6)]) == []


@pytest.mark.parametrize(
    ("directions", "expected"),
    [
        ([(0, "a Retiro"), (1, "a Liniers")], "Liniers ⇄ Retiro"),
        ([(0, "a Olivos"), (1, "a La Boca")], "La Boca ⇄ Olivos"),
        # One direction, or one without a headsign: nothing to say
        ([(0, "a Retiro")], None),
        ([(0, "a Retiro"), (1, "")], None),
    ],
)
def test_trip_ends(directions, expected):
    assert trip_ends(directions) == expected


# The page


@pytest.fixture
def at_8(client):
    main.app.dependency_overrides[main.current_time] = lambda: TUESDAY_8
    return client


def test_the_line_page_is_a_full_screen_map_with_a_sheet(at_8):
    html = at_8.get("/routes/1001").text

    assert '<body class="map-page full-map">' in html
    assert '<section id="sheet" class="sheet" data-height="half" data-map="map"' in html
    # sheet.js before route.js, which uses Sheet
    assert html.index("/static/sheet.js") < html.index("/static/route.js")


def test_the_line_page_has_the_big_chip_and_its_ends(at_8):
    html = at_8.get("/routes/1001").text
    title = html[html.index('<h1 id="sheet-title"') : html.index("</h1>")]

    assert "152A</span>" in title
    assert "big" in title
    assert "La Boca ⇄ Olivos" in title
    # The description, under it
    assert "La Boca - Olivos" in html


def test_the_line_page_picks_a_direction(at_8):
    html = at_8.get("/routes/1001").text
    picker = html[html.index('<div class="directions"') :]

    assert 'data-direction="0"\n            aria-pressed="true"' in picker
    assert 'data-direction="1"\n            aria-pressed="false"' in picker
    assert 'hx-get="/partials/routes/1001/directions/1"' in picker
    assert "a La Boca" in picker


def test_the_line_page_comes_with_its_first_direction(at_8):
    html = at_8.get("/routes/1001").text
    direction = html[html.index('<div id="direction"') :]

    assert 'data-direction="0"' in direction
    assert 'hx-trigger="every 30s"' in direction
    # Direction 0 of the fixture: Sarmiento, Plaza Italia, Yrigoyen
    stops = [
        "AVENIDA SARMIENTO 2601",
        "PLAZA ITALIA",
        "AVENIDA HIPÓLITO YRIGOYEN 12036",
    ]
    positions = [direction.index(name) for name in stops]
    assert positions == sorted(positions)
    assert "<strong>3</strong> paradas" in direction


def test_a_stop_of_the_line_opens_its_panel_with_only_this_line(at_8):
    html = at_8.get("/routes/1001").text

    assert (
        '<a class="open-detail" href="/stops/6490106165?line=152A"\n'
        '         data-detail="/partials/stops/6490106165/detail?line=152A">'
    ) in html


def test_a_line_without_live_data_says_so(at_8):
    # A feed that works, without the 152
    live = LiveFeed(lines={"500": "60A"}, vehicles_at=time.monotonic())
    app.dependency_overrides[get_live] = lambda: live
    html = at_8.get("/routes/1001").text

    # Not "0 en vivo": the feed doesn't carry it at all
    assert "<strong>Solo horario</strong> sin datos en vivo" in html
    assert "<strong>0</strong> en vivo" not in html


def test_before_the_first_positions_it_doesnt_say_solo_horario(at_8):
    # The client's feed is empty: the app just started
    html = at_8.get("/routes/1001").text

    assert "<strong>—</strong> en vivo, sin datos todavía" in html
    assert "Solo horario" not in html


def test_the_line_page_says_how_often_it_leaves(at_8):
    # One trip from the first stop in the last hour (07:58): no gap to measure
    html = at_8.get("/routes/1001").text

    assert "<strong>1 salida</strong> en la última hora" in html


def test_a_route_without_trips_says_so(at_8):
    response = at_8.get("/routes/1002")

    assert response.status_code == 200
    assert "Esta línea no tiene recorridos en el horario." in response.text
    assert "152B</span>" in response.text


# The partial of a direction


def test_the_other_direction_has_its_stops_the_other_way(at_8):
    response = at_8.get("/partials/routes/1001/directions/1")

    assert response.status_code == 200
    html = response.text
    stops = [
        "AVENIDA HIPÓLITO YRIGOYEN 12036",
        "PLAZA ITALIA",
        "AVENIDA SARMIENTO 2601",
    ]
    positions = [html.index(name) for name in stops]
    assert positions == sorted(positions)
    assert 'data-direction="1"' in html


@pytest.mark.parametrize(
    "path", ["/partials/routes/1001/directions/5", "/partials/routes/nope/directions/0"]
)
def test_an_unknown_direction_or_route_is_404(at_8, path):
    assert at_8.get(path).status_code == 404


@pytest.fixture
def live_152a(at_8):
    """Two fresh 152A buses going to Olivos (0), near Plaza Italia, and one
    of the 152 with its branch unknown; nothing going to La Boca."""
    now = int(time.time())

    def bus(vehicle_id, label, lat):
        return Vehicle(
            vehicle_id, lat=lat, lon=-58.421, timestamp=now, label=label, direction_id=0
        )

    live = LiveFeed(
        lines={"311": "152A"},
        unknown_branch={"399": "152"},
        vehicles={
            "311": [bus("a", "7", -34.5805), bus("b", "8", -34.5800)],
            "399": [bus("c", "", -34.59)],
        },
        directions={"311": 0, "399": 0},
        vehicles_at=time.monotonic(),
    )
    app.dependency_overrides[get_live] = lambda: live
    return at_8


def test_the_live_buses_of_the_direction_are_counted(live_152a):
    html = live_152a.get("/partials/routes/1001/directions/0").text

    assert "<strong>2</strong> en vivo" in html
    assert "Y 1 sin ramal confirmado" in html
    assert "Colectivo 7" in html
    assert "Colectivo, ramal sin confirmar" in html


def test_the_buses_go_between_the_stops(live_152a):
    html = live_152a.get("/partials/routes/1001/directions/0").text

    # Both 152A buses are by Plaza Italia, after Sarmiento: in the list
    # after Sarmiento's link, before Yrigoyen's
    assert html.index("AVENIDA SARMIENTO 2601") < html.index("Colectivo 7")
    assert html.index("Colectivo 7") < html.index("AVENIDA HIPÓLITO YRIGOYEN 12036")


def test_a_line_in_the_feed_with_no_bus_that_way_says_0(live_152a):
    html = live_152a.get("/partials/routes/1001/directions/1").text

    # In the feed, so "0 en vivo" is true, not "solo horario"
    assert "<strong>0</strong> en vivo" in html
    assert "Solo horario" not in html


# The scripts


def test_route_js_picks_the_direction_on_the_map():
    js = (STATIC / "route.js").read_text()

    assert "legend: false" in js
    assert "RouteLayers.showDirection(map, Number(button.dataset.direction))" in js


def test_route_layers_can_leave_the_legend_to_the_page():
    js = (STATIC / "route_layers.js").read_text()

    assert "if (options.legend === false) return;" in js
    assert "return { add, show, showDirection, arrowImage };" in js


def test_the_sheet_measures_the_map_it_says():
    js = (STATIC / "sheet.js").read_text()

    assert "document.getElementById(sheet.dataset.map)" in js
