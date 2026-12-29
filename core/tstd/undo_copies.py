"""The other copies of a repository, which an undo of its ``.git`` must not set back (TD-5585).

Other chats may be at work in them. What git keeps for a copy lies in the one
``.git`` that they share: a folder in ``worktrees``, and the branch that the
copy stands on.

A command may have ruined just that. Then a copy whose folder is still there
counts as it was at the last point before, not as it was when the chat that
undoes began.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial

from .undo_git import branch_ref, commit_of
from .undo_index import Row
from .undo_view import View

#: Later than every point.
_NOW = sys.maxsize


@dataclass(frozen=True)
class Copy:
    """One other copy: its folder in ``.git``, its branch and that one's commit.

    ``point`` is the last one at which all of it was there; None when it is
    there now.
    """

    record: bytes
    ref: bytes | None
    commit: bytes | None
    point: int | None


def copies_of(view: View, top: bytes, git: bytes, since: Sequence[Row]) -> list[Copy]:
    """The other copies of the repository *git* that are there now.

    *since* are the changes since the point that is gone back to, oldest first.
    """
    start = git + b"/worktrees/"
    found: dict[bytes, int | None] = {}
    for row in since:
        name, _, rest = row.path.removeprefix(start).partition(b"/")
        if row.path.startswith(start) and rest == b"gitdir" and row.after is None:
            place = view.content_at(row.point - 1, row.path)
            # Where its folder is gone too, the copy was given up.
            if place and os.path.lexists(os.path.join(top, start + name, place.strip())):
                found[name] = row.point - 1
    for path in view.index.below(start[:-1]):
        found[path[len(start) :].partition(b"/")[0]] = None
    copies = []
    for name, point in sorted(found.items()):
        read = partial(view.content_at, _NOW if point is None else point)
        ref = branch_ref(read, start + name)
        copies.append(Copy(start + name, ref, commit_of(read, git, ref) if ref else None, point))
    return copies


__all__ = ["Copy", "copies_of"]
