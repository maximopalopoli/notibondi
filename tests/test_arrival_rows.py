"""The arrivals as the panel shows them: one row per line and direction."""

from notibondi.arrival_rows import group_rows
from notibondi.line_colors import number_chips
from notibondi.schedules import Arrival


def bus(line: str, minutes: int, direction_id: int = 0, headsign: str = "a Retiro"):
    return Arrival(
        line=line, headsign=headsign, minutes=minutes, direction_id=direction_id
    )


def summary(rows):
    return [(r.arrival.line, r.arrival.minutes, r.later, r.first) for r in rows]


def test_a_line_that_comes_three_times_is_one_row():
    rows = group_rows(
        [(bus("108A", 5), None), (bus("108A", 13), None), (bus("108A", 27), None)]
    )

    assert summary(rows) == [("108A", 5, [13, 27], True)]


def test_two_buses_in_the_same_minute_are_said_once():
    rows = group_rows(
        [(bus("46A", 2), None), (bus("46A", 2), None), (bus("46A", 14), None)]
    )

    assert summary(rows) == [("46A", 2, [14], True)]


def test_only_two_later_buses():
    rows = group_rows([(bus("60", m), None) for m in (1, 5, 9, 14)])

    assert summary(rows) == [("60", 1, [5, 9], True)]


def test_each_direction_and_line_has_its_own_row_in_order():
    rows = group_rows(
        [
            (bus("60", 2), None),
            (bus("152A", 4), None),
            (bus("60", 6, direction_id=1, headsign="a Escobar"), None),
            (bus("60", 9), None),
        ]
    )

    assert summary(rows) == [
        ("60", 2, [9], True),
        ("152A", 4, [], False),
        ("60", 6, [], False),
    ]


def test_the_main_bus_is_the_first_you_can_catch():
    # 7 min walking: the one in 3 is gone, the one in 10 is the one
    rows = group_rows([(bus("60", 3), -4), (bus("60", 10), 3), (bus("60", 20), 13)])

    assert summary(rows) == [("60", 10, [20], True)]
    assert rows[0].leave == 3


def test_a_line_you_cant_catch_stays_in_grey_and_isnt_first():
    rows = group_rows([(bus("60", 2), -5), (bus("152A", 8), 1)])

    assert summary(rows) == [("60", 2, [], False), ("152A", 8, [], True)]
    assert not rows[0].reachable


def test_nothing_is_first_if_you_cant_catch_anything():
    rows = group_rows([(bus("60", 2), -5)])

    assert [r.first for r in rows] == [False]


def test_a_bus_of_unknown_branch_is_its_own_row():
    unsure = Arrival(
        line="152", headsign="", minutes=3, source="realtime", branch_known=False
    )

    rows = group_rows([(unsure, None), (bus("152A", 5), None)])

    assert [r.arrival.line for r in rows] == ["152", "152A"]


def test_no_arrivals_no_rows():
    assert group_rows([]) == []


# The chips of a stop's panel: one per number


def test_the_branches_of_a_number_are_one_chip():
    lines = ["96A", "96B", "96C", "46A", "88I"]

    assert number_chips(lines) == [("96", False), ("46", False), ("88", False)]


def test_the_current_line_keeps_its_branch():
    assert number_chips(["96A", "96G", "46A"], "96G") == [("96G", True), ("46", False)]


def test_a_line_without_a_number_stays_as_it_is():
    assert number_chips(["Expreso", "60"]) == [("Expreso", False), ("60", False)]
