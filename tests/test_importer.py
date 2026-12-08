import csv
import shutil
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text

from notibondi.importer import fix_double_utf8, import_gtfs

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "gtfs-mini"


def test_import_loads_all_stops(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM stops")).scalar()

        assert count == 5
        conn.rollback()


def test_import_stores_stop_position(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        lat, lon = conn.execute(
            text("""
                SELECT ST_Y(geom::geometry), ST_X(geom::geometry)
                FROM stops
                WHERE stop_id = '6490106165'
            """)
        ).one()

        assert lat == pytest.approx(-34.581)
        assert lon == pytest.approx(-58.421)
        conn.rollback()


def test_import_twice_does_not_duplicate_stops(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM stops")).scalar()

        assert count == 5
        conn.rollback()


def test_import_loads_routes_and_trips(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        routes = conn.execute(text("SELECT count(*) FROM routes")).scalar()
        trips = conn.execute(text("SELECT count(*) FROM trips")).scalar()

        assert routes == 4
        assert trips == 7
        conn.rollback()


def test_import_links_trips_to_their_route(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        line = conn.execute(
            text("""
                SELECT r.route_short_name
                FROM trips t
                JOIN routes r ON r.route_id = t.route_id
                WHERE t.trip_id = '3-1'
            """)
        ).scalar_one()

        assert line == "505R3"
        conn.rollback()


def test_import_loads_stop_times(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM stop_times")).scalar()

        assert count == 16
        conn.rollback()


def test_import_twice_does_not_duplicate_stop_times(db_engine, gtfs_zip):
    # stop_times has no primary key, so a missing TRUNCATE would duplicate
    # rows silently instead of failing
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM stop_times")).scalar()

        assert count == 16
        conn.rollback()


def test_import_builds_one_stop_route_per_pair(db_engine, gtfs_zip):
    # The fixture has 16 stop_times but only 5 distinct (stop, route) pairs
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM stop_routes")).scalar()

        assert count == 5
        conn.rollback()


def test_import_lists_every_route_of_a_stop(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        lines = (
            conn.execute(
                text("""
                SELECT r.route_short_name
                FROM stop_routes sr
                JOIN routes r ON r.route_id = sr.route_id
                WHERE sr.stop_id = '6490106165'
                ORDER BY r.route_short_name
            """)
            )
            .scalars()
            .all()
        )

        assert lines == ["152A", "505R3"]
        conn.rollback()


def test_import_stores_service_and_headsign_of_trips(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        trips = conn.execute(
            text("""
                SELECT trip_id, service_id, trip_headsign
                FROM trips
                ORDER BY trip_id
            """)
        ).all()

        assert [tuple(t) for t in trips] == [
            ("1-1", "1", "a Olivos"),
            ("2-1", "2", "a Olivos"),
            # Service "1-35" in the zip, stored as its base service
            ("3-1", "1", "a Merlo"),
            ("4-1", "1", "a Merlo"),
            ("5-1", "1", "a Merlo"),
            ("6-1", "9", "a La Boca"),
            ("7-1", "9", "a Olivos"),
        ]
        conn.rollback()


def test_import_stores_arrival_times(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        times = (
            conn.execute(
                text("""
                SELECT arrival_time
                FROM stop_times
                WHERE trip_id = '1-1'
                ORDER BY arrival_time
            """)
            )
            .scalars()
            .all()
        )

        assert times == ["07:58:00", "08:05:00", "08:20:00"]
        conn.rollback()


def test_import_keeps_arrival_times_past_midnight(db_engine, gtfs_zip):
    # GTFS allows hours above 24 for trips of a service day that end
    # after midnight; they must be stored as written
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        arrival = conn.execute(
            text("""
                SELECT arrival_time
                FROM stop_times
                WHERE trip_id = '4-1' AND stop_id = '6490106165'
            """)
        ).scalar_one()

        assert arrival == "24:40:00"
        conn.rollback()


def test_import_fills_every_new_column(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        nulls = conn.execute(
            text("""
                SELECT
                    (SELECT count(*) FROM stop_times WHERE arrival_time IS NULL),
                    (SELECT count(*) FROM trips WHERE service_id IS NULL),
                    (SELECT count(*) FROM trips WHERE trip_headsign IS NULL),
                    (SELECT count(*) FROM trips WHERE direction_id IS NULL),
                    (SELECT count(*) FROM trips WHERE shape_id IS NULL),
                    (SELECT count(*) FROM stop_times WHERE stop_sequence IS NULL)
            """)
        ).one()

        assert tuple(nulls) == (0, 0, 0, 0, 0, 0)
        conn.rollback()


def test_import_loads_calendar_dates(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM calendar_dates")).scalar()

        assert count == 10
        conn.rollback()


def test_import_parses_calendar_dates_as_dates(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        row = conn.execute(
            text("""
                SELECT service_date, exception_type
                FROM calendar_dates
                WHERE service_id = '2'
                ORDER BY service_date DESC
                LIMIT 1
            """)
        ).one()

        assert row.service_date == date(2019, 12, 24)
        assert row.exception_type == 1
        conn.rollback()


def test_import_twice_does_not_duplicate_calendar_dates(db_engine, gtfs_zip):
    # Without the TRUNCATE the second import would hit the primary key
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM calendar_dates")).scalar()

        assert count == 10
        conn.rollback()


def test_import_stores_direction_and_shape_of_trips(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        trips = conn.execute(
            text("""
                SELECT trip_id, direction_id, shape_id
                FROM trips
                WHERE route_id = '1001'
                ORDER BY trip_id
            """)
        ).all()

        assert [tuple(t) for t in trips] == [
            ("1-1", 0, "S1"),
            ("2-1", 0, "S1"),
            ("6-1", 1, "S2"),
            ("7-1", 0, "S1"),
        ]
        conn.rollback()


def test_import_stores_stop_sequence(db_engine, gtfs_zip):
    # 6-1 runs the other way, so its stops are in reverse order
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        stops = conn.execute(
            text("""
                SELECT stop_sequence, stop_id
                FROM stop_times
                WHERE trip_id = '6-1'
                ORDER BY stop_sequence
            """)
        ).all()

        assert [tuple(s) for s in stops] == [
            (1, "204229"),
            (2, "6490106165"),
            (3, "205696"),
        ]
        conn.rollback()


def test_import_loads_shapes(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM shapes")).scalar()

        assert count == 10
        conn.rollback()


def test_import_twice_does_not_duplicate_shapes(db_engine, gtfs_zip):
    # Without the TRUNCATE the second import would hit the primary key
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM shapes")).scalar()

        assert count == 10
        conn.rollback()


def test_import_stores_shape_points_as_lon_lat(db_engine, gtfs_zip):
    # PostGIS points are (x, y) = (lon, lat); swapping them puts the
    # point in Antarctica
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        lat, lon, srid = conn.execute(
            text("""
                SELECT ST_Y(geom), ST_X(geom), ST_SRID(geom)
                FROM shapes
                WHERE shape_id = 'S1' AND shape_pt_sequence = 1
            """)
        ).one()

        assert lat == pytest.approx(-34.57965)
        assert lon == pytest.approx(-58.421)
        assert srid == 4326
        conn.rollback()


def test_import_stores_shape_sequence_as_a_number(db_engine, gtfs_zip):
    # The file lists the points out of order; sorting must use the number
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        sequences = (
            conn.execute(
                text("""
                SELECT shape_pt_sequence
                FROM shapes
                WHERE shape_id = 'S1'
                ORDER BY shape_pt_sequence
            """)
            )
            .scalars()
            .all()
        )

        assert sequences == [1, 2, 3, 4]
        conn.rollback()


def test_import_builds_route_stops_for_each_direction(db_engine, gtfs_zip):
    # 152A has 2 directions with 3 stops each, 505R3 one with 2 stops
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM route_stops")).scalar()

        assert count == 8
        conn.rollback()


def test_import_picks_the_trip_with_most_stops(db_engine, gtfs_zip):
    # 152A direction 0: 1-1 and 2-1 have 3 stops and tie, 7-1 has 2; the
    # lowest trip_id wins the tie. 505R3: 3-1 and 4-1 tie at 2, 5-1 has 1.
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        picked = conn.execute(
            text("""
                SELECT DISTINCT route_id, direction_id, trip_id
                FROM route_stops
                ORDER BY route_id, direction_id
            """)
        ).all()

        assert [tuple(p) for p in picked] == [
            ("1001", 0, "1-1"),
            ("1001", 1, "6-1"),
            ("4167", 0, "3-1"),
        ]
        conn.rollback()


def test_import_copies_the_stops_of_the_picked_trip(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        stops = conn.execute(
            text("""
                SELECT stop_sequence, stop_id
                FROM route_stops
                WHERE route_id = '1001' AND direction_id = 1
                ORDER BY stop_sequence
            """)
        ).all()

        assert [tuple(s) for s in stops] == [
            (1, "204229"),
            (2, "6490106165"),
            (3, "205696"),
        ]
        conn.rollback()


def test_import_twice_does_not_duplicate_route_stops(db_engine, gtfs_zip):
    # Without the TRUNCATE the second import would hit the primary key
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM route_stops")).scalar()

        assert count == 8
        conn.rollback()


def transfers_from(conn, stop_id):
    rows = conn.execute(
        text("""
            SELECT to_stop_id, distance_m
            FROM stop_transfers
            WHERE from_stop_id = :stop_id
            ORDER BY distance_m, to_stop_id
        """),
        {"stop_id": stop_id},
    ).all()
    return [tuple(r) for r in rows]


def test_import_pairs_close_stops_both_ways(db_engine, gtfs_zip):
    # Plaza Italia and Sarmiento 2601: 0.00135° of latitude, ~150 m
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        from_italia = dict(transfers_from(conn, "6490106165"))
        from_sarmiento = dict(transfers_from(conn, "205696"))

        assert from_italia["205696"] == pytest.approx(150, abs=2)
        assert from_sarmiento["6490106165"] == from_italia["205696"]
        conn.rollback()


def test_import_pairs_each_stop_with_itself(db_engine, gtfs_zip):
    # Changing buses at the same stop is one more row for the planner
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        assert transfers_from(conn, "6490106165")[0] == ("6490106165", 0)
        conn.rollback()


def test_import_does_not_pair_stops_past_the_radius(db_engine, gtfs_zip):
    # Eva Perón is 0.0033° of longitude east of Plaza Italia, ~300 m (> 250),
    # and Hipólito Yrigoyen ~2 km south
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        near_italia = [to for to, _ in transfers_from(conn, "6490106165")]

        assert "691100952" not in near_italia
        assert "204229" not in near_italia
        conn.rollback()


def test_import_leaves_stops_without_lines_out_of_transfers(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(
            text("""
                SELECT count(*) FROM stop_transfers
                WHERE '999001' IN (from_stop_id, to_stop_id)
            """)
        ).scalar()

        assert count == 0
        conn.rollback()


def test_import_twice_does_not_duplicate_stop_transfers(db_engine, gtfs_zip):
    # Without the TRUNCATE the second import would hit the primary key
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)
        import_gtfs(conn, gtfs_zip)

        # 4 stops with lines, each with itself, plus Italia <-> Sarmiento
        count = conn.execute(text("SELECT count(*) FROM stop_transfers")).scalar()

        assert count == 6
        conn.rollback()


def test_import_builds_route_offsets_per_service(db_engine, gtfs_zip):
    # 152A to Olivos runs services 1, 2 and 9 (9 with a 2-stop trip), to La
    # Boca only 9; 505R3 service 1 (its "1-35" trip is service 1 too)
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        groups = conn.execute(
            text("""
                SELECT route_id, direction_id, service_id, count(*)
                FROM route_offsets
                GROUP BY 1, 2, 3
                ORDER BY 1, 2, 3
            """)
        ).all()

        assert [tuple(g) for g in groups] == [
            ("1001", 0, "1", 3),
            ("1001", 0, "2", 3),
            ("1001", 0, "9", 2),
            ("1001", 1, "9", 3),
            ("4167", 0, "1", 2),
        ]
        conn.rollback()


def test_import_counts_route_offsets_from_the_start_of_the_trip(db_engine, gtfs_zip):
    # Trip 1-1: 07:58, 08:05, 08:20
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        offsets = conn.execute(
            text("""
                SELECT stop_sequence, stop_id, offset_s, trip_id
                FROM route_offsets
                WHERE route_id = '1001' AND direction_id = 0 AND service_id = '1'
                ORDER BY stop_sequence
            """)
        ).all()

        assert [tuple(o) for o in offsets] == [
            (1, "205696", 0, "1-1"),
            (2, "6490106165", 420, "1-1"),
            (3, "204229", 1320, "1-1"),
        ]
        conn.rollback()


def test_import_twice_does_not_duplicate_route_offsets(db_engine, gtfs_zip):
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)
        import_gtfs(conn, gtfs_zip)

        count = conn.execute(text("SELECT count(*) FROM route_offsets")).scalar()

        assert count == 13
        conn.rollback()


def test_import_merges_dashed_services_into_their_base_one(db_engine, gtfs_zip):
    # "1-35" repeats two dates of "1": stored as "1", and only once each
    with db_engine.connect() as conn:
        import_gtfs(conn, gtfs_zip)

        services = (
            conn.execute(
                text("SELECT DISTINCT service_id FROM calendar_dates ORDER BY 1")
            )
            .scalars()
            .all()
        )

        assert services == ["1", "2", "3", "4"]
        conn.rollback()


def test_import_fails_if_the_holiday_service_runs_a_weekday(db_engine, tmp_path):
    # The 2019 numbering: service 3 was the weekday one, so HOLIDAY_SERVICE
    # ("3") would give holidays the weekday schedule
    to_2019 = {"1": "3", "2": "1", "3": "4", "4": "2"}
    src = tmp_path / "gtfs"
    shutil.copytree(FIXTURE_DIR, src)
    calendar = src / "calendar_dates.txt"
    with calendar.open() as f:
        rows = list(csv.DictReader(f))
    with calendar.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        for row in rows:
            # The dashed "1-35" would become "3-35"
            base, dash, rest = row["service_id"].partition("-")
            writer.writerow({**row, "service_id": to_2019[base] + dash + rest})
    zip_path = shutil.make_archive(str(tmp_path / "old"), "zip", src)

    with db_engine.connect() as conn:
        with pytest.raises(ValueError, match="holiday service"):
            import_gtfs(conn, zip_path)
        conn.rollback()


# Accents: the GCBA's trips.txt has text encoded to UTF-8 twice


def test_fixes_text_encoded_twice():
    assert fix_double_utf8("a EstaciÃ³n BsAs") == "a Estación BsAs"
    assert fix_double_utf8("R2 x BÂº Golf") == "R2 x Bº Golf"
    assert fix_double_utf8("Villa EspaÃ±a") == "Villa España"


def test_leaves_good_text_as_it_is():
    assert fix_double_utf8("a Estación BsAs") == "a Estación BsAs"
    assert fix_double_utf8("Ñandú") == "Ñandú"
    assert fix_double_utf8("Retiro") == "Retiro"
    # Not in Latin-1 at all: can't have been encoded twice
    assert fix_double_utf8("“Expreso”") == "“Expreso”"
