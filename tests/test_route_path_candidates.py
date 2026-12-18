"""scripts/route_path_candidates.py: candidate 2026 paths from bus traces."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location(
    "route_path_candidates", ROOT / "scripts" / "route_path_candidates.py"
)
rpc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rpc)

# One cell in degrees, near Buenos Aires
DX = rpc.CELL_M / rpc.KX
DY = rpc.CELL_M / rpc.KY


def street(x0, y0, x1, y1):
    """A straight line between two cells, as (lon, lat), through cell centres."""
    return [rpc.lonlat((x0 + 0.5) * rpc.CELL_M, (y0 + 0.5) * rpc.CELL_M),
            rpc.lonlat((x1 + 0.5) * rpc.CELL_M, (y1 + 0.5) * rpc.CELL_M)]  # fmt: skip


def cells(*lines):
    return set(rpc.cells_seq(list(lines)))


def run(*lines):
    return {
        "lines": [list(map(list, line)) for line in lines],
        "cells": rpc.cells_seq(lines),
    }


# Cells


def test_cells_seq_counts_one_cell_every_step():
    seq = rpc.cells_seq([street(0, 0, 100, 0)])  # 3 km along a row of cells

    assert set(seq) == {(x, 0) for x in range(101)}
    assert len(seq) == pytest.approx(3000 / rpc.STEP_M, abs=2)


def test_dilate_grows_a_square():
    assert rpc.dilate({(0, 0)}, 1) == {(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1)}


def test_components_split_cells_apart():
    a = {(x, 0) for x in range(5)}
    b = {(x, 0) for x in range(20, 25)}

    assert sorted(map(sorted, rpc.components(a | b))) == [sorted(a), sorted(b)]


# Variants


def test_group_puts_runs_of_one_street_together_and_another_apart():
    main = [cells(street(0, 0, 100, 0))] * 6
    other = [cells(street(0, 50, 100, 50))] * 3

    groups = rpc.group(main + other)

    assert [sorted(g["runs"]) for g in groups] == [list(range(6)), [6, 7, 8]]


def test_group_counts_runs_cut_short_with_the_full_path():
    full = [cells(street(0, 0, 100, 0))] * 4
    cut = [cells(street(0, 0, 40, 0))] * 3  # first part only: a run that was cut

    groups = rpc.group(full + cut)

    assert len(groups) == 1
    assert sorted(groups[0]["runs"]) == list(range(7))
    assert groups[0]["path"] == full[0]


def test_join_glues_the_pieces_and_measures_the_jump():
    a = [(-58.40, -34.6), (-58.41, -34.6)]
    b = [(-58.41, -34.6), (-58.42, -34.6)]
    c = [(-58.4205, -34.6), (-58.43, -34.6)]

    line, jump = rpc.join([a, b, c])

    assert line == [
        (-58.40, -34.6),
        (-58.41, -34.6),
        (-58.42, -34.6),
        (-58.4205, -34.6),
        (-58.43, -34.6),
    ]
    assert jump == pytest.approx(0.0005 * rpc.KX)


def test_representative_is_the_run_most_like_the_path_with_no_big_jump():
    path = cells(street(0, 0, 100, 0))
    short = run(street(0, 0, 60, 0))
    detour = run(street(0, 0, 100, 0), street(100, 0, 100, 30))
    jumpy = run(street(0, 0, 50, 0), street(56, 0, 100, 0))  # a 180 m hole
    exact = run(street(0, 0, 100, 0))

    def line(r):
        return [tuple(p) for p in r["lines"][0]]

    assert rpc.representative([short, detour, exact], [0, 1, 2], path) == line(exact)
    # jumpy is more like the path, but its hole would be a straight line
    assert rpc.representative([short, jumpy], [0, 1], path) == line(short)


# judge


OLD = {0: rpc.dilate(cells(street(0, 0, 200, 0)), rpc.NEAR_CELLS),
       1: rpc.dilate(cells(street(200, 4, 0, 4)), rpc.NEAR_CELLS)}  # fmt: skip
# Today the buses leave the old street for 1.5 km of another one
TODAY = [street(0, 0, 50, 0), street(50, 0, 50, 30), street(50, 30, 100, 30),
         street(100, 30, 100, 0), street(100, 0, 200, 0)]  # fmt: skip


def judge(runs, others=None, osm=None):
    return rpc.judge(runs, OLD, OLD[0] | OLD[1], others or {}, osm or [])


def osm_route(*lines):
    return {"id": 7, "name": "Línea 1", "edited": "2026-12-01",
            "cells": rpc.dilate(cells(*lines), rpc.OSM_NEAR_CELLS)}  # fmt: skip


def test_new_streets_with_no_osm_route_are_a_traces_candidate():
    r = judge([run(*TODAY)] * 25)

    assert r["status"] == "candidate"
    assert r["source"] == "traces"
    assert r["direction_id"] == 0
    # 0.9 km up, 1.5 km along the new street, 0.9 km down, less the ~60 m
    # next to the old street at each end
    assert r["new_km"] == pytest.approx(3.2, abs=0.1)
    assert r["line"][0] == pytest.approx(TODAY[0][0])


def test_new_streets_osm_has_are_a_traces_osm_candidate():
    r = judge([run(*TODAY)] * 25, osm=[osm_route(*TODAY)])

    assert r["source"] == "traces_osm"
    assert r["osm_new"] == 1.0


def test_new_streets_osm_lacks_are_left_out():
    r = judge([run(*TODAY)] * 25, osm=[osm_route(street(0, 0, 200, 0))])

    assert r["status"] == "osm_disagrees"
    assert "source" not in r


def test_streets_of_another_branch_are_not_new():
    other = {"1B": rpc.dilate(cells(*TODAY[1:4]), rpc.NEAR_CELLS)}

    r = judge([run(*TODAY)] * 25, others=other)

    assert r["status"] == "no_new_streets"
    assert r["other_branches"] == ["1B"]


def test_the_branchs_other_direction_is_not_new():
    old = {0: OLD[0], 1: rpc.dilate(cells(*TODAY[::-1]), rpc.NEAR_CELLS)}

    r = rpc.judge([run(*TODAY)] * 25, old, old[0] | old[1], {}, [])

    assert r["status"] == "no_new_streets"


def test_a_main_variant_needs_half_of_the_runs():
    north = run(street(0, 60, 200, 60))
    south = run(street(0, -60, 200, -60))

    r = judge([run(*TODAY)] * 24 + [north] * 13 + [south] * 13)

    assert r["status"] == "no_main_variant"


def test_a_main_variant_needs_enough_runs():
    r = judge([run(*TODAY)] * (rpc.MAIN_RUNS - 1))

    assert r["status"] == "no_main_variant"


def test_note_says_runs_new_km_and_osm():
    r = judge([run(*TODAY)] * 25, osm=[osm_route(*TODAY)])

    assert rpc.note(r) == (
        f"25 of 25 runs (100%), {r['new_km']} km of new streets; "
        "OSM 7 (edited 2026-12-01), 100% of the new streets"
    )
