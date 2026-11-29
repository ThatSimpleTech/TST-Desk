"""Carry on with a data folder a newer version wrote, after a full backup (UPGRADE-02, TD-5399).

A folder last used by a newer TST Desk opens read-only. The person may
instead keep using this version: the whole folder (chats, logs, settings)
is copied next to it first, the copy is checked file by file, and only then
is the folder stamped as this version's. The stamp remembers the version it
came from, so that version's settings this build does not know stay held at
their safest (see config.py ``_close_sections``). The manager's conditions:
free space is checked first and the copy's size shown before the person
confirms; the copy is complete; the stamp changes only after the copy is
verified (file count and total bytes match).
"""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .data_version import STAMP_NAME, _write_stamp
from .logging import get_logger

log = get_logger("tstd.data_backup")


@dataclass(frozen=True)
class BackupPlan:
    target: Path
    files: int
    size_bytes: int
    free_bytes: int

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


def _files(root: Path) -> list[Path]:
    """Every regular file under *root*; links are not followed."""
    found: list[Path] = []
    for dirpath, _dirs, names in os.walk(root, followlinks=False):
        for name in names:
            path = Path(dirpath) / name
            if path.is_file() and not path.is_symlink():
                found.append(path)
    return sorted(found)


def plan(data_dir: Path, written_by: str, now: float | None = None) -> BackupPlan:
    """Where the copy would go, how big it is, and how much room there is."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    safe = "".join(c if c.isalnum() or c in ".-" else "-" for c in written_by)
    target = data_dir.parent / f"{data_dir.name}.backup-{safe}-{stamp}"
    files = _files(data_dir)
    size = sum(p.stat().st_size for p in files)
    free = shutil.disk_usage(data_dir.parent).free
    return BackupPlan(target=target, files=len(files), size_bytes=size, free_bytes=free)


def continue_with_backup(data_dir: Path, version: str, written_by: str) -> BackupResult:
    """Copy *data_dir* whole, verify the copy, then stamp the folder as *version*'s.

    Nothing is restamped unless every file was copied and the copy holds the
    same number of files and bytes as were read. A copy that fails is left
    in place for the person to look at, and the folder stays as it was.
    """
    chosen = plan(data_dir, written_by)
    if not chosen.enough_space:
        return BackupResult(
            ok=False,
            target=chosen.target,
            files=chosen.files,
            size_bytes=chosen.size_bytes,
            error=f"Not enough free space: the copy needs {chosen.size_bytes:,} bytes and "
            f"{chosen.free_bytes:,} are free.",
        )
    target = chosen.target
    copied = 0
    copied_bytes = 0
    try:
        target.mkdir(parents=False, exist_ok=False)
        for source in _files(data_dir):
            dest = target / source.relative_to(data_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            copied += 1
            copied_bytes += dest.stat().st_size
    except OSError as exc:
        log.warning("data backup failed", extra={"extra_fields": {"error": str(exc)}})
        return BackupResult(False, target, copied, copied_bytes, f"The copy failed: {exc}")
    on_disk = _files(target)
    total = sum(p.stat().st_size for p in on_disk)
    if len(on_disk) != copied or total != copied_bytes:
        return BackupResult(
            False,
            target,
            len(on_disk),
            total,
            f"The copy does not match what was read ({len(on_disk)} files, {total:,} bytes; "
            f"expected {copied} files, {copied_bytes:,} bytes). Nothing was changed.",
        )
    stamp = data_dir / STAMP_NAME
    _write_stamp(stamp, version, continued_from=written_by)
    try:
        written = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        written = None
    if not isinstance(written, dict) or written.get("written_by") != version:
        return BackupResult(
            False,
            target,
            copied,
            copied_bytes,
            "The backup is complete, but the folder could not be stamped as this "
            "version's; it stays read-only.",
        )
    log.info(
        "data folder carried on after a backup",
        extra={"extra_fields": {"files": copied, "bytes": copied_bytes, "from": written_by}},
    )
    return BackupResult(True, target, copied, copied_bytes)
