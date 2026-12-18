"""scripts/ide_route_paths.py: the IDE's 2026 layers into route_paths.geojson."""

import importlib.util
import itertools
import json
import random
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location(
    "ide_route_paths", ROOT / "scripts" / "ide_route_paths.py"
)
ide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ide)

# Four blocks going west along one street, ~90 m each
STREET = [
    (-58.400, -34.6),
    (-58.401, -34.6),
    (-58.402, -34.6),
    (-58.403, -34.6),
    (-58.404, -34.6),
]


def pieces(line):
    return [[a, b] for a, b in itertools.pairwise(line)]


# branch_and_direction


@pytest.mark.parametrize(
    ("props", "expected"),
    [
        ({"linea": "071", "recorrido": "B CHA", "sentido": "IDA"}, ("B CHA", "IDA")),
        ({"Name": "32 A VUELTA"}, ("A", "VUELTA")),
        ({"name": "C AEROPARQUE IDA"}, ("C AEROPARQUE", "IDA")),
        ({"linea": "029", "recorrido": "B", "sentido": "REGRESO"}, ("B", "REGRESO")),
    ],
)
def test_branch_and_direction_reads_both_ways_of_naming(props, expected):
    assert ide.branch_and_direction(props) == expected


def test_branch_and_direction_refuses_a_label_without_direction():
    with pytest.raises(ValueError, match="'32 A'"):
        ide.branch_and_direction({"Name": "32 A"})


# join


def test_join_keeps_a_single_line_as_it_is():
    assert ide.join([STREET]) == STREET


def test_join_puts_shuffled_pieces_back_in_order():
    shuffled = pieces(STREET)
    random.Random(1).shuffle(shuffled)

    line = ide.join(shuffled)

    assert line in (STREET, STREET[::-1])


def test_join_takes_pieces_drawn_either_way():
    flipped = [p[::-1] if i % 2 else p for i, p in enumerate(pieces(STREET))]

    assert ide.join(flipped) in (STREET, STREET[::-1])


def test_join_walks_a_line_that_crosses_itself_using_each_piece_once():
    # Down the street, around the block and over the same corner again
    loop = [*STREET[:3], (-58.402, -34.601), (-58.401, -34.601), (-58.401, -34.6)]
    shape = [*loop, *STREET[2:]]  # passes (-58.401, -34.6) twice
    shuffled = pieces(shape)
    random.Random(2).shuffle(shuffled)

    line = ide.join(shuffled)

    assert len(line) == len(shape)
    assert Counter(map(frozenset, pieces(line))) == Counter(
        map(frozenset, pieces(shape))
    )


def test_join_refuses_pieces_that_do_not_touch():
    apart = [STREET[:2], [(-58.5, -34.7), (-58.51, -34.7)]]

    with pytest.raises(ValueError, match="loose ends"):
        ide.join(apart)


# orient


def test_orient_keeps_a_line_that_runs_from_the_first_stop():
    assert ide.orient(STREET, STREET[0], STREET[-1]) == STREET


def test_orient_turns_a_line_that_runs_the_other_way():
    assert ide.orient(STREET[::-1], STREET[0], STREET[-1]) == STREET


def test_orient_refuses_when_neither_way_is_clearly_closer():
    middle = STREET[2]

    with pytest.raises(ValueError, match="which way"):
        ide.orient(STREET, middle, middle)


# The hand-made tables


def test_every_mapped_branch_has_both_directions_once():
    for number, branch in ide.MAPPING:
        directions = [
            d for (n, b, _), d in ide.DIRECTIONS.items() if (n, b) == (number, branch)
        ]
        assert sorted(directions) == [0, 1], (number, branch)


def test_no_gtfs_branch_gets_two_ide_branches():
    targets = [gtfs for gtfs, _, _ in ide.MAPPING.values()]

    assert len(targets) == len(set(targets))


def test_a_branch_is_either_mapped_or_skipped():
    assert not ide.MAPPING.keys() & ide.SKIPPED.keys()
    assert {(n, b) for n, b, _ in ide.DIRECTIONS} == ide.MAPPING.keys()


def test_every_mapping_says_how_sure_it_is():
    assert {c for _, c, _ in ide.MAPPING.values()} <= {"strong", "likely"}


# merge and dumps


def feature(name, direction, source):
    return {
        "type": "Feature",
        "geometry": {
            "type": "LineString",
            "coordinates": [[-58.4, -34.6], [-58.5, -34.6]],
        },
        "properties": {
            "route_short_name": name,
            "direction_id": direction,
            "source": source,
        },
    }


def test_merge_replaces_the_old_ide_paths_and_keeps_the_rest():
    old = [
        feature("71A", 0, "ide_2026"),
        feature("67A", 0, "traces"),
        feature("9A", 1, "ide_2026"),
    ]
    new = [feature("71A", 0, "ide_2026")]

    merged = ide.merge(old, new)

    assert [
        (f["properties"]["route_short_name"], f["properties"]["source"]) for f in merged
    ] == [
        ("67A", "traces"),
        ("71A", "ide_2026"),
    ]


def test_merge_lets_the_ide_win_over_traces_for_the_same_branch():
    merged = ide.merge([feature("29A", 1, "traces")], [feature("29A", 1, "ide_2026")])

    assert [f["properties"]["source"] for f in merged] == ["ide_2026"]


def test_dumps_writes_one_feature_per_line_and_valid_geojson():
    features = [feature("29A", 0, "ide_2026"), feature("29A", 1, "ide_2026")]

    text = ide.dumps(features)

    assert json.loads(text) == {"type": "FeatureCollection", "features": features}
    assert len(text.splitlines()) == 4
