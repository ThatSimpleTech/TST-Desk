"""Which calls of a batch changed files, by what the files hold (TD-5561).

A finished step is reopened once for each change, and a check counts until the next
one. A call that leaves the files as they were is none: ``rm -rf __pycache__ &&
pytest``, the same copy made before every run, a ``sed`` that finds nothing. What a
call writes is read before the batch and after it, and so is every file the turn has
edited, or that a call which came back unrun was to write: a script may write to it
without saying so on its command line. A file whose stamp is as it was is not read again.
Which files git keeps is asked before and after a line that may take some away without
naming them: a script, ``find -delete``, ``xargs rm`` (TD-5605).

What a command says it writes is :mod:`tstd.shell_edits`'s to read. Where its words do
not say which files (``git checkout``, ``tar``, ``cp -r``, ``> "$out"``), or nobody
read them (a background job, a call from the chat's log), its words decide.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
import subprocess
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from .git_safe import git_command
from .shell_edits import UNREAD, FileWrite, LineWrites, ShellEdits, line_writes, shell_edits

#: A bigger file isn't read to see whether it changed: its size and time tell.
MAX_READ_BYTES = 5_000_000

#: The file tools that write, by ``path``.
WRITES = frozenset({"fs_write", "fs_edit"})

Call = tuple[str, Mapping[str, Any]]
#: What a path holds; None when nothing is there.
_State = tuple[object, ...]
#: Two changes this close together may leave the same times: some disks count in steps of
#: two seconds.
_SAME_TIME_NS = 2_000_000_000


class FileChanges:
    """The files the turn edited, and what the latest batch did to files."""

    def __init__(self) -> None:
        #: The files the turn edited, as far as anybody knows.
        self.edited: set[Path] = set()
        # Those and the files looked out for in the batch.
        self._known: set[Path] = set()
        self._root: Path | None = None
        self._lines: dict[str, LineWrites] = {}
        self._before: dict[Path, _State | None] = {}
        self._after: dict[Path, _State | None] = {}
        # What the batch was to take away and git keeps: files of the work.
        self._kept: frozenset[Path] = frozenset()
        # What changed and no call says that it writes it, by the call that did.
        self._unsaid: dict[str, tuple[str, ...]] = {}
        # The files that git keeps and that were there before a batch that may take some
        # away without saying which, None for any other; and those that then were gone.
        self._there: frozenset[bytes] | None = None
        self._taken: dict[str, tuple[str, ...]] = {}
        # What each file held when it was last read, its stamp then, and whether that
        # stamp was old enough to tell the next change.
        self._read: dict[Path, tuple[str, tuple[int, ...], bool]] = {}
        # Where the files of ``_unsaid``, and those the batch says it writes, lie:
        # :func:`placed`, and :func:`resolved` of that.
        self._places: dict[str, tuple[Path | None, Path | None]] = {}

    async def before(self, calls: Sequence[Call], root: Path, also: Sequence[str] = ()) -> None:
        """Read what *calls* are about to change; *also* are files to look out for besides."""
        self._root, self._lines, self._before = root, {}, {}
        self._known = self.edited | {f for f in (resolved(file, root) for file in also) if f}
        self._after, self._unsaid, self._places, self._kept = {}, {}, {}, frozenset()
        self._there, self._taken = None, {}
        if any(name in WRITES or name.startswith("shell") for name, _ in calls):
            await asyncio.to_thread(self._look, list(calls), root)

    def _look(self, calls: Sequence[Call], root: Path) -> None:
        for name, arguments in calls:
            if name == "shell":
                command = str(arguments.get("command") or "")
                self._lines[command] = line_writes(command, root)
        gone = [w.file for line in self._lines.values() for w in line.writes if w.gone]
        places = {place for file in gone if (place := placed(file, root)) is not None}
        self._kept = _kept_by_git(places, root) if places else frozenset()
        self._there = _there(root) if any(self._may_take(*call) for call in calls) else None
        self._before = self._states(self._known.union(*(self._said(*call) for call in calls)))

    def forget(self, calls: Sequence[Call]) -> None:
        """Nobody read what these calls were to change: their words decide."""
        for name, arguments in calls:
            places = {resolved(str(arguments.get("path") or ""), self._root)}
            if name == "shell":
                line = line_writes(str(arguments.get("command") or ""), self._root)
                places = {placed(write.file, self._root) for write in line.writes}
            for place in places:
                if place is not None:
                    self._before.pop(place, None)

    async def after(self, calls: Sequence[Call]) -> None:
        """Read the same files again, once *calls* have run: those of the batch that took
        effect and may have changed files."""
        if self._before or self._there:
            await asyncio.to_thread(self._look_again, list(calls))

    def _look_again(self, calls: Sequence[Call]) -> None:
        self._after = self._states(self._before)
        said = set[Path]().union(*(self._said(*call) for call in calls))
        unsaid = sorted(str(path) for path in self._known - said if self.changed(path))
        # Here and not on the thread that serves all chats: a command may change
        # thousands of files (TD-5574), and name them all with a `*` (TD-5605).
        named = {w.file for line in self._lines.values() for w in line.writes}
        self._places = {file: _where(file, self._root) for file in named}
        if calls and unsaid:
            scripts = [call for call in calls if self._may_write_more(*call)]
            _, arguments = scripts[-1] if scripts else calls[0]
            self._unsaid[_key(arguments)] = tuple(unsaid)
            self._places |= {file: _where(file, self._root) for file in unsaid}
        takers = [call for call in calls if self._may_take(*call)] if self._there else []
        if takers and self._root is not None and self._there:
            top = self._root.resolve()
            paths = [top / os.fsdecode(name) for name in self._there - _there(self._root)]
            gone = [path for path in paths if not os.path.lexists(path)]
            taken = tuple(sorted(str(p) for p in gone if said.isdisjoint((p, *p.parents))))
            self._taken[_key(takers[-1][1])] = taken
            self._places |= {file: _where(file, self._root) for file in taken}

    def where(self, file: str, root: Path | None) -> tuple[Path | None, Path | None]:
        """Where *file* lies, the name as it stands and with every link followed."""
        return self._places.get(file) or _where(file, root)

    def _states(self, paths: Collection[Path]) -> dict[Path, _State | None]:
        return {path: self._state(path) for path in paths}

    def _state(self, path: Path) -> _State | None:
        """What *path* holds. Of a folder only that it is there; of a file too big to read
        twice for every batch, its size and time."""
        try:
            link = os.readlink(path) if path.is_symlink() else ""
            if not path.exists():
                return (link,) if link else None
            found = path.stat()
            if not stat.S_ISREG(found.st_mode):
                return link, "folder"
            if found.st_size > MAX_READ_BYTES:
                return link, found.st_size, found.st_mtime_ns
            return link, self._digest(path, found)
        except (OSError, ValueError) as e:
            return (type(e).__name__,)

    def _digest(self, path: Path, found: os.stat_result) -> str:
        """What the file *path* holds, in short; not read again while its stamp stands.

        The stamp is which file it is, its size, when it was modified and when it changed
        last. No program can set that last one, so a change that keeps the size and the time
        (``cp -p``, ``touch -r``) shows. Windows has no such time: there each file is read.
        """
        holds, stamp, settled = self._read.get(path, ("", (), False))
        if settled and stamp == _stamp(found):
            return holds
        stamp, now = _stamp(found), time.time_ns()
        holds = hashlib.sha256(path.read_bytes()).hexdigest()
        settled = now - max(stamp[-2:]) > _SAME_TIME_NS and os.name != "nt"
        self._read[path] = holds, stamp, settled
        return holds

    def holds(self, path: Path) -> str:
        """What the file *path* holds, in short, once the batch has run: thousands of them
        are read beside the thread that serves all chats, and not on it."""
        found = path.stat()
        holds, stamp, _ = self._read.get(path, ("", (), False))
        just_read = path in self._after and stamp == _stamp(found)
        return holds if just_read else self._digest(path, found)

    def _said(self, name: str, arguments: Mapping[str, Any]) -> set[Path]:
        """The files a call says that it writes."""
        if name in WRITES:
            place = resolved(str(arguments.get("path") or ""), self._root)
            return {place} if place is not None else set()
        line = self._lines.get(_key(arguments)) if name == "shell" else None
        places = [placed(w.file, self._root) for w in line.writes] if line is not None else []
        return {place for place in places if place is not None}

    def _may_write_more(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Whether the call may change files that it does not name: a helper or a script,
        and no test or build."""
        line = self._lines.get(_key(arguments))
        return line.script >= 0 if line is not None else name not in WRITES

    def _may_take(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Whether the call may take files away that it does not name."""
        line = self._lines.get(_key(arguments)) if name == "shell" else None
        return line is not None and line.takes >= 0

    def changed(self, path: Path) -> bool:
        """Whether the latest batch is known to have changed *path*."""
        return path in self._after and self._after[path] != self._before[path]

    def made(self, file: str, root: Path | None) -> bool:
        """Whether nothing was at *file* before the latest batch, as somebody read."""
        places = [place for place in self.where(file, root) if place in self._before]
        return bool(places) and all(self._before[place] is None for place in places)

    def by_tool(self, path: str, root: Path | None) -> bool:
        """Whether a file tool's write to *path* changed it."""
        place = resolved(path, root)
        if place is None:
            return True
        self.edited.add(place)
        return place not in self._after or self.changed(place)

    def by_command(self, command: str, root: Path | None) -> ShellEdits:
        """The files of the work that a command line of the batch changed, those it does not
        name included."""
        line = self._lines.get(command)
        if line is None:
            return shell_edits(command, root)
        # A file of the work that is gone is a change like any other (TD-5580): `rm out.txt`
        # after the tests is none.
        writes = [replace(w, gone=w.gone and not self._was_work(w)) for w in line.writes]
        line = replace(line, writes=tuple(writes))
        edits = line.edits(
            self._happened, self._unsaid.get(command, ()), self._taken.get(command, ())
        )
        places = [self.where(file, root)[0] for file in (*edits.before, *edits.after)]
        self.edited |= {path for path in places if path and not _is_folder(self._after.get(path))}
        return edits

    def says(self, command: str, root: Path | None) -> ShellEdits:
        """What *command* writes by its words alone, read before it ran when it is one of the
        batch: ``cp -r a b`` makes ``b``, and with a folder ``b`` there it makes ``b/a``."""
        return (self._lines.get(command) or line_writes(command, root)).edits()

    def _happened(self, write: FileWrite) -> bool:
        place, _ = self.where(write.file, self._root)
        if place is None or place not in self._after:
            return True
        if write.gone:  # one that a later command made again is no change
            return self._before[place] is not None and self._after[place] is None
        return self._after[place] != self._before[place]

    def _was_work(self, write: FileWrite) -> bool:
        place, _ = self.where(write.file, self._root)
        return place in self._kept and self._after.get(place) is None

    def by_job(self, arguments: Mapping[str, Any], command: str, root: Path | None) -> ShellEdits:
        """What reading the background job of *command* adds to what its start said: what it
        writes after its last check, and what it does not name."""
        line = line_writes(command, root)
        last = max(line.checks, default=-1)
        return line.edits(lambda write: write.at >= last, self.unsaid(arguments))

    def unsaid(self, arguments: Mapping[str, Any]) -> tuple[str, ...]:
        """The files of :meth:`before` that a call changed without saying so."""
        return self._unsaid.get(_key(arguments), ())


def files_of(name: str, arguments: Mapping[str, Any], root: Path) -> list[str]:
    """The files that a call says it writes, as the project has them."""
    if name in WRITES:
        found = [resolved(str(arguments.get("path") or ""), root)]
    elif name == "shell":
        line = line_writes(str(arguments.get("command") or ""), root)
        found = [placed(write.file, root) for write in line.writes]
    else:
        found = []
    top = root.resolve()
    return sorted({str(f.relative_to(top) if f.is_relative_to(top) else f) for f in found if f})


def _key(arguments: Mapping[str, Any]) -> str:
    """What tells one call of a batch from another: its command line, or the job it reads."""
    return str(arguments.get("command") or arguments.get("job_id") or arguments)


def resolved(path: str, root: Path | None) -> Path | None:
    """*path* as the file tools take it, or None when it is no path."""
    try:  # not Path.resolve(), which raises on a link to itself
        return Path(os.path.realpath(root / path if root is not None else path))
    except (OSError, ValueError):
        return None


def not_there(files: Sequence[str], root: Path) -> list[str]:
    """Those of *files* that are not there or hold nothing, a folder with nothing in it too."""
    return [file for file in files if not _holds_any(resolved(os.path.expanduser(file), root))]


def _holds_any(place: Path | None) -> bool:
    if place is None:
        return False
    try:
        return any(place.iterdir()) if place.is_dir() else place.stat().st_size > 0
    except OSError:
        return False


def placed(file: str, root: Path | None) -> Path | None:
    """Where a file that a command line names lies, or None when its words do not say."""
    name = os.path.expanduser(file)
    if UNREAD.search(name) or name.endswith("/") or root is None:
        return None
    folder, name = os.path.split(os.path.normpath(os.path.join(root, name)))
    try:  # the name itself stays as it is: it may be a link
        return Path(os.path.realpath(folder), name)
    except (OSError, ValueError):
        return None


def _where(file: str, root: Path | None) -> tuple[Path | None, Path | None]:
    place = placed(file, root)
    return place, resolved(str(place), root) if place is not None else None


def _kept_by_git(places: Collection[Path], root: Path) -> frozenset[Path]:
    """Those of *places* that git keeps, or that are folders with such a file in them."""
    from .tools.shell import sanitized_env

    top = root.resolve()
    inside = [place.relative_to(top).as_posix() for place in places if place.is_relative_to(top)]
    if not inside:
        return frozenset()
    spec = [f":(literal){name}" for name in inside]
    command = git_command("-C", str(top), "ls-files", "-z", "--", *spec)
    try:
        done = subprocess.run(command, capture_output=True, env=sanitized_env(), timeout=30)
    except (OSError, subprocess.SubprocessError):  # no git
        return frozenset()
    kept = [top / os.fsdecode(name) for name in done.stdout.split(b"\0") if name]
    return frozenset(places) & {path for file in kept for path in (file, *file.parents)}


def _there(root: Path) -> frozenset[bytes]:
    """The files below *root* that git keeps and that are there, by their names in it."""
    from .tools.shell import sanitized_env

    command = git_command(
        "-C", str(root.resolve()), "ls-files", "-z", "-t", "--cached", "--deleted"
    )
    try:
        done = subprocess.run(command, capture_output=True, env=sanitized_env(), timeout=30)
    except (OSError, subprocess.SubprocessError):  # no git
        return frozenset()
    # "H" is a file that git keeps, "R" one of these that is gone.
    entries = done.stdout.split(b"\0")
    kept = {entry[2:] for entry in entries if entry[:1] == b"H"}
    return frozenset(kept.difference(entry[2:] for entry in entries if entry[:1] == b"R"))


def _stamp(found: os.stat_result) -> tuple[int, ...]:
    which = found.st_dev, found.st_ino, found.st_size
    return (*which, found.st_mtime_ns, found.st_ctime_ns)


def _is_folder(state: _State | None) -> bool:
    return state is not None and state[1:] == ("folder",)
