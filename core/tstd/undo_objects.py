"""The objects of a project's own ``.git``, kept so that a ruined history comes back (TD-5585).

git never changes an object once it is written, and deletes one only when it
tidies up. So each is linked: a second name in the store, which takes no room
as long as git has the object too. The few other files of ``.git`` (branches,
the index, the settings) change, and are kept like the project's small files.

What git writes again by itself (``multi-pack-index``, ``commit-graph``) is
left out. A folder is listed only when its time says that something in it is
new, so a look at a large history costs a few hundred ``stat`` calls.

Each look also gives the objects as a whole a *mark* that stands in the index
at ``.git/objects``: another one when objects that were kept are gone or are
not what they were. So a history that was wiped shows as a change.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import secrets
import shutil
import stat
import time
import zlib
from collections.abc import Callable
from pathlib import Path

from . import undo_big
from .undo_pack import NOT_KEPT, OBJECTS, digest
from .undo_place import WINDOWS, Place, reach
from .undo_scan import HALF, Unreadable, racy

_NOT_OBJECTS = (b"tmp_", b"incoming-", b"multi-pack-index", b"commit-graph", HALF)
_CHUNK = 1 << 20


def _is_object(folder: bytes, name: bytes) -> bool:
    if folder == b"info":
        return name == b"alternates"  # where a clone finds the rest of its objects
    return not name.startswith(_NOT_OBJECTS) and not name.endswith(b".lock")


class GitObjects:
    """The kept objects of one pack's repositories. The caller holds a lock around it.

    A store of objects is named by the project's top and the path below it.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        #: A folder of objects, its time when it was listed (0: it wasn't
        #: there), and which of the kept ones it lacked.
        self._seen: dict[bytes, tuple[int, bytes]] = {}

    def _home(self, objects: bytes) -> bytes:
        return os.fsencode(self.folder) + b"/" + digest(objects).hex().encode()

    # ── Keeping ──────────────────────────────────────────────────────────

    def keep(self, top: bytes, objects: bytes) -> bytes:
        """Link what is new; the mark of the store as it is now."""
        full = top + b"/" + objects
        home, lacks, no_room, stack = self._home(full), [], [], [b""]
        named = Path(os.fsdecode(home) + ".path")
        if not named.exists():
            named.parent.mkdir(parents=True, exist_ok=True)
            named.touch(0o600)
            named.write_bytes(full)
        while stack:
            rel = stack.pop()
            here = full + b"/" + rel if rel else full
            target = home + b"/" + rel if rel else home
            try:
                place = reach(top, objects + b"/" + rel if rel else objects, listed=True)
            except (FileNotFoundError, NotADirectoryError):
                if self._seen.get(here, (1, b""))[0]:
                    self._seen[here] = (0, _names_of_all(target) if rel else b"all")
                lacks.append(self._seen[here][1])
                continue
            except OSError as e:
                raise Unreadable("read") from e
            with place:
                st = place.stat()
                # A folder's own time moves with every name in it, but not
                # with one in a folder below: those are looked at each time.
                seen = self._seen.get(here)
                if seen is not None and rel and seen[0] == st.st_mtime_ns:
                    lacks.append(seen[1])
                    continue
                began = time.time_ns()
                folders, gone, too_big = _keep_folder(place, rel, target, st.st_dev)
            lacks.append(gone)
            no_room += [rel + b"/" + name if rel else name for name in too_big]
            stack += [rel + b"/" + name if rel else name for name in folders]
            if not folders and not too_big and not racy(st, began):
                self._seen[here] = (st.st_mtime_ns, gone)
        lacked = digest(b"\0".join(sorted(filter(None, lacks)))) if any(lacks) else b""
        missing = self._note_missing(home, no_room)
        if missing:
            return (
                NOT_KEPT + b"room %d:" % len(missing) + digest(b"\0".join(missing)).hex().encode()
            )
        return OBJECTS + lacked

    def _note_missing(self, home: bytes, new: list[bytes]) -> list[bytes]:
        """The objects of the store that there was no room to keep, now or earlier."""
        listed = Path(os.fsdecode(home) + ".missing")
        before = listed.read_bytes().split(b"\n") if listed.exists() else []
        missing = sorted({n for n in (*before, *new) if n and not os.path.lexists(home + b"/" + n)})
        if missing != before and (before or missing):
            listed.touch(0o600)
            listed.write_bytes(b"\n".join(missing))
        return missing

    def stores_in(self, folder: bytes) -> list[bytes]:
        """The object stores that were kept from *folder* (absolute), as paths below it."""
        stores = [p.read_bytes() for p in self.folder.glob("*.path")]
        start = folder + b"/"
        return sorted(path[len(start) :] for path in stores if path.startswith(start))

    # ── Bringing back ────────────────────────────────────────────────────

    def bring_back(
        self,
        top: bytes,
        objects: bytes,
        make: Callable[[bytes], Place],
        since: float,
    ) -> str | None:
        """Make every kept object of the store what it was; why it isn't whole, or None.

        One that git's own hash says is good stays, whoever wrote it. *make*
        opens a folder of the project, making it when it isn't there. *since*:
        an object written over in place after that moment took the kept one with
        it, for the two are one file.
        """
        home, ruined = self._home(top + b"/" + objects), False
        for here, _folders, names in os.walk(home):
            rel = os.path.relpath(here, home).replace(b"\\", b"/")
            if not names and rel != b".":
                continue
            with make(objects if rel == b"." else objects + b"/" + rel) as place:
                for name in names:
                    kept = here + b"/" + name
                    there = place.lstat(name)
                    if there is None:
                        _give(kept, place, name)
                    elif os.path.samestat(there, os.lstat(kept)):
                        late = there.st_mtime > since
                        ruined |= late and _is_whole(kept, rel, name) is False
                    elif not _alike(place, name, there, kept):
                        good = _is_whole(place.path(name), rel, name)
                        if good is not True and _is_whole(kept, rel, name) is False:
                            ruined = True
                        elif good is not True:
                            _give(kept, place, name)
        _drop_ruined_notes(top, objects)
        if ruined:
            return "overwritten"
        listed = Path(os.fsdecode(home) + ".missing")
        for path in listed.read_bytes().split(b"\n") if listed.exists() else ():
            folder, _, name = path.rpartition(b"/")
            with make(objects + b"/" + folder if folder else objects) as place:
                if place.lstat(name) is None and not os.path.lexists(home + b"/" + path):
                    return "room"
        return None

    def drop(self, objects_gone_before: float | None) -> None:
        """Let go of objects that git deleted before that time; None lets go of all.

        A file's change time moves when git deletes its own name for it. Windows
        keeps no such time: there the objects stay until all are let go.
        """
        self._seen.clear()
        if objects_gone_before is None:
            shutil.rmtree(self.folder, ignore_errors=True)
            return
        if WINDOWS:
            return
        dropped = 0
        for here, _folders, names in os.walk(self.folder):
            for name in names if here != str(self.folder) else ():
                path = os.path.join(here, name)
                with contextlib.suppress(OSError):
                    st = os.lstat(path)
                    if st.st_nlink == 1 and st.st_ctime < objects_gone_before:
                        os.unlink(path)
                        dropped += 1
        if dropped:
            (self.folder / "dropped").touch(0o600)
            (self.folder / "dropped").write_text(str(self.dropped() + dropped), encoding="ascii")

    def dropped(self) -> int:
        """How many objects were let go of so far. The marks from before say nothing then."""
        try:
            return int((self.folder / "dropped").read_text(encoding="ascii"))
        except (OSError, ValueError):
            return 0


def _drop_ruined_notes(top: bytes, objects: bytes) -> None:
    """git's summaries of its objects are not kept, for it writes them again: it only has to
    be rid of a ruined one."""
    for folder, start in (
        (b"info", b"commit-graph"),
        (b"info/commit-graphs", b""),
        (b"pack", b"multi-pack-index"),
    ):
        with (
            contextlib.suppress(FileNotFoundError, NotADirectoryError),
            reach(top, objects + b"/" + folder, listed=True) as place,
        ):
            files = [
                name
                for name, entry in place.entries()
                if name.startswith(start) and entry.is_file(follow_symlinks=False)
            ]
            hashed = [name for name in files if not name.endswith(b"-chain")]
            if any(_ends_with_hash(place.path(name)) is False for name in hashed):
                for name in files:
                    place.unlink(name)


def _names_of_all(target: bytes) -> bytes:
    """What the kept folder *target* lacks when the project's is gone: all of it."""
    with contextlib.suppress(FileNotFoundError):
        return b"\n".join(sorted(os.listdir(target)))
    return b""


def _keep_folder(
    place: Place, rel: bytes, target: bytes, disk: int
) -> tuple[list[bytes], bytes, list[bytes]]:
    """Keep what is new in one folder: its folders, what is gone or altered, what didn't fit."""
    os.makedirs(target, exist_ok=True)
    linked = os.stat(target).st_dev == disk
    with os.scandir(target) as listing:
        kept = {entry.name: entry for entry in listing}
        folders = {name for name, entry in kept.items() if entry.is_dir(follow_symlinks=False)}
        gone, too_big = {n for n in kept if n not in folders}, []
        for name, entry in place.entries():
            if entry.is_dir(follow_symlinks=False):
                folders.add(name)
            elif name.startswith(HALF):
                place.unlink(name)  # left by a kill in a bringing back
            elif name in kept:
                same = linked and entry.inode() == kept[name].inode()
                there = None if same else place.lstat(name)
                if same or (there and _alike(place, name, there, target + b"/" + name)):
                    gone.discard(name)
            elif _is_object(rel, name):
                try:
                    _take(place, name, target + b"/" + name)
                except Unreadable:
                    too_big.append(name)
    return sorted(folders), b"\n".join(sorted(gone)), too_big


def _take(place: Place, name: bytes, target: bytes) -> None:
    """Link, else clone, else copy one of git's objects into the store."""
    with contextlib.suppress(FileNotFoundError):  # git deleted it just now
        source = place.path(name)
        if not _link_or_clone(source, target):
            st = os.stat(source)
            folder = Path(os.fsdecode(os.path.dirname(target)))
            if st.st_size >= undo_big.BIG_BYTES and not undo_big.room_for(folder, st.st_size):
                raise Unreadable("room")
            _copy(source, target)


def _give(kept: bytes, place: Place, name: bytes) -> None:
    """Put a kept object in its place, over what may lie there. It is there whole or not at all."""
    half = HALF + secrets.token_hex(6).encode()
    try:
        if not _link_or_clone(kept, place.path(half)):
            _copy(kept, place.path(half))
        st = place.lstat(name)
        if st is not None and stat.S_ISDIR(st.st_mode):
            raise OSError(errno.EISDIR, "a folder is in the way")
        if WINDOWS and st is not None:
            os.chmod(place.path(name), stat.S_IWRITE)
        place.replace(name, half)
    finally:
        with contextlib.suppress(OSError):
            place.unlink(half)


def _link_or_clone(source: bytes, target: bytes) -> bool:
    try:
        undo_big.second_name(source, target)
        return True
    except (FileNotFoundError, FileExistsError):
        raise
    except (OSError, NotImplementedError):
        if undo_big.clone(source, target):
            shutil.copystat(source, target)
            return True
        return False


def _copy(source: bytes, target: bytes) -> None:
    half = target + b".half"  # a kill must not leave half an object under its name
    try:
        shutil.copyfile(source, half)
        shutil.copystat(source, half)  # its time says later that nothing was written into it
        os.replace(half, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(half)
        raise


def _alike(place: Place, name: bytes, there: os.stat_result, kept: bytes) -> bool:
    """Whether the file in the project holds what the kept one does."""
    own = os.lstat(kept)
    if not stat.S_ISREG(there.st_mode) or there.st_size != own.st_size:
        return False
    if there.st_mtime_ns == own.st_mtime_ns:
        return True
    with open(place.path(name), "rb") as a, open(kept, "rb") as b:
        while one := a.read(_CHUNK):
            if one != b.read(_CHUNK):
                return False
    with contextlib.suppress(OSError):  # git moves the time of an object that it needs again
        os.utime(kept, ns=(there.st_atime_ns, there.st_mtime_ns))
    return True


def _is_whole(path: bytes, folder: bytes, name: bytes) -> bool | None:
    """Whether git's own hash says that the object is right; None for a file that has none."""
    loose = (folder.rpartition(b"/")[2] + name).decode("ascii", "replace")
    try:
        if name.startswith(b"pack-") or name.endswith((b".idx", b".pack", b".rev")):
            return _ends_with_hash(path)
        if len(folder) == 2 and len(loose) in (40, 64):
            with open(path, "rb") as handle:
                data = zlib.decompress(handle.read())
            return (hashlib.sha1 if len(loose) == 40 else hashlib.sha256)(data).hexdigest() == loose
        if len(name) == 64:  # git-lfs names a file by its content
            with open(path, "rb") as handle:
                return hashlib.file_digest(handle, "sha256").hexdigest() == name.decode()
    except (OSError, zlib.error, UnicodeDecodeError):
        return False
    return None


def _ends_with_hash(path: bytes) -> bool | None:
    """A pack and what belongs to it end with the hash of all that stands before."""
    if path.endswith((b".keep", b".promisor")):
        return None
    size = os.stat(path).st_size
    for kind in (hashlib.sha1, hashlib.sha256):
        hashed, left = kind(), size - kind().digest_size
        if left <= 0:
            return False
        with open(path, "rb") as handle:
            while left and (chunk := handle.read(min(_CHUNK, left))):
                hashed.update(chunk)
                left -= len(chunk)
            if handle.read() == hashed.digest():
                return True
    return False


__all__ = ["GitObjects"]
