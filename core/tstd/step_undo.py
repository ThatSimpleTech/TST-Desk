"""Undo a goal step where there are no checkpoints (TD-5478).

The goal gate undoes a "not closer" step from the session's checkpoint
branch (TD-5466, TD-705). A workspace that is not a git repository, or a
machine with no git, has no branch. There the file tools' writes are kept
here instead: before a step first writes a file, a copy of it goes into the
chat's own data folder (never the workspace), or a mark that the step made
the file.

The rules follow the branch's:

- A file whose content is no longer what the step left was edited by hand
  since. It is left alone and named.
- A file the step made is removed, with any folders its write made.
- Only the file tools' writes are kept. What a shell command, a delegate or
  a workflow changed is named as not undone.

Only the latest step is kept. Its copies go when the next step replaces
it, when its question is answered, and when the turn ends. A step answered
not sure keeps them until its check, whose batch joins the step. Copies a
stopped turn left behind go at the next turn's first write.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shutil
import stat
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from .logging import get_logger

if TYPE_CHECKING:
    from .autonomy.checkpoint import Checkpointer
    from .session import Session

log = get_logger(__name__)

#: A file bigger than this gets no copy and is named as not undone. A copy
#: is made before each step's first write of a file, so a big one costs
#: time and disk on every step, and the file tools write text, which is
#: rarely this big. It is also where a write's diff stops (TD-604).
MAX_COPY_BYTES = 5_000_000

#: The copies' folder, inside the chat's data folder.
FOLDER = "step-undo"

_CHUNK = 1 << 20

#: Why a file got no copy.
NoCopy = Literal["large", "special", "failed"]

#: What the note calls the changes no copy covers, by tool.
_UNCOPIED = {
    "shell": "the shell commands",
    "delegate": "the delegated work",
    "workflow": "the workflow",
}


@dataclass
class _Kept:
    """One file as it was before the step.

    ``copy`` is its copy, or None: the step made it (``made`` lists the
    folders its write made, deepest first), or there is no copy
    (``no_copy`` says why, and ``stamp`` is its size and time then).
    ``left`` is the digest of the file as the step left it.
    """

    copy: Path | None = None
    made: tuple[Path, ...] = ()
    no_copy: NoCopy | None = None
    stamp: tuple[int, int] | None = None
    left: str | None = None


@dataclass(frozen=True)
class StepUndo:
    """What undoing a step from its copies did."""

    restored: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    left_alone: tuple[str, ...] = ()
    no_copy: Mapping[NoCopy, tuple[str, ...]] = field(default_factory=dict)
    failed: tuple[str, ...] = ()
    uncopied: tuple[str, ...] = ()

    @property
    def undone(self) -> list[str]:
        return [*self.restored, *self.removed]

    def why(self) -> str | None:
        """What was not undone, worded for the note.

        After an undo it is whole sentences that follow "Undone: ...", or
        None when everything was. When nothing was undone it is the reason
        that goes in "Nothing was undone (<why>)".
        """
        missed = self._missed()
        if self.undone:
            sentences = [f"Not undone: {'; '.join(missed)}."] if missed else []
            if self.uncopied:
                sentences.append(
                    f"Only the file tools' changes were undone, not what {_and(self.uncopied)} "
                    "changed: revert that by hand."
                )
            return " ".join(sentences) or None
        if self.uncopied:
            missed.append(f"what {_and(self.uncopied)} changed cannot be undone here")
        return "; ".join(missed) or "the step's file writes changed nothing"

    def _missed(self) -> list[str]:
        clauses: list[str] = []
        if self.left_alone:
            names = self.left_alone
            clauses.append(
                f"{', '.join(names)} {_was(names)} edited by hand after the step, so left alone"
            )
        large = self.no_copy.get("large", ())
        if large:
            clauses.append(
                f"{', '.join(large)} {_is(large)} over {MAX_COPY_BYTES // 1_000_000} MB, too "
                "large to keep a copy of"
            )
        special = self.no_copy.get("special", ())
        if special:
            clauses.append(f"{', '.join(special)} {_is(special)} not a plain file")
        unread = self.no_copy.get("failed", ())
        if unread:
            clauses.append(f"{', '.join(unread)} could not be copied before the step")
        if self.failed:
            clauses.append(f"{', '.join(self.failed)} could not be put back")
        return clauses


def uncopied_labels(names: Iterable[str]) -> tuple[str, ...]:
    """What the note calls the changes of the tools *names*, which no copy covers."""
    return tuple(dict.fromkeys(_UNCOPIED.get(name, f"the {name} calls") for name in names))


def _was(names: Sequence[str]) -> str:
    return "was" if len(names) == 1 else "were"


def _is(names: Sequence[str]) -> str:
    return "is" if len(names) == 1 else "are"


def _and(labels: Sequence[str]) -> str:
    return labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"


class StepPreimages:
    """The latest step's copies, for a workspace with no checkpoints.

    *enabled* says whether the goal gate asks about steps now; when it
    does not, no copy is made.
    """

    def __init__(self, session: Session, enabled: Callable[[], bool]) -> None:
        self._session = session
        self._enabled = enabled
        self._batch: dict[Path, _Kept] = {}
        self._step: dict[Path, _Kept] | None = None
        self._uncopied: tuple[str, ...] = ()
        self._swept = False
        self._used = False
        self._lock = asyncio.Lock()

    def holds_step(self) -> bool:
        """True when the latest step's file writes were kept here."""
        return self._step is not None

    async def keep(self, paths: Sequence[Path]) -> None:
        """Before a file tool writes *paths*: keep each one this batch has not written yet."""
        persist = self._session.persist_dir
        if persist is None or not self._enabled():
            return
        folder = Path(persist) / FOLDER
        async with self._lock:
            fresh = list(dict.fromkeys(p for p in paths if p not in self._batch))
            if not fresh:
                return
            # The first copy of a turn clears what a stopped turn left.
            sweep, self._swept, self._used = not self._swept, True, True
            self._batch.update(await asyncio.to_thread(_keep_all, folder, fresh, sweep))

    async def end_batch(self, uncopied: Iterable[str] | None, *, join: bool = False) -> None:
        """The batch ran. With *uncopied* (the other change tools it ran) it is the step now.

        With None it changed nothing, and what it kept is dropped. The step
        before is dropped once a new one replaces it. With *join* the batch
        joins that step instead (a not sure step's check), and *uncopied*
        names the other change tools of the whole step.
        """
        async with self._lock:
            batch, self._batch = self._batch, {}
            if uncopied is None:
                if batch:
                    await asyncio.to_thread(_drop, batch)
                return
            if not join:
                await self._drop_step()
            if batch:
                settled = await asyncio.to_thread(_settle, batch)
                if join:
                    settled = await asyncio.to_thread(_join, self._step, settled)
                self._step = settled
            if self._step is not None:
                self._uncopied = uncopied_labels(uncopied)

    async def undo(self) -> StepUndo:
        """Put the step's files back as they were before it, then drop its copies."""
        async with self._lock:
            step, self._step = self._step or {}, None
            root = Path(self._session.workspace_path)
            done = await asyncio.to_thread(_restore, step, root, self._uncopied)
            await asyncio.to_thread(_drop, step)
            return done

    async def clear(self) -> None:
        """Drop every copy: the step was answered, or the turn ended."""
        async with self._lock:
            self._batch, self._step, self._uncopied = {}, None, ()
            persist = self._session.persist_dir
            if not self._used or persist is None:
                return
            self._used = False
            await asyncio.to_thread(
                partial(shutil.rmtree, Path(persist) / FOLDER, ignore_errors=True)
            )

    async def _drop_step(self) -> None:
        step, self._step, self._uncopied = self._step, None, ()
        if step:
            await asyncio.to_thread(_drop, step)


async def keep_before_write(
    session: object, checkpointer: Checkpointer | None, paths: Sequence[Path]
) -> None:
    """Before a file tool writes *paths*: keep copies for the goal gate when nothing else can undo.

    Only when the chat's goal gate asks about steps and the workspace has
    no checkpoints. Never raises: a copy must never stop the write.
    """
    store = getattr(getattr(session, "goal_steps", None), "preimages", None)
    if not isinstance(store, StepPreimages):
        return
    if checkpointer is not None and not checkpointer.disabled:
        return
    try:
        await store.keep(paths)
    except Exception as e:
        log.warning("step copy failed", extra={"extra_fields": {"error": str(e)}})


# ── Work on disk, off the event loop ─────────────────────────────────────


def _keep_all(folder: Path, paths: Sequence[Path], sweep: bool) -> dict[Path, _Kept]:
    if sweep:
        shutil.rmtree(folder, ignore_errors=True)
    with contextlib.suppress(OSError):  # then each copy fails, and is named
        folder.mkdir(parents=True, exist_ok=True)
    return {path: _keep_one(folder, path) for path in paths}


def _keep_one(folder: Path, path: Path) -> _Kept:
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return _Kept(made=_missing_folders(path))
    except OSError:
        return _Kept(no_copy="failed")
    stamp = (info.st_size, info.st_mtime_ns)
    if not stat.S_ISREG(info.st_mode):
        return _Kept(no_copy="special", stamp=stamp)
    if info.st_size > MAX_COPY_BYTES:
        return _Kept(no_copy="large", stamp=stamp)
    copy = folder / uuid.uuid4().hex
    try:
        shutil.copy2(path, copy)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(copy)
        return _Kept(no_copy="failed", stamp=stamp)
    return _Kept(copy=copy)


def _missing_folders(path: Path) -> tuple[Path, ...]:
    """The folders above *path* that do not exist yet, deepest first."""
    missing: list[Path] = []
    folder = path.parent
    while folder != folder.parent and not folder.exists():
        missing.append(folder)
        folder = folder.parent
    return tuple(missing)


def _settle(batch: dict[Path, _Kept]) -> dict[Path, _Kept]:
    """The batch's files that changed, each with the digest of how the step left it."""
    step: dict[Path, _Kept] = {}
    for path, kept in batch.items():
        if kept.no_copy is not None:
            if kept.stamp is not None and kept.stamp == _stamp(path):
                continue
            step[path] = kept
            continue
        now = _digest(path)
        if now is None and kept.copy is None:
            continue  # the step meant to make it and did not
        if kept.copy is not None and now == _digest(kept.copy):
            _drop({path: kept})
            continue
        kept.left = now
        step[path] = kept
    return step


def _join(step: dict[Path, _Kept] | None, batch: dict[Path, _Kept]) -> dict[Path, _Kept]:
    """*step* with a later batch joined: a file both wrote keeps the step's older copy.

    The batch's copy is the file just before the batch wrote it. When that is
    how the step left it, the step now ends where the batch left it. When it
    is not, something else changed the file in between, so it is left alone.
    """
    joined = dict(step or {})
    for path, kept in batch.items():
        before = joined.setdefault(path, kept)
        if before is kept:
            continue
        if before.no_copy is None and kept.copy is not None and _digest(kept.copy) == before.left:
            before.left = kept.left
        _drop({path: kept})
    return joined


def _restore(step: Mapping[Path, _Kept], root: Path, uncopied: tuple[str, ...]) -> StepUndo:
    top = Path(os.path.realpath(root))
    restored: list[str] = []
    removed: list[str] = []
    left_alone: list[str] = []
    failed: list[str] = []
    no_copy: dict[NoCopy, list[str]] = {}
    for path, kept in sorted(step.items()):
        rel = _rel(path, top)
        if kept.no_copy is not None:
            no_copy.setdefault(kept.no_copy, []).append(rel)
            continue
        if _digest(path) != kept.left:
            left_alone.append(rel)
            continue
        try:
            if kept.copy is None:
                os.unlink(path)
                _remove_folders(kept.made)
                removed.append(rel)
            else:
                _put_back(kept.copy, path)
                restored.append(rel)
        except OSError:
            failed.append(rel)
    return StepUndo(
        restored=tuple(restored),
        removed=tuple(removed),
        left_alone=tuple(left_alone),
        no_copy={reason: tuple(names) for reason, names in no_copy.items()},
        failed=tuple(failed),
        uncopied=uncopied,
    )


def _remove_folders(made: Sequence[Path]) -> None:
    """Remove the folders the step's write made, deepest first, while they are empty."""
    for folder in made:
        try:
            os.rmdir(folder)
        except OSError:
            break  # not empty: it holds something else


def _put_back(copy: Path, target: Path) -> None:
    """Write the copy's bytes and mode over *target*: a fresh sibling, then a rename."""
    tmp = target.with_name(f".{target.name}.tstd-undo-{uuid.uuid4().hex[:8]}")
    try:
        shutil.copyfile(copy, tmp)
        shutil.copymode(copy, tmp)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _drop(entries: Mapping[Path, _Kept]) -> None:
    for kept in entries.values():
        if kept.copy is not None:
            with contextlib.suppress(OSError):
                os.unlink(kept.copy)


def _digest(path: Path) -> str | None:
    """SHA-256 of a plain file's bytes, or None when there is no plain file there."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            digest = hashlib.sha256()
            while chunk := handle.read(_CHUNK):
                digest.update(chunk)
            return digest.hexdigest()
    except OSError:
        return None


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns)


def _rel(path: Path, top: Path) -> str:
    try:
        return path.relative_to(top).as_posix()
    except ValueError:
        return str(path)
