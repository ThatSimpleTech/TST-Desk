"""Two states of a big file for each message, and not one for each command (TD-5585).

A database of some gigabytes that every command of an agent writes into would
fill the disk within one message. So of a file of
:data:`~tstd.undo_big.BIG_BYTES` or more the undo keeps how it was at the last
message, and how it is now. What lay between is named as not kept
(``between``). Smaller files keep every state.
"""

from __future__ import annotations

from collections.abc import Sequence

from . import undo_big
from .undo_index import Index, Row
from .undo_pack import BIG, NOT_KEPT
from .undo_room import Held


def drop_between(index: Index, held: Held, point: int, changes: Sequence[Row]) -> set[int]:
    """Take the contents out of the index that *changes* made ones in between.

    Call it in the transaction that enters *point*. Returns their numbers: the
    files themselves go afterwards.
    """
    stop: int | None = None
    gone = set()
    for row in changes:
        if row.before is None or row.before.obj[:1] != BIG:
            continue
        number = int(row.before.obj[1:])
        if held.big.size(number) < undo_big.BIG_BYTES:
            continue
        stop = index.last_stop(point) if stop is None else stop
        if index.only_between(row.path, row.before.obj, stop):
            instead = NOT_KEPT + f"between {held.big.mark(number)}".encode()
            index.not_kept(row.path, row.before.obj, instead)
            gone.add(number)
    return gone


__all__ = ["drop_between"]
