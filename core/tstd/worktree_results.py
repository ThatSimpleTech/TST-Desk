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
  file in such a folder that its tool does not put there is named as well,
  and in a virtualenv so is every folder ``venv`` and ``pip`` do not fill
  (TD-5581).

And two kinds git keeps quiet about are looked for as well (TD-5581): an
edit to a file marked ``--skip-worktree`` or ``--assume-unchanged``, and a
commit made inside a submodule, whose git folder goes with the copy.

A guess the other way would delete someone's work without a word, so
whatever fits none of these is named.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path

from .data_writes import write_off_loop
from .git_raw import checked_git, read_blobs
from .git_stage import blob_ids, tracked_blobs
from .held_folder import copy_entry, held, put
from .logging import redact_secrets
from .own_files import LEFT_OUT

#: In the copy's own git folder, so ``git worktree remove`` takes it along.
GIVEN_FILE = "tst-desk-given.json"

#: What TST Desk writes itself in a ``.tst`` folder, below it, with the config
#: it copies here. Whatever else is there is the person's (TD-5581).
OWN_TST = ("config.yaml", *LEFT_OUT)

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
_VENV = "pyvenv.cfg"
#: And folders of any name that hold a tool's own marker: a virtualenv, and
#: the ``vendor`` folder Composer fills.
_MARKED_FOLDERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (_VENV, (_VENV, "CACHEDIR.TAG", "pip-selfcheck.json")),
    ("composer/installed.json", ("autoload.php",)),
)
#: The folders only ``venv``, ``pip`` and the packages it installs fill in a
#: virtualenv, on every system. Another folder in one is somebody's.
_VENV_FOLDERS = frozenset({"lib", "lib32", "lib64", "include", "man"})
#: And those they put files in that people use too: judged file by file (TD-5605).
_VENV_SHARED = frozenset({"bin", "scripts", "share", "etc"})
#: What ``venv`` and ``pip`` make in the first two themselves.
_VENV_PROGRAMS = re.compile(
    r"activate([._-].*)?|deactivate.*|pydoc\.bat|\N{MATHEMATICAL ITALIC SMALL PI}thon|"
    r"((python|pip|easy_install)w?[-\d.]*|wheel)|.*\.(exe|dll|pyd)",
    re.IGNORECASE,
)
#: Where an installed package lists its files, below a virtualenv.
_INSTALLED = (
    "[Ll]ib/site-packages/*.dist-info/RECORD",
    "[Ll]ib/*/*-packages/*.dist-info/RECORD",
    "[Ll]ib/*/*-packages/*.egg-info/installed-files.txt",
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

#: What a memory file is made with (:mod:`tstd.memory_store`): a comment.
_COMMENTS = re.compile(r"<!--.*?-->", re.DOTALL)

#: A folder with more results than this is named once, with their number.
_NAMED_ONE_BY_ONE = 3


@dataclass(frozen=True)
class IgnoredResult:
    """One ignored path as git lists it, and the results in it."""

    path: str  # below the copy's top, "/"-separated; a folder ends with "/"
    files: tuple[str, ...]
    own_repo: bool = False  # the entry is a repository inside the copy
    marked: bool = False  # git was told not to look at this tracked file
    commits: int = 0  # made in this repository inside the copy, and nowhere else
    stashes: int = 0  # put aside there with ``git stash``, which goes with it too

    @property
    def only_here(self) -> bool:
        return bool(self.commits or self.stashes)

    def names(self) -> list[str]:
        if self.only_here:
            kept = [f"{self.commits} commit{'s' if self.commits != 1 else ''}"] * bool(self.commits)
            if self.stashes:
                kept.append(f"{self.stashes} stash{'es' if self.stashes != 1 else ''}")
            many = ", ".join(kept)
            more = f", {len(self.files)} files" if len(self.files) > 1 else ""
            return [f"{shown(self.path)} ({many}{more})"]
        if len(self.files) <= _NAMED_ONE_BY_ONE:
            return [shown(f) for f in self.files]
        return [f"{shown(self.path)} ({len(self.files)} files)"]


def shown(path: str) -> str:
    """*path* fit for a message: bytes that are no text, and line breaks, replaced."""
    text = os.fsencode(path).decode("utf-8", "replace")
    return "".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in text)


def names_to_tick(paths: Iterable[str]) -> dict[str, str]:
    """Each of *paths* under the name a window has of it (TD-5605).

    That is the one that goes out: with what reads as a secret masked. Two files
    that look alike then get a number, so that each can be ticked by itself.
    """
    named: dict[str, str] = {}
    for path in paths:
        name = plain = redact_secrets(shown(path))
        number = 2
        while name in named:
            name, number = f"{plain} ({number})", number + 1
        named[name] = path
    return named


def own_tst(top: Path, path: str) -> bool:
    """A file TST Desk wrote itself in a ``.tst`` folder of the copy at *top*.

    By name (:data:`OWN_TST`), and a memory file as long as it holds only
    the comment it was made with. A plan or a note anybody else put there
    is the person's.
    """
    parts = path.rstrip("/").split("/")
    if ".tst" not in parts[:-1]:
        return False
    at = parts.index(".tst") + 1
    below = "/".join(parts[at:])
    if any(below.startswith(o) if o.endswith("/") else below == o for o in OWN_TST):
        return True
    return parts[at] == "memory" and _only_comments(top / path)


def _only_comments(path: Path) -> bool:
    try:
        return not _COMMENTS.sub("", path.read_text(encoding="utf-8")).strip()
    except (OSError, UnicodeDecodeError):
        return False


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


def _installed_files(venv: Path) -> frozenset[str]:
    """What the packages in *venv* list as theirs outside ``site-packages``."""
    found = set()
    for base in (venv, venv / "local"):
        for pattern in _INSTALLED:
            for listing in base.glob(pattern):
                # A wheel's paths count from ``site-packages``, an egg's from its own folder.
                wheel = listing.name == "RECORD"
                start = listing.parent.parent if wheel else listing.parent
                with contextlib.suppress(OSError):
                    text = listing.read_text(encoding="utf-8", errors="surrogateescape")
                    for line in text.splitlines():
                        name = line.rsplit(",", 2)[0].strip('"') if wheel else line
                        if name.startswith(("..", "/")):
                            found.add(os.path.normcase(os.path.normpath(start / name)))
    return frozenset(found)


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatchcase(name, p) for p in patterns)


class _Finder:
    """Walks the ignored paths of one copy. Blocking: runs in a thread."""

    def __init__(self, top: Path) -> None:
        self.top = top
        self._tools: dict[Path, tuple[str, ...] | None] = {}
        self._listed: dict[Path, frozenset[str]] = {}

    def _owner(self, folder: Path) -> tuple[str, ...] | None:
        if folder not in self._tools:
            self._tools[folder] = _tool_files(folder)
        return self._tools[folder]

    def _somebodys(self, folder: Path, name: str) -> bool:
        """*name* in the virtualenv *folder* is no folder ``venv`` or ``pip`` fills."""
        return _VENV in (self._owner(folder) or ()) and name.lower() not in _VENV_FOLDERS

    def _owned(self, rel: str, *, is_folder: bool = False) -> tuple[Path, tuple[str, ...]] | None:
        """The first tool's folder on the way to *rel*, and that tool's own files."""
        parts = rel.split("/")
        here = self.top
        for i, folder in enumerate(parts[:-1], start=1):
            here = here / folder
            files = self._owner(here)
            below = i < len(parts) - 1 or is_folder  # the next part is a folder too
            if files is not None and not (below and self._somebodys(here, parts[i])):
                return here, files
        return None

    def _is_product(self, rel: str) -> bool:
        """An installed package's, a cache's or a tool's own file."""
        path = self.top / rel
        owned = self._owned(rel)
        if owned is None:
            return _matches(path.name, _TOOL_FILES) or self._installed(rel)
        folder, files = owned
        loose = path.parent == folder and not path.is_symlink()
        return not loose or path.name.startswith(".") or _matches(path.name, files)

    def _installed(self, rel: str) -> bool:
        """In a virtualenv's folder people use too: what the installers put there (TD-5605)."""
        path = self.top / rel
        for venv in reversed(path.parents[: rel.count("/")]):
            if _VENV in (self._owner(venv) or ()):
                break
        else:
            return False
        inside = list(path.relative_to(venv).parts)
        if inside[0].lower() == "local":  # Debian's: a second set of the same folders
            del inside[0]
        if path.is_symlink() and path.resolve().is_relative_to(venv.resolve()):
            return True  # to another place in it
        if len(inside) < 2:
            return False
        first, second = inside[0].lower(), inside[1]
        if first in _VENV_FOLDERS:
            return True
        if first in ("bin", "scripts") and len(inside) == 2 and _VENV_PROGRAMS.fullmatch(second):
            return True
        # Manual pages, and what Jupyter's own commands turn on.
        if first in ("share", "etc") and second in ("man", "jupyter"):
            return True
        if first not in _VENV_SHARED:
            return False
        if venv not in self._listed:
            self._listed[venv] = _installed_files(venv)
        return os.path.normcase(os.path.normpath(path)) in self._listed[venv]

    def _walk(self, entry: str) -> Iterable[str]:
        rel = entry.rstrip("/")
        base = self.top / rel
        if base.is_symlink() or not base.is_dir():
            if os.path.lexists(base):
                yield rel
            return
        if self._owned(rel, is_folder=True) is not None:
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
                # Only a loose file in it can be a result, or somebody's own
                # folder in a virtualenv.
                folders[:] = [f for f in folders if self._somebodys(folder, f)]
            folders.sort()
        for error in unread:  # not readable is not empty
            yield Path(os.fsdecode(error.filename)).relative_to(self.top).as_posix()

    def find(self, entries: Iterable[str]) -> list[IgnoredResult]:
        found = []
        for entry in entries:
            files = tuple(
                rel
                for rel in self._walk(entry)
                if not own_tst(self.top, rel) and not self._is_product(rel)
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


#: How git's log words a new commit; a merge that only moves the branch is none.
_COMMITTED = re.compile(
    r"(commit|cherry-pick|revert|am|merge)\b|rebase (-i )?\((pick|reword|edit|squash|fixup)\)"
)


def _only_here(git_file: Path, copys_git: Path) -> tuple[int, int]:
    """Commits and stashes made in the submodule of *git_file* that go with the copy (TD-5581).

    A copy's submodules keep their git folders in the copy's own, so a
    commit made there is gone once the copy is removed, unless a remote has
    it, and so is what ``git stash`` put aside there (TD-5605). Read from
    git's own files: asking git inside a submodule would run it under a
    config the agent can write.
    """
    try:
        named = git_file.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
        folder = (git_file.parent / named).resolve()
        if not named or not folder.is_relative_to(copys_git.resolve()):
            return 0, 0
    except (OSError, UnicodeDecodeError):
        return 0, 0
    return _commits_made(folder), len(_log_lines(folder / "logs" / "refs" / "stash"))


def _log_lines(log: Path) -> list[str]:
    try:
        return log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _commits_made(folder: Path) -> int:
    elsewhere = _remote_commits(folder)
    count = 0
    for line in reversed(_log_lines(folder / "logs" / "HEAD")):
        ids, _tab, what = line.partition("\t")
        old, new = [*ids.split(" "), "", ""][:2]
        if not _COMMITTED.match(what) or what.endswith("Fast-forward"):
            continue
        if new not in elsewhere:
            count += 1
        if new in elsewhere or what.startswith("commit (amend)"):
            elsewhere.add(old)  # pushed along with it, or written anew by it
    return count


def _remote_commits(folder: Path) -> set[str]:
    """What the remotes of the repository in *folder* had when it last asked."""
    found: set[str] = set()
    with contextlib.suppress(OSError):
        for line in (folder / "packed-refs").read_text(encoding="utf-8").splitlines():
            commit, _space, name = line.partition(" ")
            if name.startswith("refs/remotes/"):
                found.add(commit)
    for here, _folders, names in os.walk(folder / "refs" / "remotes"):
        for name in names:
            with contextlib.suppress(OSError, UnicodeDecodeError):
                found.add((Path(here) / name).read_text(encoding="utf-8").strip())
    return found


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
        inner = [
            _only_here(top / rel, given_file.parent) for rel in found.files if rel.endswith("/.git")
        ]
        commits, stashes = (sum(n) for n in zip(*inner, strict=True)) if inner else (0, 0)
        if files or commits or stashes:
            left.append(replace(found, files=files, commits=commits, stashes=stashes))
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


def _present(top: Path, rels: Iterable[str]) -> tuple[list[str], dict[str, bytes]]:
    """Of *rels*, the files there are, and the links with what each points at."""
    files: list[str] = []
    links: dict[str, bytes] = {}
    for rel in rels:
        with contextlib.suppress(OSError):
            mode = (top / rel).lstat().st_mode
            if stat.S_ISLNK(mode):
                links[rel] = os.fsencode((top / rel).readlink())
            elif stat.S_ISREG(mode):
                files.append(rel)
    return files, links


async def marked_edits(top: Path, env: Mapping[str, str]) -> list[str]:
    """Tracked files git was told not to look at, and that are changed (TD-5581).

    ``--skip-worktree`` and ``--assume-unchanged`` keep a file out of ``git
    status``. One that is not on disk is only not checked out (a sparse
    checkout marks those), so nothing of it can be lost.
    """
    listed = await checked_git(top, "ls-files", "-v", "-z", env=env)
    marked = [
        os.fsdecode(line[2:])
        for line in listed.split(b"\0")
        if line[:1] == b"S" or line[:1].islower()
    ]
    if not marked:
        return []
    files, links = await asyncio.to_thread(_present, top, marked)
    if not files and not links:
        return []
    held = await tracked_blobs(top, [*files, *links], env)
    now = dict(zip(files, await blob_ids(top, files, held, env, write=False), strict=True))
    pointed = await read_blobs(top, [held[rel][1] for rel in links if rel in held], env)
    return [
        rel
        for rel in marked
        if (rel in now and now[rel] != held.get(rel, ("", ""))[1])
        or (rel in links and links[rel] != pointed.get(held.get(rel, ("", ""))[1]))
    ]


async def ignored_results(
    top: Path,
    main_top: Path,
    entries: list[str],
    env: Mapping[str, str],
    marked: Iterable[str] = (),
) -> tuple[IgnoredResult, ...]:
    """The results among a copy's ignored *entries*, as ``git status`` lists them,
    and among the *marked* files (:func:`marked_edits`)."""
    quiet = set(marked)
    if not entries and not quiet:
        return ()
    given_file = await _given_file(top, env)
    found = await asyncio.to_thread(_results, top, main_top, [*entries, *sorted(quiet)], given_file)
    return tuple(replace(n, marked=n.path in quiet) for n in found)


def _write_given(top: Path, entries: list[str], given_file: Path) -> None:
    given = {}
    for found in _Finder(top).find(entries):
        for rel in found.files:
            with contextlib.suppress(OSError):  # gone meanwhile
                given[rel] = _stamp((top / rel).lstat())
    put(given_file.parent, given_file.name, json.dumps(given).encode())


async def record_given(top: Path, entries: list[str], env: Mapping[str, str]) -> None:
    """Remember the ignored files a copy has before the agent's first turn."""
    given_file = await _given_file(top, env)
    await write_off_loop(_write_given, top, entries, given_file)


def bring(found: Iterable[IgnoredResult], top: Path, main_top: Path) -> tuple[list[str], list[str]]:
    """Copy ignored results into the main checkout: ``(brought, left behind)``, by name.

    One entry goes over whole or not at all, so half of an older build is
    never mixed with half of a newer one. It is left behind when the main
    checkout has another file at one of its paths, when a link there leads
    out of the checkout, when it holds a repository of its own, when git was
    told to leave the file alone, and when the copying fails.
    """
    brought: list[str] = []
    left: list[str] = []
    for entry in found:
        fits = not (entry.own_repo or entry.marked) and all(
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
            folders += [p for p in reversed(dst.parents) if not os.path.lexists(p)]
            source = top / rel
            with held(source.parent, top) as come, held(dst.parent, main_top, make=True) as go:
                files.append(dst)
                copy_entry(come / source.name, go / dst.name)
    except OSError:
        for made in reversed(files):
            with contextlib.suppress(OSError), held(made.parent, main_top) as folder:
                (folder / made.name).unlink()
        for made in reversed(folders):
            with contextlib.suppress(OSError), held(made.parent, main_top) as folder:
                (folder / made.name).rmdir()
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
    "marked_edits",
    "names_to_tick",
    "own_tst",
    "record_given",
    "same_file",
    "shown",
]
