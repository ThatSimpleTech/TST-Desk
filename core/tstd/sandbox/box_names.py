"""The names in a project that a chat's lasting space may not plant (TD-5592).

A wall can only be laid on what is there. ``.git``, ``.tst`` or a steering
file that is missing when the space opens can be made from inside, and a
process that a command left behind can do so long after the command and its
check. Git outside then runs what the planted ``.git/config`` says.

So the two folders are held: a missing one is made, empty, before the space
opens, and shut like a real one. Git passes over an empty ``.git``, and
``git init`` outside fills it. It goes again with the last space that needs it.

Of a ``.git`` that is open in there (:mod:`.git_walls`), the same goes for each
name in it that is shut and missing, and for a file of the project that git's
settings include.

A steering file can't be held so, since an empty one would show up in the
project. It is looked at instead: after a command, before the next one, and
once more when nothing in the space is alive any longer. So are links in an
open ``.git``.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import tempfile
from pathlib import Path

from ..shell_sandbox import guard_restore, guard_snapshot
from .git_walls import HELD_FILES, HELD_TEXT, git_walls, links_in, taken_in

_FOLDERS = (".git", ".tst")


def _same(fd: int, path: Path) -> bool:
    """Whether *path* is still the folder that is open as *fd*."""
    with contextlib.suppress(OSError):
        return os.path.samestat(os.fstat(fd), path.lstat())
    return False


def _make(path: Path, says: str | None) -> None:
    """Make the missing folder, or the file with all of *says* in it at once.

    Raises:
        OSError: Something is there, or it can't be made.
    """
    if says is None:
        path.mkdir()
        return
    if os.path.lexists(path):
        return
    fd, draft = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as file:
            file.write(says)
        os.link(draft, path)
    finally:
        os.unlink(draft)


def _as_made(fd: int, says: str | None) -> bool:
    """Whether the folder or file that is open as *fd* is one of those made here, unused."""
    if says is None:
        return not os.listdir(fd)
    with contextlib.suppress(OSError):
        return os.pread(fd, len(says) + 1, 0) == says.encode()
    return False


class Names:
    """The guarded names of one project while a space is open for it."""

    def __init__(self, workspace: str) -> None:
        self._workspace = workspace
        self._held: list[tuple[int, Path, str | None]] = []
        for name in _FOLDERS:
            self._hold(Path(workspace) / name)
        self._git = git_walls(Path(workspace))
        if self._git is not None:
            for path in self._git.shut:
                self._hold(path)
        # Git passes over such a file that isn't there; made from inside it would be read.
        for path in taken_in(Path(workspace)).missing:
            self._hold(path, HELD_TEXT)
        self._links = links_in(self._git) if self._git is not None else set()
        self._seen = guard_snapshot(workspace)

    def _hold(self, path: Path, says: str | None = None) -> None:
        says = says or HELD_FILES.get(path.name)
        while True:
            # Where it can't be made, a command can't make it either.
            with contextlib.suppress(OSError):
                _make(path, says)
            kind = os.O_DIRECTORY if says is None else os.O_NONBLOCK
            try:
                fd = os.open(path, os.O_RDONLY | kind | os.O_NOFOLLOW | os.O_CLOEXEC)
            except OSError:
                return  # a file, as in a linked worktree, or a link: looked at instead
            if not _as_made(fd, says):
                os.close(fd)
                return
            # Shared by every space that needs the folder, of any engine.
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if _same(fd, path):
                self._held.append((fd, path, says))
                return
            os.close(fd)  # the last space took it away just now

    def look(self, ran: bool) -> list[str]:
        """What became of the names since the last look; one note for each.

        *ran*: whether anything of a command was alive in the space since
        then. If not, somebody outside did it, and it stays. If so, what now
        stands at a name is moved aside, never deleted, as after any command
        in the closed-off space. But a steering file that was there was shut,
        and only from outside can another be put in its place: it stays too,
        with a note, because the new one is open to what still runs in there.
        """
        now = guard_snapshot(self._workspace)
        notes: list[str] = []
        blamed = {}
        for name, was in self._seen.items():
            if not ran or now[name] == was:
                continue
            if was.kind != "real":
                blamed[name] = was
            elif now[name].kind == "missing":
                continue  # a command can't take a shut name away
            elif name in _FOLDERS:
                blamed[name] = was
            else:
                notes.append(
                    f"{name} was replaced from outside while the closed-off space was open. "
                    "Read it again: a command that was still running could write to the new one"
                )
        notes += guard_restore(self._workspace, blamed)
        notes += self._unlinked(ran)
        # Not a fresh look: what was planted again meanwhile must not pass for old.
        self._seen = now | blamed
        return notes

    def _unlinked(self, ran: bool) -> list[str]:
        """Take away what links a command left in the open ``.git``; a note for each."""
        if self._git is None:
            return []
        notes = []
        now = links_in(self._git)
        for link in sorted(now - self._links) if ran else ():
            with contextlib.suppress(OSError):
                to = os.readlink(link)
                os.unlink(link)
                now.discard(link)
                notes.append(
                    f"blocked: the command in the closed-off space put a link to {to} at {link}, "
                    "where git would write through it; the link was removed"
                )
        self._links = now
        return notes

    def accept(self, name: str) -> None:
        """*name* as it stands now is the app's own doing."""
        self._seen[name] = guard_snapshot(self._workspace)[name]

    def let_go(self) -> None:
        """Take what is held away again, if it is still as made and nobody else needs it."""
        held, self._held = self._held, []
        for fd, path, says in held:
            with contextlib.suppress(OSError):  # another space holds it, or it is in use now
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if _same(fd, path) and _as_made(fd, says):
                    path.rmdir() if says is None else path.unlink()
            os.close(fd)
