"""route_paths.geojson: the paths of 2026 that win over the GTFS's ones."""

import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import text

from notibondi.importer import import_gtfs
from notibondi.route_paths import (
    ROUTE_PATHS_PATH,
    RoutePath,
    apply_route_paths,
    load_route_paths,
)
from notibondi.routes import on_path, route_directions, route_geojson

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "gtfs-mini"

# 152A (route 1001) to Olivos goes up -58.421 in the mini GTFS (shape S1).
# Its "2026" path goes up -58.418, ~270 m east: a block and a half away
NEW_STREET = [(-58.418, -34.57965), (-58.418, -34.590), (-58.418, -34.599)]


def feature(**overrides):
    props = {
        "route_short_name": "152A",
        "direction_id": 0,
        "source": "ide_2026",
        "confidence": "strong",
        "checked_on": "2026-12-18",
        "note": "test",
    }
    coordinates = overrides.pop("coordinates", NEW_STREET)
    props.update(overrides)
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": coordinates},
        "properties": props,
    }


def write(tmp_path, *features):
    path = tmp_path / "route_paths.geojson"
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": list(features)})
    )
    return path


def a_path(name="152A", direction=0):
    return RoutePath(name, direction, "ide_2026", NEW_STREET)


@pytest.fixture
def paths_conn(db_engine, gtfs_loaded, tmp_path):
    """The mini GTFS imported again with 152A's new path, rolled back after."""
    zip_path = shutil.make_archive(str(tmp_path / "gtfs-mini"), "zip", FIXTURE_DIR)
    with db_engine.connect() as conn:
        import_gtfs(conn, zip_path, load_route_paths(write(tmp_path, feature())))
        yield conn
        conn.rollback()


# load_route_paths


def test_load_route_paths_reads_branch_direction_and_line(tmp_path):
    [path] = load_route_paths(write(tmp_path, feature()))

    assert path == RoutePath("152A", 0, "ide_2026", NEW_STREET)
    assert path.shape_id == "rp_152A_0"


def test_load_route_paths_ignores_a_third_coordinate(tmp_path):
    [path] = load_route_paths(
        write(
            tmp_path, feature(coordinates=[[-58.4, -34.5, 12.0], [-58.5, -34.6, 13.0]])
        )
    )

    assert path.coordinates == [(-58.4, -34.5), (-58.5, -34.6)]


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (feature(direction_id=2), "direction_id must be 0 or 1"),
        (feature(source="google"), "source 'google'"),
        (feature(coordinates=[[-58.4, -34.5]]), "LineString of 2\\+ points"),
    ],
)
def test_load_route_paths_refuses_a_bad_feature(tmp_path, bad, message):
    with pytest.raises(ValueError, match=message):
        load_route_paths(write(tmp_path, bad))


def test_load_route_paths_refuses_a_feature_without_its_note(tmp_path):
    bad = feature()
    del bad["properties"]["note"], bad["properties"]["checked_on"]

    with pytest.raises(ValueError, match="feature 1: missing checked_on, note"):
        load_route_paths(write(tmp_path, bad))


def test_load_route_paths_refuses_a_branch_and_direction_twice(tmp_path):
    with pytest.raises(ValueError, match="152A direction 0: .* twice"):
        load_route_paths(write(tmp_path, feature(), feature(source="traces")))


def test_the_real_file_loads():
    paths = load_route_paths()

    assert all(p.source in {"ide_2026", "traces_osm", "traces"} for p in paths)


def test_the_real_file_is_inside_the_package():
    # The Docker image copies src/ only
    assert ROUTE_PATHS_PATH.parent.name == "notibondi"
    assert ROUTE_PATHS_PATH.parent.parent.name == "src"


# apply_route_paths


def test_apply_route_paths_refuses_a_branch_the_gtfs_does_not_have(conn):
    with pytest.raises(ValueError, match="999A direction 0: no route"):
        apply_route_paths(conn, [a_path("999A")])
    conn.rollback()


def test_apply_route_paths_refuses_a_direction_without_trips(conn):
    # 505R3 only runs in direction 0 in the mini GTFS
    with pytest.raises(ValueError, match="505R3 direction 1: .* no trips"):
        apply_route_paths(conn, [a_path("505R3", 1)])
    conn.rollback()


def test_apply_route_paths_refuses_a_name_of_two_routes(conn):
    # Like RTr1, three routes in the 2021 GTFS
    conn.execute(
        text("UPDATE routes SET route_short_name = '152A' WHERE route_id = '1002'")
    )

    with pytest.raises(ValueError, match="2 routes with that name \\(1001, 1002\\)"):
        apply_route_paths(conn, [a_path()])
    conn.rollback()


def test_import_points_every_trip_of_the_branch_and_direction_to_the_new_path(
    paths_conn,
):
    rows = paths_conn.execute(
        text("SELECT direction_id, shape_id FROM trips WHERE route_id = '1001'")
    ).all()

    assert {(d, s) for d, s in rows} == {(0, "rp_152A_0"), (1, "S2")}


def test_import_keeps_the_gtfs_path_of_the_other_branches(paths_conn):
    rows = (
        paths_conn.execute(
            text("SELECT DISTINCT shape_id FROM trips WHERE route_id = '4167'")
        )
        .scalars()
        .all()
    )

    assert rows == ["S3"]


# Where it's used: the "done when" of item 1


def test_route_geojson_draws_the_new_path(paths_conn):
    lines = [
        f
        for f in route_geojson(paths_conn, "1001")["features"]
        if f["geometry"]["type"] == "LineString"
    ]

    assert lines[0]["geometry"]["coordinates"] == [list(p) for p in NEW_STREET]
    assert lines[0]["properties"]["direction_id"] == 0


def test_on_path_keeps_a_bus_on_the_new_street(paths_conn):
    shape_ids = [d.shape_id for d in route_directions(paths_conn, "1001")]
    on_new_street = {"geometry": {"coordinates": [-58.418, -34.585]}}  # ~270 m from S1
    on_old_street = {"geometry": {"coordinates": [-58.421, -34.585]}}

    assert shape_ids == ["rp_152A_0", "S2"]
    # The way back (S2) still runs on the old street, so that bus stays too
    assert on_path(paths_conn, [on_new_street, on_old_street], shape_ids) == [
        on_new_street,
        on_old_street,
    ]
    assert on_path(paths_conn, [on_new_street], ["S1", "S2"]) == []
