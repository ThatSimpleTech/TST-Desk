"""The undo store's upkeep, for all projects of a data folder at once (TD-5585)."""

from __future__ import annotations

import os
from pathlib import Path

from .undo_pack import disk_use
from .undo_room import FOLDER_NAME
from .undo_store import KEEP_DAYS, close_all, stores_of


def size_of_all(data_dir: Path) -> int:
    """Bytes on the disk that undo takes for all projects together."""
    return disk_use(data_dir / FOLDER_NAME)


def free_up_all(data_dir: Path, older_than_days: float = 0) -> int:
    """Forget the points older than that in every project, by default all.

    How many bytes it gave back. A project whose folder is gone goes with its
    last point.
    """
    before = size_of_all(data_dir)
    for store in stores_of(data_dir):
        store.free_up(older_than_days)
        if not os.path.isdir(store.top) and store.is_empty():
            store.forget()
    return max(0, before - size_of_all(data_dir))


def expire(data_dir: Path) -> int:
    """Forget what is older than :data:`~tstd.undo_store.KEEP_DAYS`. Once a day is enough."""
    return free_up_all(data_dir, KEEP_DAYS)


__all__ = ["close_all", "expire", "free_up_all", "size_of_all"]
