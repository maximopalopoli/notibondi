"""scripts/approve_route_paths.py: review the candidates, write the approved."""

import importlib.util
import sys
from pathlib import Path

import pytest

from notibondi.route_paths import PROPERTIES, load_route_paths

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "approve_route_paths", ROOT / "scripts" / "approve_route_paths.py"
)
arp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(arp)

LINE = [[-58.40, -34.60], [-58.41, -34.60], [-58.42, -34.61]]


def ide(branch, d):
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": LINE},
        "properties": {
            "route_short_name": branch,
            "direction_id": d,
            "source": "ide_2026",
            "confidence": "strong",
            "checked_on": "2026-12-18",
            "note": "observ:linea29, A IDA",
        },
    }


def candidate(branch, d, status="candidate", source="traces_osm"):
    return {
        "type": "Feature",
        "geometry": {
            "type": "GeometryCollection",
            "geometries": [
                {"type": "LineString", "coordinates": LINE},
                {"type": "MultiPoint", "coordinates": LINE[1:]},
            ],
        },
        "properties": {
            "route_short_name": branch,
            "direction_id": d,
            "source": source if status == "candidate" else None,
            "confidence": "strong",
            "checked_on": "2026-12-18",
            "note": "25 of 25 runs (100%), 1.2 km of new streets",
            "status": status,
            "new_km": 1.2,
            "osm_id": 7,
        },
    }


def traces(branch, d):
    return arp.approved_feature(candidate(branch, d), "")


def csv_file(tmp_path, text):
    path = tmp_path / "approved.csv"
    path.write_text("route_short_name,direction_id,note\n" + text)
    return path


# The approval list


def test_read_approved_keeps_the_reviewers_note(tmp_path):
    path = csv_file(tmp_path, '67A,0,\n67A,1,"Mirado en Street View, ok"\n')
    assert arp.read_approved(path) == {
        ("67A", 0): "",
        ("67A", 1): "Mirado en Street View, ok",
    }


def test_the_approval_list_in_git_reads():
    arp.read_approved(arp.APPROVED)


@pytest.mark.parametrize(
    "rows", ["67A,2,\n", ",0,\n", "67A,0,\n67A,0,again\n"], ids=["dir", "name", "twice"]
)
def test_read_approved_refuses_bad_rows(tmp_path, rows):
    with pytest.raises(ValueError, match="line"):
        arp.read_approved(csv_file(tmp_path, rows))


# Writing route_paths.geojson


def test_approved_feature_is_what_route_paths_loads(tmp_path):
    f = arp.approved_feature(candidate("67A", 1), "Ok en Street View")
    assert f["geometry"] == {"type": "LineString", "coordinates": LINE}
    assert set(f["properties"]) == PROPERTIES
    assert f["properties"]["note"].endswith("new streets. Ok en Street View")
    path = tmp_path / "route_paths.geojson"
    path.write_text(arp.dumps([f]))
    [loaded] = load_route_paths(path)
    assert (loaded.route_short_name, loaded.source) == ("67A", "traces_osm")


def test_merge_keeps_the_ide_and_adds_the_approved():
    current = [ide("29A", 0)]
    candidates = [candidate("67A", 0), candidate("67A", 1)]
    features = arp.merge(current, candidates, {("67A", 1): ""})
    assert [arp.key(f) for f in features] == [("29A", 0), ("67A", 1)]
    assert features[0] == ide("29A", 0)


def test_merge_drops_traces_paths_taken_out_of_the_list():
    current = [ide("29A", 0), traces("67A", 0), traces("67A", 1)]
    features = arp.merge(current, [candidate("67A", 0)], {("67A", 0): ""})
    assert [arp.key(f) for f in features] == [("29A", 0), ("67A", 0)]


def test_merge_sorts_like_the_ide_script():
    features = arp.merge(
        [ide("29A", 0)], [candidate("100A", 0), candidate("9A", 0)],
        {("9A", 0): "", ("100A", 0): ""},
    )  # fmt: skip
    assert [arp.key(f)[0] for f in features] == ["100A", "29A", "9A"]


def test_merge_names_every_problem_of_the_list():
    candidates = [candidate("67A", 0), candidate("91A", 0, status="osm_disagrees")]
    approved = {("29A", 0): "", ("91A", 0): "", ("5A", 1): "", ("67A", 0): ""}
    with pytest.raises(ValueError) as e:
        arp.merge([ide("29A", 0)], candidates, approved)
    assert str(e.value).splitlines() == [
        "29A 0: already has a ide_2026 path, which wins",
        "91A 0: is osm_disagrees, not a candidate",
        "5A 1: not among the candidates",
    ]


# The review map


def test_thin_keeps_the_ends_and_a_point_every_few_metres():
    # 100 points 1 m apart, along a street
    line = [(-58.4 + i / 92_000, -34.6) for i in range(100)]
    out = arp.thin(line, metres=15)
    assert out[0] == [-58.4, -34.6] and out[-1] == [round(line[-1][0], 5), -34.6]
    assert 6 <= len(out) <= 9


def test_review_data_puts_candidates_first_and_brings_every_line():
    candidates = [
        candidate("91A", 0, status="osm_disagrees"),
        candidate("67A", 0),
        candidate("1A", 0, status="no_new_streets"),
    ]
    old = {("67A", 0): [LINE]}
    osm = {7: [LINE]}
    cases = arp.review_data(candidates, old, [ide("67A", 0)], osm, {("67A", 0): "ok"})
    assert [(c["b"], c["status"]) for c in cases] == [
        ("67A", "candidate"),
        ("91A", "osm_disagrees"),
    ]
    c = cases[0]
    assert c["ide"] and c["approved"] == "ok"
    assert c["old"] == [LINE] and c["osm"] == [LINE] and c["ide_path"] == LINE
    assert c["path"] == LINE and c["new"] == LINE[1:]
    assert cases[1]["old"] == [] and cases[1]["approved"] is None


def test_the_template_has_the_place_for_the_data():
    assert arp.TEMPLATE.read_text().count("/*DATA*/[]") == 1
