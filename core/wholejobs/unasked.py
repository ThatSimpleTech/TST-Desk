"""What the engine does without being asked, by its clock: how often two engines do it.

How many pings a window gets in a job is a matter of chance. But so many in so long a time leave
only few answers to the question how far apart they are; so with the other things here. Two
engines differ when no one answer fits both. A job that is over soon says little, a long one much.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import partial
from itertools import pairwise

from .steady import MESSAGES_PUSHED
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
        yield from _times(f"window {name}, the list of chats", _pushed, one, other, name)
        for kind in MESSAGES_PUSHED:
            count = partial(_unasked, kind)
            yield from _times(f"window {name}, the {kind}", count, one, other, name)


def _times(
    what: str, count: Callable[[list[Row]], int], one: Taken, other: Taken, name: str
) -> Iterator[tuple[str, str]]:
    first, second = count(one.windows[name]), count(other.windows[name])
    if max(first, second) > 2 * min(first, second) + 3:
        yield (
            what,
            f"came {first} times without a question in the first, {second} times in the second",
        )


def still_at_work(one: Taken, other: Taken) -> Iterator[str]:
    """Windows to which only one of the two left a chat at work that was not.

    Told and not judged. Today's engine sends no list when a turn ends well, so in most jobs the
    last one is from the middle of the turn and says "at work", in every run. When it does send
    one at the end, it looks a moment later whether the chat is at work, and on a busy computer
    the turn's last steps take longer than that. In a job here and there that is chance. In most
    of them it is an engine that tells the end of the work in another way.
    """
    for name in sorted(one.windows.keys() & other.windows.keys()):
        first, second = (_left_at_work(taken, name) for taken in (one, other))
        if first != second:
            yield (
                f"the last list that window {name} was sent unasked says that a chat is at work "
                f"which is not, only in {'the first' if first else 'the second'}"
            )


def _left_at_work(taken: Taken, name: str) -> bool:
    before, last = taken.lists(taken.windows[name])
    if not (before and last):
        return False
    now = {row["session_id"]: row.get("busy") for row in last["sessions"]}
    return any(
        row.get("busy") and now.get(row["session_id"]) is False for row in before["sessions"]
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
    """How far apart the pings are.

    At least as far as a line had to wait for one, from its beginning, from the one before or to
    its end. And no farther than would let so many come while the line was there: not told by the
    times between them, for a window that reads late gets several at once.
    """
    found = []
    for rows in taken.windows.values():
        for line in _lines(rows):
            pings = [row.at for row in line if row.kind == "ping"]
            times = [line[0].at, *pings, line[-1].at]
            most = (times[-1] - times[0]) / (len(pings) - 1) if len(pings) > 1 else float("inf")
            found.append((max(b - a for a, b in pairwise(times)), most))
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


def _unasked(kind: str, rows: list[Row]) -> int:
    """How many messages of this kind came that are no answer to a question of the window's."""
    return sum(row.kind == kind for row in rows) - len(Taken.answers(rows, kind))
