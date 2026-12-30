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
from ..undo_place import reach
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


def _now_ns() -> int:
    """The clock that files get their times from."""
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            return time.clock_gettime_ns(_COARSE)
    return time.time_ns()


def _entries(
    top: Path, deep: bool = True, skip: Collection[bytes] = ()
) -> Iterator[tuple[str, os.DirEntry[bytes]]]:
    """The path of all that lies below *top*, with its entry. Never through a link."""
    whole, todo = os.fsencode(top), [b""]
    while todo:
        rel = todo.pop()
        with contextlib.suppress(OSError), reach(whole, rel, listed=True) as here:
            for name, entry in here.entries():
                full = here.full + b"/" + name
                if full in skip:
                    continue
                yield os.fsdecode(full), entry
                below = rel + b"/" + name if rel else name
                if deep and entry.is_dir(follow_symlinks=False) and len(below) < _LONGEST:
                    todo.append(below)


@contextlib.contextmanager
def _folder(folder: Path, top: Path) -> Iterator[Path]:
    """*folder* below *top*, held open with no symlink on the way."""
    rel = b"" if folder == top else os.fsencode(folder.relative_to(top))
    with reach(os.fsencode(top), rel) as here:
        yield Path(os.fsdecode(here.path(b"")))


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
        links = self._take_in()
        self._known = {path: (to, os.path.realpath(path)) for path, to in links.items()}

    def look(self, ran: bool) -> list[str]:
        """Move the links aside that came since the last look; one note for each.

        *ran*: whether anything of a command was alive in the space since then.
        """
        notes: list[str] = []
        before = self._was, self._since, self._tips
        links = self._take_in()
        new = self._new(links)
        if not ran:
            self._known = {path: (to, os.path.realpath(path)) for path, to in links.items()}
        elif new:
            self._was, self._since, self._tips = before
            self._places = None
            seen: set[str] = set()
            while new:
                link = new.pop()
                if link in seen:
                    continue
                seen.add(link)
                notes += self._move(link)
                if self._was.get(link, (0, False))[1]:  # the folder is back, maybe with links in it
                    new += self._new(self._links(_entries(Path(link))))
            self._take_in()
        return notes

    def _new(self, links: dict[str, str]) -> list[str]:
        """Those of *links* to move, sorted so ``pop()`` takes them in path order."""
        out: list[str] = []
        for path, to in links.items():
            end = os.path.realpath(path)
            if self._known.get(path) != (to, end) and self._leads_out(end):
                out.append(path)
        return sorted(out, reverse=True)

    def _leads_out(self, end: str) -> bool:
        """Whether *end* lies where a command may not write. Git's own ``HEAD`` can be a link."""

        def below(place: str, tops: list[str]) -> bool:
            return any(place == top or place.startswith(top + "/") for top in tops)

        return below(end, self._shut) or not below(end, self._open)

    def _looked_at(self) -> Iterator[tuple[str, os.DirEntry[bytes]]]:
        for folder in self._walls.flat:
            yield from _entries(folder, deep=False)
        for folder in self._walls.deep:
            yield from _entries(folder)

    def _links(self, entries: Iterable[tuple[str, os.DirEntry[bytes]]]) -> dict[str, str]:
        """The links among *entries* and what they say, but for those that a look moved."""
        links = {}
        top = os.fspath(self._walls.top)
        for path, entry in entries:
            if entry.is_symlink() and not (os.path.dirname(path) == top and _ASIDE.search(path)):
                with contextlib.suppress(OSError):
                    links[path] = os.readlink(path)
        return links

    def _take_in(self) -> dict[str, str]:
        """Remember what stands where now; the links there are."""
        self._since = _now_ns()
        was, tips = self._was, self._tips
        self._was, self._tips = {}, {}
        entries = list(self._looked_at())
        for path, entry in entries:
            if entry.is_symlink():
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
        return self._links(entries)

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
            with _folder(path.parent, top) as folder:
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
                for path, entry in _entries(folder, skip=shut)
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
