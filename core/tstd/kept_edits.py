"""A copy's uncommitted files, kept while the repository's own check runs (TD-5605).

A pre-commit check often puts what is not being committed aside and brings it
back at its end. Cut off before that (the app quits, or the check's time is
over) it brings nothing back, and an hour of work that was only left out of a
merge was gone. So the files as they were are kept in the copy's own git
folder meanwhile, and put back when the check was cut. Where the app itself
was killed they are still there, and the next use of the copy looks.

A new file is kept as a second name for the same bytes, which costs nothing
however big it is; a changed one as a copy, since a check may write into it.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from collections.abc import Container, Iterable, Mapping
from pathlib import Path

from .data_writes import write_off_loop
from .git_raw import checked_git
from .worktree_results import same_file

#: In the copy's git folder: a list of the paths, and each file under its number.
FOLDER = "tst-desk-kept"
_LIST = "paths.json"


def keep(top: Path, paths: Iterable[tuple[str, bool]], kept: Path) -> None:
    """Keep each ``(path, is new)`` of *top* in the folder *kept*. Blocking."""
    half = kept.with_name(f"{FOLDER}.new")
    shutil.rmtree(half, ignore_errors=True)
    shutil.rmtree(kept, ignore_errors=True)
    half.mkdir(parents=True)
    names: list[str | None] = []
    for number, (path, new) in enumerate(paths):
        here, there = top / path, half / str(number)
        names.append(path)
        if not os.path.lexists(here):
            continue  # removed in the copy: the list without a file says so
        if here.is_dir() and not here.is_symlink():
            names[-1] = None  # a repository inside the copy: no check puts one aside
            continue
        if new:
            with contextlib.suppress(OSError):  # a file system without such names
                os.link(here, there, follow_symlinks=False)
                continue
        shutil.copy2(here, there, follow_symlinks=False)
    (half / _LIST).write_text(json.dumps(names), encoding="utf-8")
    half.rename(kept)


def put_back(top: Path, kept: Path, changed: Container[str] | None = None) -> list[str]:
    """Make the kept files of *top* what they were, and drop *kept*. Blocking.

    With *changed*, the paths that are not as last committed, only a file that
    is not among them or not there is put back: work went on since. Returns
    what was put back.
    """
    try:
        names = json.loads((kept / _LIST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    done = []
    for number, path in enumerate(names):
        if path is None:
            continue
        here, there = top / path, kept / str(number)
        exists = os.path.lexists(here)
        if changed is not None and exists and path in changed:
            continue
        if not os.path.lexists(there):
            if exists:
                here.unlink()
                done.append(path)
            continue
        if exists and same_file(here, there):
            continue
        here.parent.mkdir(parents=True, exist_ok=True)
        # A copy under another name first: the file is never half there.
        new = here.with_name(f".{number}.tst-desk-new")
        shutil.copy2(there, new, follow_symlinks=False)
        new.replace(here)
        done.append(path)
    drop(kept)
    return done


def drop(kept: Path) -> None:
    shutil.rmtree(kept, ignore_errors=True)


async def folder_for(top: Path, env: Mapping[str, str]) -> Path:
    out = await checked_git(top, "rev-parse", "--absolute-git-dir", env=env)
    return Path(os.fsdecode(out.rstrip(b"\r\n"))) / FOLDER


async def after_a_kill(top: Path, env: Mapping[str, str]) -> list[str]:
    """Put back what a check had aside when the app itself was killed."""
    from .worktree import uncommitted  # it imports the staging, which this helps

    kept = await folder_for(top, env)
    if not kept.is_dir():
        return []
    changed = frozenset(await uncommitted(top, env))
    return await write_off_loop(put_back, top, kept, changed)


__all__ = ["FOLDER", "after_a_kill", "drop", "folder_for", "keep", "put_back"]
