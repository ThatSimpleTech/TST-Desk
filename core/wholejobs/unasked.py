"""What the engine does without being asked, by its clock: how often two engines do it.

How many pings a window gets in a job is a matter of chance. But so many in so long a time leave
only few answers to the question how far apart they are; so with the other things here. Two
engines differ when no one answer fits both. A job that is over soon says little, a long one much.
"""

from __future__ import annotations

from collections.abc import Iterator

from .taken import Row, Taken

#: From at least to at most so many seconds.
Bounds = tuple[float, float]
_ANY: Bounds = (0.0, float("inf"))
#: A busy computer makes everything later: two times are the same when they are this near.
_NEAR = 1.25
#: Questions of a window that are answered with the list of chats.
_FOR_THE_LIST = {
    *("list_sessions", "rename_session", "set_session_star", "archive_session"),
    *("delete_session", "move_session"),
}


def unasked(one: Taken, other: Taken) -> Iterator[tuple[str, str]]:
    """Where the two differ in what nobody asked for, and how."""
    yield from _apart("the pings", "one comes every", _pings(one), _pings(other))
    told = "after a start it comes in"
    yield from _apart("the clock's look at the models", told, _looks(one), _looks(other))
    for name in one.windows.keys() & other.windows.keys():
        first, second = _pushed(one.windows[name]), _pushed(other.windows[name])
        if max(first, second) > 2 * min(first, second) + 3:
            yield (
                f"window {name}, the list of chats",
                f"came {first} times without a question in the first, {second} times in the second",
            )


def _apart(what: str, told: str, one: Bounds, other: Bounds) -> Iterator[tuple[str, str]]:
    if one[0] > _NEAR * other[1] or other[0] > _NEAR * one[1]:
        yield what, f"{told} {_seconds(one)} in the first, {_seconds(other)} in the second"


def _seconds(bounds: Bounds) -> str:
    low, high = bounds
    return f"{low:.1f} s or more" if high == float("inf") else f"{low:.1f} to {high:.1f} s"


def _within(all_of_them: list[Bounds]) -> Bounds:
    """What fits every one of them; the last word has the one that says at least."""
    low = max((b[0] for b in all_of_them), default=0.0)
    return low, max(low, min((b[1] for b in all_of_them), default=float("inf")))


def _pings(taken: Taken) -> Bounds:
    """How far apart the pings are: n of them in a line that was there for so long."""
    found = []
    for rows in taken.windows.values():
        for line in _lines(rows):
            long, n = line[-1].at - line[0].at, sum(row.kind == "ping" for row in line)
            found.append((long / (n + 1), long / (n - 1) if n > 1 else float("inf")))
    return _within(found)


def _lines(rows: list[Row]) -> Iterator[list[Row]]:
    """The rows of each time the window was connected, from the engine's welcome on."""
    line: list[Row] = []
    for row in rows:
        if row.kind == "hello_ack":
            line = [row]
        elif line:
            line.append(row)
        if line and row.who == "connection":
            yield line
            line = []
    if line:
        yield line


def _looks(taken: Taken) -> Bounds:
    """How long after a start the engine asks for the models by itself."""
    if taken.span is None:
        return _ANY
    ends = [*taken.starts[1:], taken.span.ended - taken.span.began]
    found = []
    for start, end in zip(taken.starts, ends, strict=False):
        first = next((at - start for at in taken.clock_asked if start < at < end), None)
        found.append((end - start, float("inf")) if first is None else (first, first))
    return _within(found)


def _pushed(rows: list[Row]) -> int:
    """How many lists of chats came that the window did not ask for."""
    lists = sum(row.kind == "session_list" for row in rows)
    return max(0, lists - sum(row.who == "window" and row.kind in _FOR_THE_LIST for row in rows))
