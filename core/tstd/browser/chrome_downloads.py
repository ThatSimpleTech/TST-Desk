"""Files a page saves, put into the person's Downloads folder (TD-5591).

As TST Desk's own browser does it on the Mac: under the name the page gave,
or the next free one, never over a file that is there.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path

_XDG_LINE = re.compile(r'^\s*XDG_DOWNLOAD_DIR\s*=\s*"(.*)"\s*$', re.MULTILINE)
_NOT_IN_NAMES = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
#: No file system in use takes a longer name (Linux counts bytes, the others letters).
NAME_BYTES = 255


def downloads_folder(environ: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    """The person's Downloads folder, by this system's own setting. Blocking."""
    env = os.environ if environ is None else environ
    home = home or Path.home()
    if sys.platform not in ("darwin", "win32"):
        config = Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
        with contextlib.suppress(OSError, ValueError):
            if named := _XDG_LINE.search(config.read_text(encoding="utf-8")):
                folder = Path(named.group(1).replace("$HOME", str(home)))
                if folder.is_absolute() and folder != home:
                    return folder
    return home / "Downloads"


def keep_download(saved: Path, name: str, folder: Path) -> Path:
    """Move the finished file *saved* into *folder* as *name*; where it is now. Blocking.

    Raises:
        OSError: The folder takes no file.
    """
    name = _NOT_IN_NAMES.sub("_", name).strip(". ") or "download"
    folder.mkdir(parents=True, exist_ok=True)
    number = 0
    while True:
        target = folder / _fitting(name, f" ({number})" if number else "")
        try:
            # Taken with an empty file first, so that two at once never meet.
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            number += 1
            continue
        try:
            shutil.move(saved, target)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        return target


def _fitting(name: str, number: str) -> str:
    """*name* with *number* before its ending, the middle cut to what a folder takes."""
    stem, ending = os.path.splitext(name)
    if len(ending.encode("utf-8", "replace")) > NAME_BYTES // 2:
        stem, ending = name, ""
    room = NAME_BYTES - len(f"{number}{ending}".encode("utf-8", "replace"))
    while len(stem.encode("utf-8", "replace")) > room:
        stem = stem[:-1]
    return f"{stem}{number}{ending}"
