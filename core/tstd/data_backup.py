"""Carry on with a data folder a newer version wrote, after a full backup (UPGRADE-02, TD-5399).

A folder last used by a newer TST Desk opens read-only. The person may
instead keep using this version: the whole folder (chats, logs, settings; not
the copies that undo keeps of the projects) is copied next to it first, the copy
is checked against what was read, and only then is the folder stamped as this
version's. The stamp remembers the version it came from and which of its settings
this build did not know, so those stay held at their safest (config.py ``_close_sections``).

The manager's conditions: free space is checked and the copy's size shown
before the person confirms; the copy is complete; the stamp changes only
after the copy is verified (file count and total bytes match).

Each file's size is taken before copying and exactly that many bytes are
copied, so a log this process is still appending to cannot make the copy
disagree with itself; the copy is then checked against those sizes. Links
are copied as links, empty folders as folders. A copy that fails is renamed
``.incomplete`` so it is never mistaken for a backup.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .data_version import STAMP_NAME, _write_stamp
from .logging import get_logger
from .sandbox.space_folders import FOLDER_NAME as BOX_FOLDER
from .undo_room import FOLDER_NAME as UNDO_FOLDER

log = get_logger("tstd.data_backup")

_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Entry:
    rel: Path
    kind: str  # "file", "link" or "dir"
    size: int = 0
    link: str = ""


@dataclass(frozen=True)
class BackupPlan:
    target: Path
    files: int
    size_bytes: int
    free_bytes: int
    entries: tuple[Entry, ...] = field(default=(), repr=False)

    @property
    def enough_space(self) -> bool:
        return self.free_bytes >= self.size_bytes


@dataclass(frozen=True)
class BackupResult:
    ok: bool
    target: Path
    files: int
    size_bytes: int
    error: str = ""


def _snapshot(root: Path) -> tuple[Entry, ...]:
    """Every file, link and empty folder under *root*, with each file's size now.

    But for what undo keeps (TD-5585): that is a second copy of the projects
    themselves, and it can be larger than all the rest. And for what the closed-off spaces
    keep (TD-5592): downloads that can be had again, and temporary files.
    """
    found: list[Entry] = []
    for dirpath, dirs, names in os.walk(root, followlinks=False):
        here = Path(dirpath)
        if here == root:
            dirs[:] = [name for name in dirs if name not in (UNDO_FOLDER, BOX_FOLDER)]
        for name in sorted(dirs):
            path = here / name
            if path.is_symlink():
                found.append(Entry(path.relative_to(root), "link", link=os.readlink(path)))
            elif not any(path.iterdir()):
                found.append(Entry(path.relative_to(root), "dir"))
        for name in sorted(names):
            path = here / name
            rel = path.relative_to(root)
            if path.is_symlink():
                found.append(Entry(rel, "link", link=os.readlink(path)))
            elif path.is_file():
                found.append(Entry(rel, "file", size=path.stat().st_size))
    return tuple(found)


def plan(data_dir: Path, written_by: str, now: float | None = None) -> BackupPlan:
    """Where the copy would go, how big it is, and how much room there is."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    safe = "".join(c if c.isalnum() or c in ".-" else "-" for c in written_by)
    target = data_dir.parent / f"{data_dir.name}.backup-{safe}-{stamp}"
    entries = _snapshot(data_dir)
    size = sum(e.size for e in entries)
    free = shutil.disk_usage(data_dir.parent).free
    files = sum(1 for e in entries if e.kind != "dir")
    return BackupPlan(target=target, files=files, size_bytes=size, free_bytes=free, entries=entries)


def _copy_bytes(source: Path, dest: Path, size: int) -> None:
    """Copy the first *size* bytes of *source*: the file as it was when the plan read it."""
    left = size
    with source.open("rb") as src, dest.open("xb") as out:
        while left > 0:
            chunk = src.read(min(_CHUNK, left))
            if not chunk:
                raise OSError(f"{source} is shorter than when the backup began")
            out.write(chunk)
            left -= len(chunk)
    shutil.copystat(source, dest)


def _verify(target: Path, entries: tuple[Entry, ...]) -> str:
    """Empty when the copy holds every entry, and every file at the size read; else why not."""
    want_files = sum(1 for e in entries if e.kind != "dir")
    want_bytes = sum(e.size for e in entries)
    got_files = 0
    got_bytes = 0
    for entry in entries:
        dest = target / entry.rel
        if entry.kind == "file":
            if dest.is_symlink() or not dest.is_file():
                return f"{entry.rel} is missing from the copy."
            got_files += 1
            got_bytes += dest.stat().st_size
        elif entry.kind == "link":
            if not dest.is_symlink() or os.readlink(dest) != entry.link:
                return f"The link {entry.rel} is missing from the copy."
            got_files += 1
        elif not dest.is_dir():
            return f"The folder {entry.rel} is missing from the copy."
    if (got_files, got_bytes) != (want_files, want_bytes):
        return (
            f"The copy holds {got_files} files and {got_bytes:,} bytes; the folder held "
            f"{want_files} files and {want_bytes:,} bytes."
        )
    return ""


def continue_with_backup(
    data_dir: Path,
    version: str,
    written_by: str,
    chosen: BackupPlan,
    carried_keys: frozenset[str] = frozenset(),
) -> BackupResult:
    """Copy what *chosen* listed to its target, verify it, then stamp the folder as *version*'s.

    Nothing is restamped unless every entry was copied and the copy matches
    the sizes read. A failed copy is renamed ``.incomplete`` and the folder
    stays as it was.
    """
    target = chosen.target
    free = shutil.disk_usage(data_dir.parent).free
    if free < chosen.size_bytes:
        return BackupResult(
            False,
            target,
            chosen.files,
            chosen.size_bytes,
            f"Not enough free space: the copy needs {chosen.size_bytes:,} bytes and "
            f"{free:,} are free.",
        )
    error = ""
    try:
        target.mkdir(parents=False, exist_ok=False)
        for entry in chosen.entries:
            dest = target / entry.rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if entry.kind == "dir":
                dest.mkdir(exist_ok=True)
            elif entry.kind == "link":
                os.symlink(entry.link, dest)
            else:
                _copy_bytes(data_dir / entry.rel, dest, entry.size)
        error = _verify(target, chosen.entries)
    except OSError as exc:
        error = f"The copy failed: {exc}"
    if error:
        log.warning("data backup failed", extra={"extra_fields": {"error": error}})
        if target.exists():
            aside = target.with_name(target.name + ".incomplete")
            n = 1
            while aside.exists():
                n += 1
                aside = target.with_name(f"{target.name}.incomplete-{n}")
            try:
                target.rename(aside)
            except OSError as exc:
                error += f" The partial copy could not be renamed: {exc}."
        return BackupResult(False, target, 0, 0, error + " Nothing was changed.")
    stamp = data_dir / STAMP_NAME
    _write_stamp(stamp, version, continued_from=written_by, carried_keys=carried_keys)
    try:
        written = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        written = None
    if not isinstance(written, dict) or written.get("written_by") != version:
        return BackupResult(
            False,
            target,
            chosen.files,
            chosen.size_bytes,
            "The backup is complete, but the folder could not be stamped as this "
            "version's; it stays read-only.",
        )
    log.info(
        "data folder carried on after a backup",
        extra={"extra_fields": {"files": chosen.files, "bytes": chosen.size_bytes}},
    )
    return BackupResult(True, target, chosen.files, chosen.size_bytes)
