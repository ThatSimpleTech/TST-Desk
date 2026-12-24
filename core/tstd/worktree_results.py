"""The files in a chat's own copy that git says nothing about (TD-5532).

Git's view of a copy leaves ignored files out, and that is where results
often are: a flyer in ``out/``, a program in ``dist/``. It leaves out edits
inside a submodule too. Closing a copy deletes its folder, so each of these
is found and named first.

Three kinds of such a file are no result, and stay unnamed:

- TST Desk's own files in a ``.tst`` folder;
- what was there before the agent's first turn (``.tst/worktree-include``
  copied it in, or ``worktree.setup`` made it) and has not changed since,
  read from a record in the copy's git folder; and a file the main
  checkout holds byte for byte at the same path;
- installed packages and tool caches, which the next install or run makes
  again. A folder counts as one only by a name a tool owns
  (``node_modules``, ``__pycache__``) or by a file that marks it (a
  virtualenv's ``pyvenv.cfg``), never by a name people use too: ``dist``,
  ``build``, ``target`` and ``out`` are named, whatever made them. A loose
  file in such a folder that its tool does not put there is named as well.

A guess the other way would delete someone's work without a word, so
whatever fits none of these is named.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path

from .data_writes import write_off_loop
from .git_raw import checked_git

#: In the copy's own git folder, so ``git worktree remove`` takes it along.
GIVEN_FILE = "tst-desk-given.json"

#: ``.tst`` entries that are the user's shared content, not TST Desk's own.
_SHARED_TST = frozenset(
    {"rules", "skills", "commands", "context", "agents", "worktree-include"}  # agents: TD-5161
)

#: Folders a package manager or tool owns, with the files it puts directly
#: in them besides dotfiles. Any other file lying there is somebody's.
_TOOL_FOLDERS: Mapping[str, tuple[str, ...]] = {
    "node_modules": (),
    "bower_components": (),
    ".pnpm-store": (),
    "__pycache__": ("*.pyc", "*.pyo", "*.nbi", "*.nbc"),
    ".eggs": ("README.txt",),
    ".hypothesis": (),
    ".pytest_cache": ("README.md", "CACHEDIR.TAG"),
    ".mypy_cache": ("CACHEDIR.TAG", "missing_stubs"),
    ".ruff_cache": ("CACHEDIR.TAG",),
    ".tox": ("CACHEDIR.TAG",),
    ".nox": ("CACHEDIR.TAG",),
    ".gradle": ("file-system.probe", "config.properties"),
    ".parcel-cache": ("*.mdb", "*.txt"),
    ".sass-cache": (),
    ".turbo": ("*.log",),
    ".yarn": ("install-state.gz", "build-state.yml"),
    "Pods": ("Manifest.lock",),
}
#: And folders of any name that hold a tool's own marker: a virtualenv, and
#: the ``vendor`` folder Composer fills.
_MARKED_FOLDERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("pyvenv.cfg", ("pyvenv.cfg", "CACHEDIR.TAG", "pip-selfcheck.json")),
    ("composer/installed.json", ("autoload.php",)),
)
_TOOL_FILES = (
    "*.pyc",
    "*.pyo",
    "*.tsbuildinfo",
    ".eslintcache",
    ".stylelintcache",
    ".pnp.*",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
)

#: A folder with more results than this is named once, with their number.
_NAMED_ONE_BY_ONE = 3


@dataclass(frozen=True)
class IgnoredResult:
    """One ignored path as git lists it, and the results in it."""

    path: str  # below the copy's top, "/"-separated; a folder ends with "/"
    files: tuple[str, ...]
    own_repo: bool = False  # the entry is a repository inside the copy

    def names(self) -> list[str]:
        if len(self.files) <= _NAMED_ONE_BY_ONE:
            return [shown(f) for f in self.files]
        return [f"{shown(self.path)} ({len(self.files)} files)"]


def shown(path: str) -> str:
    """*path* fit for a message: bytes that are no text, and line breaks, replaced."""
    text = os.fsencode(path).decode("utf-8", "replace")
    return "".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in text)


def own_tst(path: str) -> bool:
    """A file TST Desk keeps in a ``.tst`` folder, not the user's shared content."""
    parts = path.rstrip("/").split("/")
    if ".tst" not in parts[:-1]:
        return False
    return parts[parts.index(".tst") + 1] not in _SHARED_TST


def _stamp(st: os.stat_result) -> list[int]:
    # The change time moves with every write, also one that puts the old
    # size and modification time back.
    return [st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _tool_files(folder: Path) -> tuple[str, ...] | None:
    """What a tool keeps directly in *folder*, or None when no tool owns it."""
    for mark, files in _MARKED_FOLDERS:
        if os.path.lexists(folder / mark):
            return files
    return _TOOL_FOLDERS.get(folder.name)


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatchcase(name, p) for p in patterns)


class _Finder:
    """Walks the ignored paths of one copy. Blocking: runs in a thread."""

    def __init__(self, top: Path) -> None:
        self.top = top
        self._tools: dict[Path, tuple[str, ...] | None] = {}

    def _owner(self, folder: Path) -> tuple[str, ...] | None:
        if folder not in self._tools:
            self._tools[folder] = _tool_files(folder)
        return self._tools[folder]

    def _owned(self, rel: str) -> tuple[Path, tuple[str, ...]] | None:
        """The first tool's folder on the way to *rel*, and that tool's own files."""
        here = self.top
        for folder in rel.split("/")[:-1]:
            here = here / folder
            files = self._owner(here)
            if files is not None:
                return here, files
        return None

    def _is_product(self, rel: str) -> bool:
        """An installed package's, a cache's or a tool's own file."""
        path = self.top / rel
        owned = self._owned(rel)
        if owned is None:
            return _matches(path.name, _TOOL_FILES)
        folder, files = owned
        loose = path.parent == folder and not path.is_symlink()
        return not loose or path.name.startswith(".") or _matches(path.name, files)

    def _walk(self, entry: str) -> Iterable[str]:
        rel = entry.rstrip("/")
        base = self.top / rel
        if base.is_symlink() or not base.is_dir():
            if os.path.lexists(base):
                yield rel
            return
        if self._owned(rel) is not None:
            return
        unread: list[OSError] = []
        for here, folders, files in os.walk(base, onerror=unread.append):
            folder = Path(here)
            below = folder.relative_to(self.top).as_posix()
            # A linked folder is a link in this copy, not a place to look in.
            links = [f for f in folders if (folder / f).is_symlink()]
            for name in sorted([*files, *links]):
                yield f"{below}/{name}"
            if self._owner(folder) is not None:
                folders.clear()  # only a loose file in it can be a result
            folders.sort()
        for error in unread:  # not readable is not empty
            yield Path(os.fsdecode(error.filename)).relative_to(self.top).as_posix()

    def find(self, entries: Iterable[str]) -> list[IgnoredResult]:
        found = []
        for entry in entries:
            files = tuple(
                rel for rel in self._walk(entry) if not own_tst(rel) and not self._is_product(rel)
            )
            if files:
                own = os.path.lexists(self.top / entry.rstrip("/") / ".git")
                found.append(IgnoredResult(entry, files, own_repo=own))
        return found


def same_file(a: Path, b: Path) -> bool:
    """Both hold the same bytes, or are links to the same place."""
    try:
        one, two = a.lstat(), b.lstat()
        if stat.S_ISLNK(one.st_mode) and stat.S_ISLNK(two.st_mode):
            return a.readlink() == b.readlink()
        if not (stat.S_ISREG(one.st_mode) and stat.S_ISREG(two.st_mode)):
            return False
        if one.st_size != two.st_size:
            return False
        with a.open("rb") as left, b.open("rb") as right:
            while chunk := left.read(1 << 20):
                if chunk != right.read(1 << 20):
                    return False
        return True
    except OSError:
        return False


def _unchanged(path: Path, given: list[int] | None) -> bool:
    if given is None:
        return False
    try:
        return _stamp(path.lstat()) == given
    except OSError:
        return False


def _results(
    top: Path, main_top: Path, entries: list[str], given_file: Path
) -> list[IgnoredResult]:
    try:
        given = json.loads(given_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        given = {}  # an older copy has no record: more is named, never less
    if not isinstance(given, dict):
        given = {}
    left = []
    for found in _Finder(top).find(entries):
        files = tuple(
            rel
            for rel in found.files
            if not _unchanged(top / rel, given.get(rel))
            and not same_file(top / rel, main_top / rel)
        )
        if files:
            left.append(replace(found, files=files))
    return left


async def _given_file(top: Path, env: Mapping[str, str]) -> Path:
    out = await checked_git(top, "rev-parse", "--absolute-git-dir", env=env)
    return Path(os.fsdecode(out.rstrip(b"\r\n"))) / GIVEN_FILE


async def inner_repos(top: Path, env: Mapping[str, str]) -> list[str]:
    """Submodules and other repositories checked out inside the copy, as entries.

    git's own look at the copy says nothing about edits in one, and asking
    git inside it would run it under a config the agent can write. Their
    files are judged the way ignored ones are.
    """
    listed = await checked_git(top, "ls-files", "--stage", "-z", env=env)
    links = [
        os.fsdecode(line.partition(b"\t")[2])
        for line in listed.split(b"\0")
        if line.startswith(b"160000 ")
    ]
    return await asyncio.to_thread(
        lambda: [f"{link}/" for link in links if os.path.lexists(top / link / ".git")]
    )


async def ignored_results(
    top: Path, main_top: Path, entries: list[str], env: Mapping[str, str]
) -> tuple[IgnoredResult, ...]:
    """The results among a copy's ignored *entries*, as ``git status`` lists them."""
    if not entries:
        return ()
    given_file = await _given_file(top, env)
    return tuple(await asyncio.to_thread(_results, top, main_top, entries, given_file))


def _write_given(top: Path, entries: list[str], given_file: Path) -> None:
    given = {}
    for found in _Finder(top).find(entries):
        for rel in found.files:
            with contextlib.suppress(OSError):  # gone meanwhile
                given[rel] = _stamp((top / rel).lstat())
    given_file.write_text(json.dumps(given), encoding="utf-8")


async def record_given(top: Path, entries: list[str], env: Mapping[str, str]) -> None:
    """Remember the ignored files a copy has before the agent's first turn."""
    given_file = await _given_file(top, env)
    await write_off_loop(_write_given, top, entries, given_file)


def bring(found: Iterable[IgnoredResult], top: Path, main_top: Path) -> tuple[list[str], list[str]]:
    """Copy ignored results into the main checkout: ``(brought, left behind)``, by name.

    One entry goes over whole or not at all, so half of an older build is
    never mixed with half of a newer one. It is left behind when the main
    checkout has another file at one of its paths, when a link there leads
    out of the checkout, when it holds a repository of its own, and when
    the copying fails.
    """
    brought: list[str] = []
    left: list[str] = []
    for entry in found:
        fits = not entry.own_repo and all(
            _has_room(top / rel, main_top, rel) for rel in entry.files
        )
        done = fits and _copy_all(entry.files, top, main_top)
        (brought if done else left).extend(entry.names())
    return brought, left


def _copy_all(rels: Iterable[str], top: Path, main_top: Path) -> bool:
    """Copy each file; when one fails, take away what this call made."""
    folders: list[Path] = []
    files: list[Path] = []
    try:
        for rel in rels:
            dst = main_top / rel
            if os.path.lexists(dst):  # the same file, or it would not fit
                continue
            missing = [p for p in dst.parents if not os.path.lexists(p)]
            for folder in reversed(missing):
                folder.mkdir()
                folders.append(folder)
            files.append(dst)
            shutil.copy2(top / rel, dst, follow_symlinks=False)
    except OSError:
        for made in reversed(files):
            with contextlib.suppress(OSError):
                made.unlink()
        for folder in reversed(folders):
            with contextlib.suppress(OSError):
                folder.rmdir()
        return False
    return True


def _has_room(src: Path, main_top: Path, rel: str) -> bool:
    if ".git" in rel.split("/"):
        return False
    dst = main_top / rel
    parent = dst.parent
    while not os.path.lexists(parent):
        parent = parent.parent
    if not parent.is_dir() or not parent.resolve().is_relative_to(main_top.resolve()):
        return False
    return not os.path.lexists(dst) or same_file(src, dst)


__all__ = [
    "GIVEN_FILE",
    "IgnoredResult",
    "bring",
    "ignored_results",
    "inner_repos",
    "own_tst",
    "record_given",
    "same_file",
    "shown",
]
