"""The arrivals of a stop as the panel shows them: one row per line and
direction, with its next bus big and the two after it small ("después 13 y
27 min"), so a line that comes three times doesn't fill three rows.

Only for the HTML: /api/v1/stops/{id}/arrivals keeps one entry per bus.
"""

from dataclasses import dataclass, field

from notibondi.schedules import Arrival

# The buses after the main one, in small
LATER = 2


@dataclass
class ArrivalRow:
    arrival: Arrival
    # Minutes until you must leave: None without a distance, < 0 "no llegás"
    leave: int | None
    # The minutes of the next buses of the same line and direction
    later: list[int] = field(default_factory=list)
    # The first bus you can still catch: highlighted
    first: bool = False

    @property
    def reachable(self) -> bool:
        return self.leave is None or self.leave >= 0


def group_rows(rows: list[tuple[Arrival, int | None]]) -> list[ArrivalRow]:
    """rows comes sorted by minutes, as arrivals_for returns them.

    The main bus of a line is its first one you can still catch: one you
    can't, followed by one you can, is left out (nothing to do with it).
    If you can't catch any, the first one stays, greyed out ("No llegás"),
    so the line doesn't vanish and come back while you walk.
    """
    groups: dict[tuple, list[tuple[Arrival, int | None]]] = {}
    for arrival, leave in rows:
        key = (
            arrival.line,
            arrival.direction_id,
            arrival.headsign,
            arrival.branch_known,
        )
        groups.setdefault(key, []).append((arrival, leave))

    result = []
    for buses in groups.values():
        start = next(
            (i for i, (_, leave) in enumerate(buses) if leave is None or leave >= 0),
            0,
        )
        arrival, leave = buses[start]
        # Two trips in the same minute (the schedule has some) would say
        # "2 min ... después 2 y 14": only minutes after the ones already said
        later: list[int] = []
        for a, _ in buses[start + 1 :]:
            if len(later) == LATER:
                break
            if a.minutes > (later[-1] if later else arrival.minutes):
                later.append(a.minutes)
        result.append(ArrivalRow(arrival, leave, later))

    # sorted() is stable: equal minutes keep the order arrivals_for gave
    result.sort(key=lambda row: row.arrival.minutes)
    for row in result:
        if row.reachable:
            row.first = True
            break
    return result
