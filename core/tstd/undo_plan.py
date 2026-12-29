"""What "Restore files to here" does with the undo store: the plan, and doing it (TD-5585).

The plan is what the dialog shows: every file that is not as it was at the
message, who changed it, and whether it goes back by itself or only when the
person ticks it. This chat's own changes go back by themselves. A file that
another chat or the person changed, or where it isn't certain, is named and
stays. In a file that both the agent and somebody else changed, the agent's
part is taken out and the rest stays (:mod:`tstd.undo_words`).

The plan is made again before anything is written: when a file changed since
the person saw it, nothing is.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from .data_writes import write_off_loop
from .file_rewind import git_env
from .file_rewind_log import RewindError
from .git_raw import run_git, temp_index
from .restore_diff import DiffText, diff_of, is_name_only
from .undo_calls import Anchor
from .undo_store import CannotPutBack, PointGone, PutBack, UndoStore
from .undo_view import Change, GitState
from .undo_words import OTHERS, OWN, Inseparable, is_mixed, without_own

GONE = RewindError(
    "restore_gone",
    "What was kept for this is gone: it was freed up, or it is older than 30 days.",
)
STALE = RewindError(
    "restore_stale",
    "The files changed since the preview. Look at the new preview before restoring.",
)


@dataclass(frozen=True)
class UndoFile:
    """One file or folder of the plan.

    ``asks``: it stays unless the person ticks it. ``merged`` is the file with
    only the agent's part taken out, when others changed it too.
    """

    change: Change
    asks: bool
    merged: bytes | None = None

    @property
    def path(self) -> str:
        return self.change.path

    @property
    def lost(self) -> str | None:
        """Why the file can't come back at all."""
        return self.change.lost if self.merged is None else None


@dataclass(frozen=True)
class Repository:
    """A ``.git`` that is not as it was; how many commits go and come back, when git can tell."""

    state: GitState
    gone: int = 0
    back: int = 0


@dataclass(frozen=True)
class UndoPlan:
    plan_id: str
    files: tuple[UndoFile, ...]
    diff: DiffText
    not_covered: Mapping[str, str]
    git: tuple[Repository, ...]


class UndoDone(NamedTuple):
    put_back: PutBack | None
    left_alone: tuple[str, ...]


class _Seen(NamedTuple):
    now: int
    changes: list[Change]
    not_covered: dict[str, str]
    git: list[GitState]


async def plan_undo(anchor: Anchor, chat: str, seq: int) -> UndoPlan:
    """What going back to *anchor* changes. Writes nothing into the project."""
    try:
        seen = await write_off_loop(_look, anchor, chat, seq)
        files = [await _file(anchor, seen.now, change) for change in seen.changes]
        diff = await asyncio.to_thread(_diff, anchor, seen.now, files)
        git = tuple(await _repositories(anchor, seen.now, seen.git))
    except PointGone as e:
        raise GONE from e
    return UndoPlan(_id_of(anchor, files, git), tuple(files), diff, seen.not_covered, git)


async def apply_undo(
    anchor: Anchor, chat: str, seq: int, plan_id: str, ticked: Sequence[str], git: Sequence[str]
) -> UndoDone:
    """Do what the person saw and ticked. *git* names the repositories that go back too."""
    plan = await plan_undo(anchor, chat, seq)
    if plan.plan_id != plan_id:
        raise STALE
    can = [f for f in plan.files if f.lost is None]
    chosen = [f for f in can if not f.asks or f.path in ticked]
    left = tuple(f.path for f in can if f.asks and f.path not in ticked)
    folders = [r.state.folder for r in plan.git if r.state.folder in git]
    if not chosen and not folders:
        return UndoDone(None, left)
    return UndoDone(await put_back(anchor, chat, seq, chosen, folders), left)


async def put_back(
    anchor: Anchor, chat: str, seq: int, files: Sequence[UndoFile], git: Sequence[str] = ()
) -> PutBack:
    """*files* of a plan that was just made go back, and the repositories *git*."""
    whole = [f.path for f in files if f.merged is None]
    merged = {f.path: f.merged for f in files if f.merged is not None}

    def write() -> PutBack:
        return anchor.store.put_back(chat, seq, anchor.point, whole, merged=merged, git=git)

    try:
        return await write_off_loop(write)
    except PointGone as e:
        raise GONE from e
    except CannotPutBack as e:
        raise RewindError(
            "rewind_failed",
            f"Nothing was put back: the files as they are now could not be kept first ({e}).",
        ) from e


def _look(anchor: Anchor, chat: str, seq: int) -> _Seen:
    store, start = anchor
    now = _point(store, chat, seq)
    changes = store.changed(start, now)
    if store.slow and changes:  # only what is known to have changed is looked at here
        now = _point(store, chat, seq, [c.path for c in changes])
        changes = store.changed(start, now)
    return _Seen(now, changes, store.not_covered(start), store.git_states(start, now))


def _point(store: UndoStore, chat: str, seq: int, paths: list[str] | None = None) -> int:
    now = store.point(chat, seq, "look", "", paths)
    if now is None:
        why = store.why_off() or "it failed"
        raise RewindError("rewind_failed", f"The undo can't look at the project now: {why}.")
    return now


async def _file(anchor: Anchor, now: int, change: Change) -> UndoFile:
    if change.by in OWN:
        return UndoFile(change, asks=False)
    if change.kind != "file" or not is_mixed(change.parts):
        return UndoFile(change, asks=True)
    store, start = anchor
    steps = await asyncio.to_thread(store.steps, start, now, change.path)
    try:
        text = await without_own(steps, git_env())
    except Inseparable:
        return UndoFile(change, asks=True)
    is_now = b"" if steps[-1].gone else steps[-1].after
    if text is None or text == is_now:  # the agent's part is gone already, or it is all there is
        return UndoFile(change, asks=True)
    return UndoFile(change, asks=False, merged=text)


def _diff(anchor: Anchor, now: int, files: Sequence[UndoFile]) -> DiffText:
    """From how each file will be to how it is; those that go back by themselves first."""
    store, start = anchor

    def small(point: int, path: str) -> bytes | None:
        kept = store.look(point, path)
        if kept is None or kept.kind != "file" or kept.size > DiffText.MAX_FILE_BYTES:
            return None
        return store.read(point, path)

    text = DiffText()
    for file in sorted(files, key=lambda f: f.asks):
        path, change = file.path, file.change
        if change.kind != "file" or is_name_only(path) or text.cut:
            continue
        then = file.merged if file.merged is not None else small(start, path)
        if then is None and change.how != "added":
            continue
        text.add(diff_of(path, then, small(now, path), gone=change.how == "removed"))
    return text


async def _repositories(anchor: Anchor, now: int, states: Sequence[GitState]) -> list[Repository]:
    """The repositories that going back would do something to that a person knows of."""
    found = []
    for state in states:
        then, since = state.commit
        if state.branch[0] != state.branch[1] or then != since:
            gone, back = await _commits(anchor.store.folder / state.folder, then, since)
            found.append(Repository(state, gone, back))
        elif state.by not in OTHERS and await _staged_differs(anchor, now, state):
            found.append(Repository(state))
    return found


async def _commits(folder: Path, then: str | None, now: str | None) -> tuple[int, int]:
    """How many commits go, and how many come back: 0 and 0 when git can't tell."""
    if then is None or now is None or then == now:
        return 0, 0
    args = ("rev-list", "--left-right", "--count", f"{now}...{then}", "--")
    try:
        code, out, _ = await run_git(folder, *args, env=git_env())
    except OSError:  # no git on this computer
        return 0, 0
    counts = out.split()
    return (int(counts[0]), int(counts[1])) if code == 0 and len(counts) == 2 else (0, 0)


async def _staged_differs(anchor: Anchor, now: int, state: GitState) -> bool:
    """Whether more than the times in git's index differ: a look at the repository moves them."""
    if not state.only_index:
        return True
    store, start = anchor
    path = f"{state.folder}/.git/index" if state.folder else ".git/index"
    said = []
    for point in (start, now):
        data = await asyncio.to_thread(store.read, point, path)
        said.append(await _staged(store.folder / state.folder, data) if data else b"")
    return None in said or said[0] != said[1]


async def _staged(folder: Path, index: bytes) -> bytes | None:
    """What a kept index names, or None when git can't read it."""
    with temp_index("tstd-undo-index-") as path:
        await asyncio.to_thread(Path(path).write_bytes, index)
        env = {**git_env(), "GIT_INDEX_FILE": path}
        try:
            code, out, _ = await run_git(folder, "ls-files", "--stage", "-z", env=env)
        except OSError:  # no git on this computer
            return None
    return out if code == 0 else None


def _id_of(anchor: Anchor, files: Sequence[UndoFile], git: Sequence[Repository]) -> str:
    rows: list[object] = [anchor.point]
    rows += [(f.path, f.change.mark, f.asks, f.merged) for f in files]
    rows += [(r.state.folder, r.state.branch, r.state.commit) for r in git]
    return hashlib.sha256(repr(rows).encode("utf-8", "surrogatepass")).hexdigest()[:20]


__all__ = ["Repository", "UndoDone", "UndoFile", "UndoPlan", "apply_undo", "plan_undo", "put_back"]
