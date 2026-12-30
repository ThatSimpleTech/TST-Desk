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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .git_eol import checkout_eol, eol_config, path_attributes
from .git_raw import GitRawError, checked_git, read_blobs, repo_top, temp_index
from .undo_back import Changed, check_still, put_in, take_out
from .undo_place import reach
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
    folders = [top]
    for part in parts[:-1]:
        folder = folders[-1] / part
        try:
            st = os.lstat(folder)
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(st.st_mode):
            return False
        folders.append(folder)
    target = folders[-1] / parts[-1]
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return False
    if stat.S_ISDIR(st.st_mode):
        return False
    with reach(os.fsencode(folders[-1])) as place:
        name = os.fsencode(parts[-1])
        check_still(place, name, seen)
        aside = take_out(place, name, seen, place)
        if aside is not None:
            place.unlink(aside)
    for folder in reversed(folders[1:]):
        try:
            os.rmdir(folder)
        except OSError:
            break  # not empty: it holds something else
    return True


def _parent(top: Path, rel: str) -> Path:
    """The folder *rel* goes in, made as needed; never through a symlink."""
    parts = _checked_parts(rel)
    folder = top
    for part in parts[:-1]:
        folder = folder / part
        try:
            st = os.lstat(folder)
        except FileNotFoundError:
            os.mkdir(folder)
            continue
        if not stat.S_ISDIR(st.st_mode):
            raise GitRawError(f"cannot restore '{rel}': '{folder}' is not a folder")
    return folder


def _replace(target: Path, fill: Callable[[Path], None], seen: _Seen) -> None:
    """Fill a fresh sibling, then rename it over *target* (a link is replaced, not followed)."""
    if target.is_dir() and not target.is_symlink():
        try:
            os.rmdir(target)  # an empty folder holds nothing to lose
            seen = None
        except OSError:
            raise GitRawError(
                f"cannot restore '{target}': a folder that is not empty is in the way"
            ) from None
    tmp = target.with_name(f".{target.name}.tstd-{secrets.token_hex(4)}")
    try:
        fill(tmp)
        if seen == "":
            os.replace(tmp, target)
            return
        with reach(os.fsencode(target.parent)) as place:
            check_still(place, os.fsencode(target.name), seen)
            put_in(place, os.fsencode(target.name), os.fsencode(tmp.name), seen)
        with contextlib.suppress(FileNotFoundError):  # what lay there, exchanged for it
            os.unlink(tmp)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _write_bytes(target: Path, data: bytes, executable: bool, seen: _Seen) -> None:
    def fill(tmp: Path) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(tmp, flags, 0o777 if executable else 0o666)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)

    _replace(target, fill, seen)


def _copy_verified(
    target: Path, source: Path, oid: str, size: int, executable: bool, seen: _Seen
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
            _replace(target, fill, seen)
        except _Mismatch:
            return False
    return True


class _Mismatch(Exception):
    """The local LFS object is not the one the pointer names."""


def _write_link(target: Path, text: bytes, symlinks: bool, seen: _Seen) -> None:
    if not symlinks:
        _write_bytes(target, text, False, seen)  # as git does with core.symlinks=false
        return
    _replace(target, lambda tmp: os.symlink(os.fsdecode(text), tmp), seen)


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

    def write_file(
        target: Path, data: bytes, attr: dict[str, str], executable: bool, stamp: _Seen
    ) -> bool:
        """False when only the text of an LFS pointer could be written."""
        pointer = lfs_pointer(data) if attr.get("filter") == "lfs" else None
        if pointer is None or store is None:
            _write_bytes(target, checkout_eol(data, attr, cfg), executable, stamp)
            return True
        oid, size = pointer
        source = store / oid[:2] / oid[2:4] / oid
        if _copy_verified(target, source, oid, size, executable, stamp):
            return True
        _write_bytes(target, data, executable, stamp)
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
            attr = attrs.get(rel, {})
            data = blobs[oid]
            try:
                target = _parent(top, rel) / PurePosixPath(rel).name
                if mode == "120000":
                    _write_link(target, data, symlinks, stamp)
                elif not write_file(target, data, attr, mode == "100755", stamp):
                    pointers.append(rel)
            except Changed:
                changed.append(rel)
                continue
            restored.append(rel)
        return RestoreResult(tuple(restored), tuple(pointers), tuple(removed), tuple(changed))

    return await asyncio.to_thread(write_all)
