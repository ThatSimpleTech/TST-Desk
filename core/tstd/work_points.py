"""What the work was at moments of a turn, for the todo loop (TD-5594).

What an agent says of its work, and what a command line says it writes, are words. Whether
something is another than before is read from the files: a *point* of the undo store
(:mod:`tstd.undo_store`) is a look at the whole project, and two points say what differs.

:class:`WorkPoints` is the thin face: ``take()``, ``changed(a, b)``, ``read(at, path)``. It
has no store of its own, and it never stops a turn. Where there is no store, the disk is
full or a look takes too long, ``take`` gives None and one line goes to the log; whoever
asked counts by the calls then, as before there were points.

:class:`JobPoints` is what the todo loop keeps of one job:

- the point before its first change (``job``), and the one at which the review round began
  (``round``). A round changed the work when something differs at its end: what was put in
  and taken out again is no change, and what a build made of files in the scratch folder is
  one, though no call named it;
- what the last check that passed saw (``passed``), and the last look at a picture of the
  work (``looked``). A job of one step ends without a review when the work is still so.

A difference counts for a round only when the agent did something in it that can make one:
it wrote a file, sent a helper, or ran a command line that is new in this job and is not
plainly a test, a build or a lint. So a person's own edits start no round, nor does a
command that writes something else on each run. A file that git ignores counts when a call
of the round names it. What a look can't see counts as it did by the calls: an edit outside
the project or in a folder that a tool fills, a place that nobody can read from the command
line, and an edit that failed on a file that none changed after it.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from .check_commands import read_line
from .data_writes import write_off_loop
from .file_changes import WRITES, FileChanges
from .git_safe import git_command
from .held_folder import held
from .job_checks import HELPERS, helpers_files
from .logging import get_logger
from .scratch import SCRATCH_PARTS
from .shell_edits import UNREAD
from .undo_calls import Folder, real_folder
from .undo_store import Change, PointGone, UndoStore
from .work_checks import (
    changed_files,
    changes_the_work,
    is_change,
    is_check,
    plainly_checks,
    shows_the_work,
    took_effect,
)

if TYPE_CHECKING:
    from .session import Session
    from .tools.results import ToolResult

log = get_logger(__name__)

_T = TypeVar("_T")

#: So long the turn waits for a look: the same number from which on the undo store does not
#: cover the commands in a folder. The look itself goes on.
SLOW_LOOK_S = 3.0

#: The word of these points in the store: a mark without a call.
MARK = "mark"

#: Pages, pictures and documents: whether one is right is seen, not computed.
_PAGES = frozenset(
    {
        *(".html", ".htm", ".xhtml", ".css", ".scss", ".sass", ".less"),
        *(".jsx", ".tsx", ".vue", ".svelte", ".astro", ".svg"),
        *(".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico", ".tif", ".tiff"),
    }
)
#: A tool may give the text of these, and reading it is looking at the work.
_DOCUMENTS = frozenset({".pdf", ".docx", ".pptx", ".xlsx", ".odt", ".odp", ".ods", ".rtf"})
LOOKED_AT = _PAGES | _DOCUMENTS

#: Some disks count a file's time in steps of two seconds.
_DISK_STEP_S = 2.0

_GIT_S = 30


class WorkPoints:
    """The project of a chat at moments of a turn.

    A point is a word: it goes into the chat's row, and holds the folder it was taken in.
    """

    #: The store is told which calls run (:class:`tstd.undo_calls.ChatUndo`, TD-5585), so it
    #: knows whose a change was.
    calls_are_booked = True

    def __init__(self, session: Session) -> None:
        self._session = session
        self._told = False
        self._slow = False

    async def _ask(self, folder: str, ask: Callable[[UndoStore], _T], none: _T) -> _T:
        """What *ask* reads of the folder's store, off the loop; *none* when it can't."""
        undo = self._session.undo
        if undo is None or undo.closed or not folder:
            return none

        def read() -> _T:
            try:
                return ask(undo.store_at(Folder(folder)))
            except PointGone:
                return none

        return await write_off_loop(read)

    def _off(self, why: str) -> None:
        """No point: said once, for the turn's changes are counted by its calls then."""
        if self._told:
            return
        self._told = True
        fields = {"session_id": self._session.id, "why": why}
        log.info("no look at the work: its calls count", extra={"extra_fields": fields})

    async def take(self) -> str | None:
        """Look at the project now. The point, or None when there is none."""
        session, undo = self._session, self._session.undo
        if self._slow or undo is None or not session.workspace_path:
            return None
        events = session.event_log.all_events
        chat = session.parent_id or session.id
        seq = undo.seq if session.parent_id else (events[-1].seq if events else 0)

        def point(store: UndoStore) -> tuple[int | None, str]:
            return store.point(chat, seq, MARK, ""), store.why_off() or ""

        async def now() -> tuple[str, tuple[int | None, str]]:
            # What the calls did is booked to them by their own points, taken beside the turn.
            await undo.settle()
            last = undo.folders[-1].path if undo.folders else None
            folder = await asyncio.to_thread(real_folder, session.workspace_path, last)
            return folder, await self._ask(folder, point, (None, ""))

        look = asyncio.ensure_future(now())
        done, _ = await asyncio.wait({look}, timeout=SLOW_LOOK_S)
        if not done:
            self._slow = True
            self._off("a look at the folder takes too long")
            return None
        folder, (number, why) = look.result()
        if number is None:
            self._off(why)
            return None
        return f"{number}@{folder}"

    async def changed(self, a: str | None, b: str | None) -> list[Change] | None:
        """What differs between point *a* and the later *b*. None when nobody can tell: a point
        is gone, or the store does not look through this project."""
        if not a or not b:
            return None
        (first, folder), (last, where) = _read(a), _read(b)
        if folder != where:  # the chat has moved to another copy
            return None

        def differ(store: UndoStore) -> list[Change] | None:
            return None if "." in store.not_covered(first) else store.changed(first, last)

        found = await self._ask(folder, differ, None)
        scratch = ["/".join(SCRATCH_PARTS)]
        return found and [change for change in found if not _below(change.path, scratch)]

    async def read(self, at: str, path: str) -> bytes | None:
        """The file *path* as it was at a point; None when it was not there or is lost."""
        number, folder = _read(at)
        return await self._ask(folder, lambda store: store.read(number, path), None)

    async def lay_out(self, at: str, paths: Sequence[str], folder: Path) -> bool:
        """Write the files *paths* as they were at a point into the empty *folder*. Whether
        any of them lies there."""
        number, project = _read(at)
        top = Path(project)

        def write(store: UndoStore) -> bool:
            # All of them, whatever came of the one before.
            return any([_put(store, number, path, folder, top) for path in paths])

        return await self._ask(project, write, False)

    async def left_out(self, at: str) -> list[str]:
        """What no look goes into."""
        number, folder = _read(at)
        return await self._ask(folder, lambda store: list(store.not_covered(number)), [])


class Ran(NamedTuple):
    """One call of a reply, as it ran."""

    name: str
    arguments: Mapping[str, Any]
    result: ToolResult
    #: It changed the work, as far as the calls say.
    edited: bool = False
    #: Its command line ran before this round began.
    again: bool = False


#: What a restart keeps of :class:`JobPoints`.
_PLACE = (
    *("job", "round", "round_passed", "tried", "unseen", "named", "failed"),
    *("passed", "looked", "seen", "edited_at", "this_look", "last_look"),
)


class JobPoints(WorkPoints):
    """What the todo loop keeps of one job.

    ``place`` and ``stand_at`` take it across a restart: each value is one that JSON has,
    and a list is made anew and never changed.
    """

    def __init__(self, session: Session) -> None:
        super().__init__(session)
        #: Before the job's first change ("" when there was no look), and when the round began.
        self.job: str | None = None
        self.round: str | None = None
        #: A check had passed on the work as it was when the round began.
        self.round_passed = False
        #: When the last round began that looks at the whole, and the one before it.
        self.this_look: str | None = None
        self.last_look: str | None = None
        # The agent did something in the round that can make a difference; it wrote where no
        # look goes; the files its calls named, and those on which the last edit failed.
        self.tried = self.unseen = False
        self.named: list[str] = []
        self.failed: list[str] = []
        #: What the last check that passed saw, and the last look at a picture of the work.
        self.passed: str | None = None
        self.looked: str | None = None
        # Such a look came after the last edit; and when the calls with that edit began.
        self.seen = False
        self.edited_at = 0.0
        #: How many files the job changed, by the last answer of :meth:`as_checked`.
        self.files = 0
        # The calls under way: when they began, where the log stood, and the point before.
        self._began = 0.0
        self._logged = 0
        self._before: str | None = None

    def place(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in _PLACE}

    def stand_at(self, place: Mapping[str, Any]) -> None:
        for name in _PLACE:
            setattr(self, name, place.get(name, getattr(self, name)))

    # ── The calls of a reply ─────────────────────────────────────────────

    async def before(
        self,
        calls: Sequence[tuple[str, Mapping[str, Any]]],
        root: Path,
        *,
        one_step: bool,
        listed: bool,
    ) -> None:
        """The *calls* of a reply are about to run. *one_step*: the job may end without a
        review, so how it began is kept, and, once it is *listed*, what each check saw."""
        events = self._session.event_log.all_events
        self._began, self._logged = time.time(), events[-1].seq if events else 0
        self._before = None
        if not one_step:
            return
        if self.job is None and any(is_change(name, args, root) for name, args in calls):
            self._before = await self.take()
            self.job = self._before or ""
        elif listed and any(is_check(name, args, root) for name, args in calls):
            self._before = await self.take()

    async def after(
        self, ran: Sequence[Ran], root: Path, files: FileChanges, *, passed: bool, one_step: bool
    ) -> None:
        """The calls *ran*. *passed*: a check among them did, with no edit after it;
        *files*: what they did to files, as their words have it."""
        for call in ran:
            self._note(call, root, files)
        edits = [n for n, call in enumerate(ran) if call.edited]
        if edits:
            self.seen, self.edited_at = False, self._began
        since = ran[edits[-1] + 1 :] if edits else ran
        looked = await asyncio.to_thread(_any_look, since, root, self.edited_at)
        self.seen = self.seen or looked
        if one_step and (passed or looked):
            saw = await self._seen_by(ran[edits[-1] :] if edits else ran, root, edited=bool(edits))
            self.passed = saw if passed else self.passed
            self.looked = saw if looked else self.looked
        self._before = None

    async def _seen_by(self, ran: Sequence[Ran], root: Path, *, edited: bool) -> str | None:
        """What a check or a look among the calls *ran*, the last edit first, saw of the work.
        None when that can't be told: a command that changed the work and did not say so is
        no check of how it is now."""
        commands = [c for c in ran if c.name == "shell" and is_change(c.name, c.arguments, root)]
        if not commands or (edited and all(_only_tests(c.arguments, root) for c in commands)):
            return await self.take()
        return None if edited else self._before

    def _note(self, call: Ran, root: Path, files: FileChanges) -> None:
        """What the round has to know of one call."""
        name, arguments, worked = call.name, call.arguments, took_effect(call.result)
        writes = name in WRITES
        if writes:
            self.tried = self.tried or worked
            if not changes_the_work(name, arguments, root):
                return  # in the scratch folder: what is built of it may still differ
            places = changed_files(name, arguments, root)
        elif name in HELPERS:
            self.tried = True
            logged = self._session.event_log.all_events
            places = helpers_files((e for e in logged if e.seq > self._logged), root)
        elif name == "shell" and not call.again and is_change(name, arguments, root):
            if call.edited or not plainly_checks(name, arguments, root):
                self.tried = True
            places = changed_files(name, arguments, root, files)
        else:
            return
        inside = {place: _inside(place, root) for place in places}
        named = {path for path in inside.values() if path is not None and path != "."}
        if worked or writes:
            unread = not writes and any(map(UNREAD.search, places))
            self.unseen = self.unseen or unread or None in inside.values()
        if worked:
            self.failed = sorted(set(self.failed) - named)
        elif writes:
            self.failed = sorted({*self.failed, *named})
        self.named = sorted({*self.named, *named})

    # ── A round ──────────────────────────────────────────────────────────

    async def begin_round(self, *, passed: bool, whole: bool = True) -> None:
        """A review round begins. *passed*: a check has, on the work as it is. *whole*: the
        round looks at the whole, and not only at what the agent said is missing."""
        self.round, self.round_passed = await self.take(), passed
        if whole:
            self.last_look, self.this_look = self.this_look, self.round
        self.tried = self.unseen = False
        self.named, self.failed = [], []

    async def since_last_look(self) -> list[Change]:
        """What the job changed between the last two rounds that look at the whole; nothing
        when there was no such round before, or nobody can tell."""
        changes = await self.changed(self.last_look, self.this_look)
        ours = set(await self._of_the_work(changes)) if changes else set[str]()
        return [change for change in changes or () if change.path in ours]

    async def round_changed(self) -> bool | None:
        """Whether the round changed the work, by how it is now. None when nobody can tell."""
        if not self.round:
            return None
        if self.unseen or self.failed:
            return True
        if not (self.tried or self.named):
            return False  # nothing it did can make a difference
        now = await self.take()
        changes = await self.changed(self.round, now)
        if now is None or changes is None:
            return None
        left_out = await self.left_out(now)
        if any(_below(place, left_out) for place in self.named):
            return True
        return self.tried and bool(await self._of_the_work(changes))

    async def changed_since(self, seq: int, now: str | None) -> list[str]:
        """The files that the chat's calls changed from the person's message *seq* to the point
        *now*, also those that git ignores. None of them when nobody can tell."""
        undo = self._session.undo
        anchor = await undo.anchor(seq) if undo is not None and not undo.closed and now else None
        if undo is None or anchor is None or not now:
            return []
        folder = _read(now)[1]
        if anchor.store is not undo.store_at(Folder(folder)):  # the chat has moved to another copy
            return []
        return self._own(await self.changed(f"{anchor.point}@{folder}", now) or ())

    def _own(self, changes: Sequence[Change]) -> list[str]:
        """The files among *changes* that this chat's calls changed, as far as anybody knows."""
        others = ("hand", "other_chat", "running") if self.calls_are_booked else ()
        return [change.path for change in changes if change.by not in others]

    async def _of_the_work(self, changes: Sequence[Change]) -> list[str]:
        """The files among *changes* that count."""
        paths = self._own(changes)
        unnamed = [path for path in paths if not _below(path, self.named)]
        folder = self._session.workspace_path
        ignored = (
            await asyncio.to_thread(ignored_by_git, unnamed, folder) if unnamed else frozenset()
        )
        return [path for path in paths if path not in ignored]

    # ── A job of one step ────────────────────────────────────────────────

    async def as_checked(
        self, edited: Iterable[Path], *, ran_changes: bool, only_checks: bool
    ) -> bool:
        """Whether the work is as the last check that passed saw it, and, where a person
        looks at it, as the last look did. Where no look tells, it is not.

        *edited*: the files that the calls named; *ran_changes*: a call ran that may have
        changed something; *only_checks*: each of them was plainly a test, a build or a lint.
        """
        now = await self.take()
        if not await self._same(self.passed, now):
            return False
        changes = await self.changed(self.job, now) if self.job else None
        if changes is None and ran_changes:
            return False
        root = Path(self._session.workspace_path)
        files = {_inside(str(file), root) or str(file) for file in edited}
        files |= {change.path for change in changes or ()}
        self.files = len(files)
        if not files:
            return only_checks  # what else ran did something that no look here shows
        if not any(_suffix(file) in LOOKED_AT for file in files):
            return True
        return self.seen and await self._same(self.looked, now)

    async def _same(self, before: str | None, now: str | None) -> bool:
        """Whether nothing differs, but for what git is told to ignore."""
        changes = await self.changed(before, now)
        if not changes:
            return changes is not None
        paths = [change.path for change in changes]
        ignored = await asyncio.to_thread(ignored_by_git, paths, self._session.workspace_path)
        return ignored.issuperset(paths)


def _only_tests(arguments: Mapping[str, Any], root: Path) -> bool:
    """Whether each check of a command line is plainly a test, a build or a lint."""
    line = read_line(str(arguments.get("command") or ""), root)
    return line is None or line.names <= line.plain


def _read(point: str) -> tuple[int, str]:
    number, _, folder = point.partition("@")
    return int(number), folder


def _suffix(file: str) -> str:
    return os.path.splitext(file)[1].lower()


def _put(store: UndoStore, point: int, path: str, folder: Path, top: Path) -> bool:
    target = folder / path
    try:
        with held(target.parent, top, make=True) as parent:
            return store.lay_out(point, path, parent / target.name)
    except OSError as e:  # no room, a link out, or two names that this disk takes for one
        log.info("no older file", extra={"extra_fields": {"error": type(e).__name__}})
        return False


def _below(path: str, places: Iterable[str]) -> bool:
    """Whether *path* is one of *places*, or lies in it."""
    return any(path == place or path.startswith(f"{place}/") for place in places)


def _inside(place: str, root: Path) -> str | None:
    """*place* as the store names it, or None when no look at *root* can see it."""
    try:
        path = os.path.relpath(place, root)
    except ValueError:  # another drive
        return None
    return None if path.split(os.sep)[0] == os.pardir else path.replace(os.sep, "/")


def _any_look(ran: Sequence[Ran], root: Path, since: float) -> bool:
    """Whether the agent got to see the work in one of the calls *ran*: a picture, or the
    text of a document. A browser's picture of an error page is none of the work, and a file
    that is older than the last edit, which came at *since*, shows the work as it was."""
    for name, arguments, result, *_ in ran:
        pictures = bool(result.images or result.image_png)
        if not took_effect(result):
            continue
        if name != "fs_read":
            if pictures and shows_the_work(name, result):
                return True
            continue
        file = os.path.join(root, str(arguments.get("path") or ""))
        if not (pictures or _suffix(file) in _DOCUMENTS):
            continue
        try:
            if os.path.getmtime(file) >= since - _DISK_STEP_S:
                return True
        except (OSError, ValueError):
            continue
    return False


def ignored_by_git(paths: Sequence[str], folder: str) -> frozenset[str]:
    """Those of *paths* that git is told to ignore."""
    from .tools.shell import sanitized_env

    names = {os.fsencode(path): path for path in paths}
    try:
        done = subprocess.run(
            git_command("-C", folder, "check-ignore", "-z", "--stdin"),
            input=b"\0".join(names),
            capture_output=True,
            env=sanitized_env(),
            timeout=_GIT_S,
        )
    except (OSError, ValueError, subprocess.SubprocessError):  # no git
        return frozenset()
    return frozenset(names[name] for name in done.stdout.split(b"\0") if name in names)


__all__ = ["LOOKED_AT", "SLOW_LOOK_S", "JobPoints", "Ran", "WorkPoints", "ignored_by_git"]
