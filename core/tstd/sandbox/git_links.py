"""Links that a command leaves in an open ``.git`` (TD-5592).

A link is the way out that no mount can shut. Git outside follows one at ``logs/HEAD`` and writes
into the file it leads to, and where a folder of ``refs`` is one, ``git gc`` deletes what it finds
there. The agent's git and the app's run behind walls of their own (:mod:`.git_outside`). The
person's, in a terminal, does not. So a new link that leads out of what a command may write is
moved aside. One that was there when the space opened stays, and so does one that somebody outside
makes while nothing runs in there.

It goes to the top of the git folder under ``.blocked-<time>``. Git reads no name there that it
doesn't know, but where the link stood it would still follow it under any other name.

What the link took the place of is put back if it is still somewhere in the git folder. Git makes a
missing log anew, but not ``HEAD`` or a branch, so what those say is remembered.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import stat
import sys
import time
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path

from ..held_folder import held, put
from ..shell_sandbox import aside
from ..undo_place import WINDOWS, Place, reach
from .git_walls import GitWalls

_ASIDE = re.compile(r"\.blocked-\d{14}(-\d+)?$")
#: A log's first line, up to when it was written.
_LOGGED = re.compile(rb"[0-9a-f]{40,64} [0-9a-f]{40,64} .*> (\d+) [+-]\d{4}\b")
#: The longest path on Linux; git can't name what lies deeper.
_LONGEST = 4096
#: Leave room for ``.blocked-<time>-<n>`` within Linux's 255-byte filename limit.
_MAX_ASIDE_BYTES = 200
#: More than ``HEAD`` or a branch ever says.
_TIP = 4096
#: Linux's ``CLOCK_REALTIME_COARSE`` (not exposed on ``time`` until Python 3.13).
_COARSE: int = getattr(time, "CLOCK_REALTIME_COARSE", 5)
#: The link is gone, or a program is swapping it: the look after that program sees what it left.
_SWAPPED = (errno.ENOENT, errno.ENOTDIR, errno.EINVAL)
_LIST_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_READ_SEARCH = stat.S_IRUSR | stat.S_IXUSR


def _now_ns() -> int:
    """The clock that files get their times from."""
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            return time.clock_gettime_ns(_COARSE)
    return time.time_ns()


def _listed_entries(here: Place) -> list[tuple[bytes, os.DirEntry[bytes]]]:
    """The entries of *here*, opened from its own directory fd so mode changes take effect."""
    if here.fd is None:
        return here.entries()
    fd = os.open(b".", _LIST_FLAGS, dir_fd=here.fd)
    with Place(fd, here.full) as listed:
        return listed.entries()


def _ensure_mode(here: Place, need: int) -> int | None:
    """Ensure *here* has all *need* owner bits; return prior mode if changed, else None."""
    if WINDOWS:
        return None
    mode = stat.S_IMODE(here.stat().st_mode)
    if (mode & need) == need:
        return None
    here.set_own_mode(mode | need)
    return mode


def _entries(
    top: Path,
    deep: bool = True,
    skip: Collection[bytes] = (),
    unreadable: list[str] | None = None,
) -> Iterator[tuple[str, os.DirEntry[bytes], tuple[str, str] | None]]:
    """The path of all that lies below *top*, its entry, and ``(readlink, realpath)`` for links.

    Never walks through a symlink. Temporarily adds owner read/search bits to user-owned
    directories (e.g. ``chmod 0100`` or ``0000``) via their open directory fd so a command cannot
    hide links behind restrictive modes, and records any directory that still cannot be inspected
    into *unreadable*.
    """
    try:
        root = reach(os.fsencode(top), listed=False)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as e:
        if unreadable is not None and e.errno in (errno.EACCES, errno.EPERM):
            unreadable.append(f"{top}: {e}")
        return

    def _walk(
        here: Place, rel_len: int
    ) -> Iterator[tuple[str, os.DirEntry[bytes], tuple[str, str] | None]]:
        restore: int | None = None
        try:
            with contextlib.suppress(OSError):
                restore = _ensure_mode(here, _READ_SEARCH)
            try:
                items = _listed_entries(here)
            except OSError as e:
                if unreadable is not None and e.errno in (errno.EACCES, errno.EPERM):
                    unreadable.append(f"{os.fsdecode(here.full)}: {e}")
                return
            for name, entry in items:
                full = here.full + b"/" + name
                if full in skip:
                    continue
                decoded = os.fsdecode(full)
                link_info: tuple[str, str] | None = None
                if entry.is_symlink():
                    with contextlib.suppress(OSError):
                        link_info = (os.fsdecode(here.readlink(name)), os.path.realpath(decoded))
                yield decoded, entry, link_info
                child_len = rel_len + 1 + len(name) if rel_len else len(name)
                if deep and entry.is_dir(follow_symlinks=False) and child_len < _LONGEST:
                    try:
                        child = here.folder(name, listed=False)
                    except (FileNotFoundError, NotADirectoryError):
                        continue
                    except OSError as e:
                        if unreadable is not None and e.errno in (errno.EACCES, errno.EPERM):
                            unreadable.append(f"{decoded}: {e}")
                        continue
                    with child:
                        yield from _walk(child, child_len)
        finally:
            if restore is not None:
                with contextlib.suppress(OSError):
                    here.set_own_mode(restore)

    with root:
        yield from _walk(root, 0)


@contextlib.contextmanager
def _folder(folder: Path, top: Path, *, writable: bool = False) -> Iterator[Path]:
    """*folder* below *top*, held open with no symlink on the way.

    When *writable* is true, ensures *top*, intermediate directories and *folder* have owner rwx
    via their open directory fds so ``chmod 0500``/``0100`` cannot pin an outbound link in place.
    """
    parts = () if folder == top else tuple(map(os.fsencode, folder.relative_to(top).parts))
    here = reach(os.fsencode(top), listed=False)
    try:
        if writable:
            with contextlib.suppress(OSError):
                _ensure_mode(here, stat.S_IRWXU)
        for part in parts:
            if writable:
                with contextlib.suppress(OSError):
                    _ensure_mode(here, stat.S_IRWXU)
            deeper = here.folder(part, listed=False)
            here.close()
            here = deeper
        if writable:
            with contextlib.suppress(OSError):
                _ensure_mode(here, stat.S_IRWXU)
        yield Path(os.fsdecode(here.path(b"")))
    finally:
        here.close()


def _aside_name(path: Path, top: Path) -> Path:
    """Where at the top of *top* a moved link goes, never too long for the filesystem."""
    rel = "-".join(path.relative_to(top).parts)
    raw = os.fsencode(rel)
    if len(raw) > _MAX_ASIDE_BYTES:
        rel = f"link-{hashlib.sha256(raw).hexdigest()[:16]}"
    return aside(top / rel)


def _read(file: Path, most: int) -> bytes:
    """The first *most* bytes of a file that is no link."""
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        return os.read(fd, most) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
    finally:
        os.close(fd)


class GitLinks:
    """The links in the open git of one project, while a space is open for it."""

    def __init__(self, walls: GitWalls) -> None:
        self._walls = walls
        self._open = [os.path.realpath(path) for path in walls.open]
        self._shut = [os.path.realpath(path) for path in walls.shut]
        # As of the last look: inode and whether it is a folder, for all that is no link.
        self._was: dict[str, tuple[int, bool]] = {}
        self._since = 0
        self._tips: dict[str, bytes] = {}
        # While links are moved: the path of each inode in the git folder, once it is asked for.
        self._places: dict[int, str] | None = None
        self._known: dict[str, tuple[str, str]] = {}
        self._known = self._take_in()

    def look(self, ran: bool) -> list[str]:
        """Move the links aside that came since the last look; one note for each.

        *ran*: whether anything of a command was alive in the space since then.
        """
        notes: list[str] = []
        before = self._was, self._since, self._tips
        unreadable: list[str] = []
        links = self._take_in(unreadable)
        new = self._new(links)
        if not ran:
            self._known = links
        else:
            if new:
                self._was, self._since, self._tips = before
                self._places = None
                seen: set[str] = set()
                while new:
                    link = new.pop()
                    if link in seen:
                        continue
                    seen.add(link)
                    notes += self._move(link)
                    if self._was.get(link, (0, False))[1]:  # folder is back, maybe with links
                        new += self._new(self._links(_entries(Path(link), unreadable=unreadable)))
                self._take_in()
            for missed in unreadable:
                notes.append(f"blocked: could not inspect {missed} in .git for links")
        return notes

    def _new(self, links: dict[str, tuple[str, str]]) -> list[str]:
        """Those of *links* to move, sorted so ``pop()`` takes them in path order."""
        out: list[str] = []
        for path, (to, end) in links.items():
            if self._known.get(path) != (to, end) and self._leads_out(end):
                out.append(path)
        return sorted(out, reverse=True)

    @staticmethod
    def _below(place: str, tops: list[str]) -> bool:
        return any(place == top or place.startswith(top + "/") for top in tops)

    def _leads_out(self, end: str) -> bool:
        """Whether *end* lies where a command may not write, or is a directory.

        Git's own legacy ``HEAD`` is a link to a file, never a directory; a new directory symlink
        under ``.git`` can either reach a shut ancestor (e.g. ``../..``) or hide outbound links in
        an arbitrary folder outside ``GITS_OWN``.
        """
        return (
            self._below(end, self._shut) or not self._below(end, self._open) or os.path.isdir(end)
        )

    def _looked_at(
        self, unreadable: list[str] | None = None
    ) -> Iterator[tuple[str, os.DirEntry[bytes], tuple[str, str] | None]]:
        top_real = os.path.realpath(self._walls.top)
        shut_bytes = {os.fsencode(path) for path in self._walls.shut}
        deep_bytes = {os.fsencode(path) for path in self._walls.deep}
        seen_dirs = {os.path.realpath(path) for path in self._walls.deep}
        extra_dirs: list[str] = []

        def maybe_follow(link_info: tuple[str, str] | None) -> None:
            if link_info is None:
                return
            _, end = link_info
            if (
                end not in seen_dirs
                and os.path.isdir(end)
                and self._below(end, self._open)
                and not self._below(end, self._shut)
                and (end == top_real or end.startswith(top_real + "/"))
            ):
                seen_dirs.add(end)
                extra_dirs.append(end)

        # Ensure top itself is searchable during inspection (e.g. if a command ran chmod 0100 .git).
        top_restore: int | None = None
        top_place: Place | None = None
        with contextlib.suppress(OSError):
            top_place = reach(os.fsencode(self._walls.top), listed=False)
            top_restore = _ensure_mode(top_place, _READ_SEARCH)
        try:
            for folder in self._walls.flat:
                for path, entry, info in _entries(folder, deep=False, unreadable=unreadable):
                    maybe_follow(info)
                    yield path, entry, info
            for folder in self._walls.deep:
                for path, entry, info in _entries(folder, unreadable=unreadable):
                    maybe_follow(info)
                    yield path, entry, info
            skip_extra = shut_bytes | deep_bytes
            while extra_dirs:
                target_dir = extra_dirs.pop()
                for path, entry, info in _entries(
                    Path(target_dir), deep=True, skip=skip_extra, unreadable=unreadable
                ):
                    maybe_follow(info)
                    yield path, entry, info
        finally:
            if top_place is not None:
                if top_restore is not None:
                    with contextlib.suppress(OSError):
                        top_place.set_own_mode(top_restore)
                top_place.close()

    def _links(
        self, entries: Iterable[tuple[str, os.DirEntry[bytes], tuple[str, str] | None]]
    ) -> dict[str, tuple[str, str]]:
        """The links among *entries* and ``(readlink, realpath)``, skipping moved links."""
        links: dict[str, tuple[str, str]] = {}
        top = os.fspath(self._walls.top)
        for path, entry, info in entries:
            if (
                info is not None
                and entry.is_symlink()
                and not (os.path.dirname(path) == top and _ASIDE.search(path))
            ):
                links[path] = info
        return links

    def _take_in(self, unreadable: list[str] | None = None) -> dict[str, tuple[str, str]]:
        """Remember what stands where now; the links there are."""
        self._since = _now_ns()
        was, tips = self._was, self._tips
        self._was, self._tips = {}, {}
        links: dict[str, tuple[str, str]] = {}
        top = os.fspath(self._walls.top)
        for path, entry, info in self._looked_at(unreadable):
            if entry.is_symlink():
                if info is not None and not (os.path.dirname(path) == top and _ASIDE.search(path)):
                    links[path] = info
                continue
            now = self._was[path] = (entry.inode(), entry.is_dir(follow_symlinks=False))
            if now[1] or not self._is_tip(path):
                continue
            # Git changes one of these by putting a new file in its place.
            tip = tips.get(path) if was.get(path) == now else None
            if tip is None:
                with contextlib.suppress(OSError):
                    tip = _read(Path(path), _TIP)
            if tip is not None and len(tip) < _TIP:
                self._tips[path] = tip
        return links

    def _is_tip(self, path: str) -> bool:
        folder, name = os.path.split(path)
        if name == "HEAD" and Path(folder) in self._walls.flat:
            return True
        return any(
            path.startswith(os.fspath(base / "refs") + "/")
            for base in (self._walls.top, *self._walls.flat)
        )

    def _move(self, link: str) -> list[str]:
        """Move *link* aside and put back what it took the place of."""
        path, top = Path(link), self._walls.top
        said = "the command in the closed-off space put a link"
        to = ""
        try:
            with _folder(path.parent, top, writable=True) as folder:
                here = folder / path.name
                to = os.readlink(here)
                to_place = _aside_name(path, top)
                os.rename(here, to_place)
                if not to_place.is_symlink():  # a program put the file back just now
                    os.rename(to_place, here)
                    return []
                back = self._put_back(link, here)
        except OSError as e:
            if e.errno in _SWAPPED:
                return []
            return [f"{said} to {to} at {link}, and it could not be moved: {e}"]
        return [
            f"blocked: {said} to {to} at {link}, where git would write through it; "
            f"moved it to {to_place}{back}"
        ]

    def _put_back(self, link: str, here: Path) -> str:
        """Put what was at *link* back to *here*; what to say of it."""
        try:
            if link in self._tips:
                put(here.parent, here.name, self._tips[link])
            elif link in self._was:
                if not self._fetch(link, here):
                    return self._make(link, here) if self._was[link][1] else ""
            elif link in self._known:
                target, expected = self._known[link]
                if os.path.realpath(os.path.join(os.path.dirname(link), target)) != expected:
                    return ""
                os.symlink(target, here)
            else:
                return ""
        except OSError as e:
            return f"; what was there could not be put back: {e}"
        return "; put back what was there"

    def _fetch(self, link: str, here: Path) -> bool:
        """Put back to *here* what was at *link*, if it lies elsewhere in the git folder now."""
        inode, is_folder = self._was[link]
        if self._places is None:
            shut = {os.fsencode(path) for path in self._walls.shut}
            self._places = {
                entry.inode(): path
                for folder in self._walls.open
                for path, entry, _ in _entries(folder, skip=shut)
                if not entry.is_symlink()
            }
        place = self._places.get(inode)
        # A second name of the same file, which it had before, stays.
        if place is None or self._was.get(place, (0, False))[0] == inode:
            return False
        with _folder(Path(place).parent, self._walls.top) as folder:
            there = folder / os.path.basename(place)
            if not self._is_it(link, there):
                return False
            os.rename(there, here)
        if is_folder:
            self._places = None  # what lies in it has other paths now
        return True

    def _is_it(self, link: str, there: Path) -> bool:
        """Whether *there* is what was at *link*, and not something new with its old inode."""
        inode, is_folder = self._was[link]
        try:
            now = there.lstat()
        except OSError:
            return False
        want = stat.S_IFDIR if is_folder else stat.S_IFREG
        if now.st_ino != inode or stat.S_IFMT(now.st_mode) != want:
            return False
        if is_folder:
            with contextlib.suppress(OSError), os.scandir(there) as entries:
                return any(self._was.get(f"{link}/{e.name}", (0,))[0] == e.inode() for e in entries)
            return False
        if now.st_mtime_ns <= self._since:
            return True
        # Git writes on in a log. A new one begins later.
        with contextlib.suppress(OSError):
            begun = _LOGGED.match(_read(there, _TIP))
            return begun is not None and int(begun[1]) <= self._since // 10**9
        return False

    def _make(self, link: str, here: Path) -> str:
        """Make the folder that was at *link* again, with the branches it held."""
        here.mkdir()
        for path, tip in self._tips.items():
            if path.startswith(link + "/"):
                with held(Path(path).parent, self._walls.top, make=True) as folder:
                    put(folder, os.path.basename(path), tip)
        return "; made the folder again"


__all__ = ["GitLinks"]
