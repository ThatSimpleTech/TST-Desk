"""Write blobs from a commit into the working tree without filter drivers (TD-5157).

``checkout-index`` runs the ``smudge`` filter (or ``process``) an
attribute names, and the attribute can come from an in-tree
``.gitattributes`` (see :mod:`tstd.git_raw`). The revert writes the bytes
itself instead, after the parts of a checkout that run no command:

- End-of-line conversion is git's own rule set (:mod:`tstd.git_eol`),
  read from the restored commit's ``.gitattributes``: a blob stored as
  LF gets CRLF back where a checkout would.
- A git-lfs pointer for a ``filter=lfs`` path is replaced by the object
  from the local store (``<git-common-dir>/lfs/objects``) when it is
  there and its size and SHA-256 match. Nothing is fetched. Otherwise the
  pointer text is written and the path is reported; ``git lfs checkout``
  fills it in.
- ``ident`` and ``working-tree-encoding`` are not applied.

Paths the commit does not have are removed first, so a file and a folder
can swap places either way. Unlike ``checkout-index -f``, nothing that
is not the caller's to remove goes: a folder in the way is removed only
once it is empty, and a file where a folder must go is an error. Both
are content no checkpoint holds. So is a file somebody saved since the
caller looked at it: with *seen*, it stays and is named (TD-5585).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .git_eol import checkout_eol, eol_config, path_attributes
from .git_raw import GitRawError, checked_git, read_blobs, repo_top, temp_index
from .undo_back import Changed, check_still, put_in, take_out
from .undo_place import Place, reach
from .undo_scan import stamp_of

_CHUNK = 256
_LITERAL = "--literal-pathspecs"
_LFS_VERSIONS = (b"https://git-lfs.github.com/spec/v1", b"https://hawser.github.com/spec/v1")
_LFS_OID = re.compile(rb"^sha256:([0-9a-f]{64})$")


@dataclass(frozen=True)
class RestoreResult:
    """Paths written, those left as an LFS pointer (object not stored locally), and removed."""

    restored: tuple[str, ...]
    pointers: tuple[str, ...]
    removed: tuple[str, ...] = ()
    #: Left as they are: somebody changed them since the caller looked.
    changed: tuple[str, ...] = ()


#: A file as :func:`stamp_at` saw it: None when there was none, "" when nobody looked.
_Seen = str | None


def stamp_at(top: Path, rel: str) -> _Seen:
    """What tells whether the file at *rel* was saved since."""
    try:
        return stamp_of(os.lstat(top / rel))
    except (FileNotFoundError, NotADirectoryError):
        return None


def lfs_pointer(data: bytes) -> tuple[str, int] | None:
    """``(oid, size)`` when *data* is a git-lfs pointer file."""
    if len(data) > 1024 or not data.startswith(b"version "):
        return None
    fields: dict[bytes, bytes] = {}
    for line in data.split(b"\n"):
        if line:
            key, _sp, value = line.partition(b" ")
            fields[key] = value
    match = _LFS_OID.match(fields.get(b"oid", b""))
    size = fields.get(b"size", b"")
    if fields.get(b"version") not in _LFS_VERSIONS or match is None or not size.isdigit():
        return None
    return match.group(1).decode(), int(size)


async def _entries(
    top: Path, rels: Sequence[str], env: Mapping[str, str]
) -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}
    wanted = set(rels)
    for i in range(0, len(rels), _CHUNK):
        out = await checked_git(
            top, _LITERAL, "ls-files", "-s", "-z", "--", *rels[i : i + _CHUNK], env=env
        )
        for record in out.split(b"\0"):
            meta, tab, raw = record.partition(b"\t")
            name = os.fsdecode(raw)
            if tab and name in wanted:
                mode, oid, _stage = meta.decode().split(" ")
                found[name] = (mode, oid)
    return found


async def _lfs_store(top: Path, env: Mapping[str, str]) -> Path:
    out = await checked_git(top, "rev-parse", "--git-common-dir", env=env)
    common = Path(os.fsdecode(out.strip()))
    return (common if common.is_absolute() else top / common) / "lfs" / "objects"


# On Windows ``\`` and ``:`` would be read again as a separator or a drive or
# stream; git for Windows refuses such a name too ("invalid path").
_NT = os.name == "nt"


def _checked_parts(rel: str) -> tuple[str, ...]:
    parts = PurePosixPath(rel).parts
    if not parts or rel.startswith("/") or any(p in (".", "..") for p in parts):
        raise GitRawError(f"refusing to restore '{rel}'")
    if _NT and ("\\" in rel or ":" in rel):
        raise GitRawError(f"invalid path '{rel}'")
    if any(p.casefold() == ".git" for p in parts):
        raise GitRawError(f"refusing to restore '{rel}' inside a .git folder")
    return parts


def _remove(top: Path, rel: str, seen: _Seen = "") -> bool:
    """Remove the file or link at *rel*, then the folders that left empty.

    Only real folders are walked, so a link in the way never leads out
    of the tree; a folder at *rel* itself is left (a submodule, say).
    """
    parts = _checked_parts(rel)
    try:
        with _folder(top, parts[:-1]) as place:
            name = os.fsencode(parts[-1])
            st = place.lstat(name)
            if st is None or stat.S_ISDIR(st.st_mode):
                return False
            check_still(place, name, seen)
            aside = take_out(place, name, seen, place)
            if aside is not None:
                place.unlink(aside)
    except (FileNotFoundError, NotADirectoryError):
        return False
    for n in range(len(parts) - 1, 0, -1):
        try:
            with _folder(top, parts[: n - 1]) as place:
                place.rmdir(os.fsencode(parts[n - 1]))
        except OSError:
            break  # not empty: it holds something else
    return True


@contextlib.contextmanager
def _folder(top: Path, parts: Sequence[str], *, make: bool = False) -> Iterator[Place]:
    """The folder *parts* of *top*, held open; never through a link."""
    here = reach(os.fsencode(top.resolve()))
    at = top
    try:
        for part in parts:
            at = at / part
            raw = os.fsencode(part)
            if make and here.lstat(raw) is None:
                with contextlib.suppress(FileExistsError):
                    here.mkdir(raw)
            try:
                deeper = here.folder(raw)
            except NotADirectoryError as e:
                raise NotADirectoryError(e.errno, e.strerror, str(at)) from None
            here.close()
            here = deeper
        yield here
    finally:
        here.close()


@contextlib.contextmanager
def _place(top: Path, rel: str) -> Iterator[tuple[Place, str]]:
    """Where to write *rel*: its folder is made as needed, and never reached through a link."""
    parts = _checked_parts(rel)
    with contextlib.ExitStack() as stack:
        try:
            folder = stack.enter_context(_folder(top, parts[:-1], make=True))
        except NotADirectoryError as e:
            raise GitRawError(f"cannot restore '{rel}': '{e.filename}' is not a folder") from None
        try:
            yield folder, parts[-1]
        except _InTheWay:
            raise GitRawError(
                f"cannot restore '{top / rel}': a folder that is not empty is in the way"
            ) from None


class _InTheWay(Exception):
    """A folder that is not empty lies where a file must go."""


def _replace(place: Place, name: str, fill: Callable[[Path], None], seen: _Seen) -> None:
    """Fill a fresh sibling, then rename it over *name* (a link is replaced, not followed)."""
    raw = os.fsencode(name)
    st = place.lstat(raw)
    if st is not None and stat.S_ISDIR(st.st_mode):
        try:
            place.rmdir(raw)  # an empty folder holds nothing to lose
            seen = None
        except OSError:
            raise _InTheWay from None
    tmp_name = os.fsencode(f".{name}.tstd-{secrets.token_hex(4)}")
    tmp = Path(os.fsdecode(place.path(tmp_name)))
    try:
        fill(tmp)
        if seen == "":
            place.replace(raw, tmp_name)
            return
        check_still(place, raw, seen)
        put_in(place, raw, tmp_name, seen)
        with contextlib.suppress(FileNotFoundError):  # what lay there, exchanged for it
            place.unlink(tmp_name)
    except BaseException:
        with contextlib.suppress(OSError):
            place.unlink(tmp_name)
        raise


def _write_bytes(place: Place, name: str, data: bytes, executable: bool, seen: _Seen) -> None:
    def fill(tmp: Path) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(tmp, flags, 0o777 if executable else 0o666)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)

    _replace(place, name, fill, seen)


def _copy_verified(
    place: Place, name: str, source: Path, oid: str, size: int, executable: bool, seen: _Seen
) -> bool:
    """Copy an LFS object if it is a plain file whose size and SHA-256 match the pointer."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        src_fd = os.open(source, flags)
    except OSError:
        return False
    with os.fdopen(src_fd, "rb") as src:
        st = os.fstat(src.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size != size:
            return False
        digest = hashlib.sha256()

        def fill(tmp: Path) -> None:
            out_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            out_flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            fd = os.open(tmp, out_flags, 0o777 if executable else 0o666)
            left = size
            with os.fdopen(fd, "wb") as out:
                while left > 0 and (chunk := src.read(min(left, 1 << 20))):
                    digest.update(chunk)
                    out.write(chunk)
                    left -= len(chunk)
            if left or digest.hexdigest() != oid:
                raise _Mismatch

        try:
            _replace(place, name, fill, seen)
        except _Mismatch:
            return False
    return True


class _Mismatch(Exception):
    """The local LFS object is not the one the pointer names."""


def _write_link(place: Place, name: str, text: bytes, symlinks: bool, seen: _Seen) -> None:
    if not symlinks:
        _write_bytes(place, name, text, False, seen)  # as git does with core.symlinks=false
        return
    _replace(place, name, lambda tmp: os.symlink(os.fsdecode(text), tmp), seen)


async def restore_blobs(
    cwd: Path,
    treeish: str,
    paths: Sequence[str],
    *,
    remove: Sequence[str] = (),
    env: Mapping[str, str],
    seen: Mapping[str, str | None] | None = None,
) -> RestoreResult:
    """Write each of *paths* (repository-relative) as *treeish* has it.

    Each of *remove* (paths *treeish* does not have) is removed first, as
    :func:`_remove` does. A path in *paths* that *treeish* does not have
    is an error, raised before anything on disk changes. *seen* has the
    :func:`stamp_at` of each path when the caller decided: what was saved
    since stays.
    """
    if not paths and not remove:
        return RestoreResult((), ())
    rels = list(dict.fromkeys(paths))
    gone = list(dict.fromkeys(remove))
    for rel in (*rels, *gone):
        _checked_parts(rel)  # every name is checked before anything is written
    top = await repo_top(cwd, env)
    entries: dict[str, tuple[str, str]] = {}
    attrs: dict[str, dict[str, str]] = {}
    if rels:
        with temp_index("tstd-restore-index-") as index:
            index_env = {**env, "GIT_INDEX_FILE": index}
            await checked_git(top, "read-tree", treeish, env=index_env)
            entries = await _entries(top, rels, index_env)
            attrs = await path_attributes(top, list(entries), index_env, cached=True)
    missing = [rel for rel in rels if rel not in entries]
    if missing:
        shown = ", ".join(repr(rel) for rel in missing[:5])
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        raise GitRawError(f"cannot restore {shown}{more}: not in {treeish}")
    cfg, symlinks = await eol_config(top, env)
    blobs = await read_blobs(top, [oid for mode, oid in entries.values() if mode != "160000"], env)
    lfs = any(a.get("filter") == "lfs" for a in attrs.values())
    store = await _lfs_store(top, env) if lfs else None

    def write_one(rel: str, mode: str, data: bytes, place: Place, name: str, stamp: _Seen) -> bool:
        """Whether only the pointer to an object of git-lfs could be written."""
        if mode == "120000":
            _write_link(place, name, data, symlinks, stamp)
            return False
        executable = mode == "100755"
        attr = attrs.get(rel, {})
        pointer = lfs_pointer(data) if attr.get("filter") == "lfs" else None
        if pointer is not None and store is not None:
            lfs_oid, size = pointer
            source = store / lfs_oid[:2] / lfs_oid[2:4] / lfs_oid
            if _copy_verified(place, name, source, lfs_oid, size, executable, stamp):
                return False
            _write_bytes(place, name, data, executable, stamp)
            return True
        _write_bytes(place, name, checkout_eol(data, attr, cfg), executable, stamp)
        return False

    def write_all() -> RestoreResult:
        restored: list[str] = []
        pointers: list[str] = []
        removed: list[str] = []
        changed: list[str] = []
        known = seen or {}
        for rel in gone:
            try:
                if _remove(top, rel, known.get(rel, "")):
                    removed.append(rel)
            except Changed:
                changed.append(rel)
        for rel, (mode, oid) in entries.items():
            if mode == "160000":
                continue  # a submodule commit; checkout-index skips it too
            stamp = known.get(rel, "")
            try:
                with _place(top, rel) as (place, name):
                    if write_one(rel, mode, blobs[oid], place, name, stamp):
                        pointers.append(rel)
            except Changed:
                changed.append(rel)
                continue
            restored.append(rel)
        return RestoreResult(tuple(restored), tuple(pointers), tuple(removed), tuple(changed))

    return await asyncio.to_thread(write_all)
