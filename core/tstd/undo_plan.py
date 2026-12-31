"""What "Restore files to here" does with the undo store: the plan, and doing it (TD-5585).

The plan is what the dialog shows: every file that is not as it was at the
message, who changed it, and whether it goes back by itself or only when the
person ticks it. This chat's own changes go back by themselves. A file that
another chat or the person changed, or where it isn't certain, is named and
stays. In a file that both the agent and somebody else changed, the agent's
part is taken out and the rest stays (:mod:`tstd.undo_words`).

No word of theirs goes without a tick. What the agent removed, or moved
elsewhere, comes back at its old place as they had left it. Where that can't
be, the file that holds their words now stays (:mod:`tstd.undo_held`).

The plan is made again before anything is written: when a file changed since
the person saw it, nothing is. One that changes after that stays, and is named.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

from .data_writes import write_off_loop
from .file_rewind import git_env
from .file_rewind_log import RewindError
from .git_raw import run_git, temp_index
from .restore_diff import DiffText, diff_of, is_name_only
from .undo_calls import Anchor
from .undo_held import Outcome, Whose
from .undo_steps import (
    OTHERS,
    OWN,
    Step,
    surely_ours,
    took_words,
    words_before,
    words_of,
    words_of_others,
)
from .undo_store import CannotPutBack, PointGone, PutBack, UndoStore
from .undo_view import Change, GitState
from .undo_who import By
from .undo_words import Inseparable, is_mixed, took_away, without_own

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

    ``asks``: it stays unless the person ticks it. When others changed it too,
    ``merged`` is the file with only the agent's part taken out, or ``before``
    the look before which it was as they had left it. ``keeps_others``: all that
    they changed in it is there then.
    """

    change: Change
    asks: bool
    merged: bytes | None = None
    before: int | None = None
    keeps_others: bool = False

    @property
    def path(self) -> str:
        return self.change.path

    @property
    def older(self) -> bool:
        """Whether it goes back to how it was at the message."""
        return self.merged is None and self.before is None

    @property
    def lost(self) -> str | None:
        """Why the file can't come back at all."""
        return self.change.lost if self.older else None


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
    seen: int  # the point that shows the project as the plan knows it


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
        found = [await _file(anchor, seen.now, change) for change in seen.changes]
        files = await asyncio.to_thread(
            _keep_words, anchor, seen.now, [file for file in found if file is not None]
        )
        diff = await asyncio.to_thread(_diff, anchor, seen.now, files)
        git = tuple(await _repositories(anchor, seen.now, seen.git))
    except PointGone as e:
        raise GONE from e
    plan_id = _id_of(anchor, files, git)
    return UndoPlan(plan_id, tuple(files), diff, seen.not_covered, git, seen.now)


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
    return UndoDone(await put_back(anchor, chat, seq, plan, chosen, folders), left)


async def put_back(
    anchor: Anchor,
    chat: str,
    seq: int,
    plan: UndoPlan,
    files: Sequence[UndoFile],
    git: Sequence[str] = (),
) -> PutBack:
    """*files* of the *plan* that was just made go back, and the repositories *git*."""
    whole = [f.path for f in files if f.older]
    merged = {f.path: f.merged for f in files if f.merged is not None}
    before = {f.path: f.before for f in files if f.before is not None}

    def write() -> PutBack:
        return anchor.store.put_back(
            *(chat, seq, anchor.point, whole),
            merged=merged,
            before=before,
            git=git,
            seen=plan.seen,
        )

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
    changes = store.changed(start, now, undone=True)
    if store.slow and changes:  # only what is known to have changed is looked at here
        now = _point(store, chat, seq, [c.path for c in changes])
        changes = store.changed(start, now, undone=True)
    return _Seen(now, changes, store.not_covered(start), store.git_states(start, now))


def _point(store: UndoStore, chat: str, seq: int, paths: list[str] | None = None) -> int:
    now = store.point(chat, seq, "look", "", paths)
    if now is None:
        why = store.why_off() or "it failed"
        raise RewindError("rewind_failed", f"The undo can't look at the project now: {why}.")
    return now


async def _file(anchor: Anchor, now: int, change: Change) -> UndoFile | None:
    """What going back does to one file; None when that is nothing."""
    parts = set(change.parts)
    if change.by in OWN:
        return UndoFile(change, asks=False)
    as_now = None if change.as_it_was else UndoFile(change, asks=True)
    if (
        change.kind == "folder"
        or parts <= OTHERS
        or (parts == {"unsure"} and change.how != "removed")
    ):
        return as_now
    store, start = anchor
    steps = await asyncio.to_thread(store.steps, start, now, change.path)
    if took_away(steps):
        return await _as_they_left_it(store, change, steps) or as_now
    if not parts & OTHERS:
        return as_now
    less = await _less_ours(change, steps) if change.kind == "file" else None
    if less is None and (last := took_words(steps)) is not None:
        less = await _as_before(store, change, steps, last, asks=True)
    return less or as_now


async def _less_ours(change: Change, steps: Sequence[Step]) -> UndoFile | None:
    """A file that is there without the agent's part; None when that can't be told, or is
    all there is, or is gone already."""
    sure = is_mixed(change.parts)
    try:
        text = await without_own(steps, git_env(), unsure_too=not sure)
    except Inseparable:
        return None
    if text is None or text == steps[-1].after:
        return None
    return _with(change, steps, text, asks=not sure)


async def _as_they_left_it(
    store: UndoStore, change: Change, steps: Sequence[Step]
) -> UndoFile | None:
    """A file that this chat removed, or moved elsewhere: with what the others wrote in it.

    None when it isn't kept, or when they had no part in it at the end.
    """
    last = len(steps) - 1
    try:
        text = await without_own(
            [*surely_ours(steps[:-1]), replace(steps[-1], by="this")], git_env()
        )
    except Inseparable:
        pass
    else:
        if text is None:
            return None
        if text != steps[-1].before:
            return _with(change, steps, text, asks=False)
    return await _as_before(store, change, steps, last, asks=False)


def _with(change: Change, steps: Sequence[Step], text: bytes, *, asks: bool) -> UndoFile:
    keeps = words_of_others(steps) <= words_of(text)
    return UndoFile(change, asks=asks, merged=text, keeps_others=keeps)


async def _as_before(
    store: UndoStore, change: Change, steps: Sequence[Step], step: int, *, asks: bool
) -> UndoFile | None:
    """The file as it was before one of its *steps*; None when that isn't kept."""
    point = steps[step].point
    kept = await asyncio.to_thread(store.look, point, change.path, before=True)
    if kept is None or kept.lost is not None:
        return None
    keeps = words_of_others(steps) <= words_before(steps[step])
    return UndoFile(change, asks=asks, before=point, keeps_others=keeps)


def _keep_words(anchor: Anchor, now: int, files: Sequence[UndoFile]) -> list[UndoFile]:
    """Have each file stay with which something of others would go, and name them with it."""
    store, start = anchor
    outcomes = [
        Outcome(
            f.path,
            *(f.asks or f.lost is not None, f.merged, f.before),
            *(f.change.parts, f.change.chats),
        )
        for f in files
    ]
    held = store.held_for_others(start, now, outcomes)
    return [_held(f, held[f.path]) if f.path in held else f for f in files]


def _held(file: UndoFile, whose: Whose) -> UndoFile:
    theirs: list[By] = sorted(whose.by - OWN) or ["unsure"]
    change = replace(
        file.change,
        by="unsure",
        parts=(*theirs, *file.change.parts),
        chats=tuple(sorted({*file.change.chats, *whose.chats})),
    )
    return replace(file, change=change, asks=True, keeps_others=False)


def _diff(anchor: Anchor, now: int, files: Sequence[UndoFile]) -> DiffText:
    """From how each file will be to how it is; those that go back by themselves first."""
    store, start = anchor

    def small(point: int, path: str, *, before: bool = False) -> bytes | None:
        kept = store.look(point, path, before=before)
        if kept is None or kept.kind != "file" or kept.size > DiffText.MAX_FILE_BYTES:
            return None
        return store.read(point, path, before=before)

    text = DiffText()
    for file in sorted(files, key=lambda f: f.asks):
        path, change = file.path, file.change
        if change.kind != "file" or is_name_only(path) or text.cut:
            continue
        then = file.merged
        if file.before is not None:
            then = small(file.before, path, before=True)
        elif then is None:
            then = small(start, path)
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
    rows += [(f.path, f.change.mark, f.asks, f.merged, f.before) for f in files]
    rows += [(r.state.folder, r.state.branch, r.state.commit) for r in git]
    return hashlib.sha256(repr(rows).encode("utf-8", "surrogatepass")).hexdigest()[:20]


__all__ = ["Repository", "UndoDone", "UndoFile", "UndoPlan", "apply_undo", "plan_undo", "put_back"]
