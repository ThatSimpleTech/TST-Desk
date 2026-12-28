"""PyInstaller entry for the bundled tstd sidecar (TD-1301).

Kept as a file because PyInstaller analyzes a script path, not a
``module:function`` spec.  Adds nothing to the installed package.
"""

import os
import sys
from typing import Any


class _Held:
    """The engine's own file as ``open(path, "rb")`` gives it, read through one
    descriptor that stays open. ``pread`` leaves no position to share."""

    def __init__(self, descriptor: int) -> None:
        self._descriptor = descriptor
        self._at = 0

    def __enter__(self) -> "_Held":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def seek(self, at: int) -> None:
        self._at = at

    def read(self, size: int) -> bytes:
        return os.pread(self._descriptor, size, self._at)


def hold_archive() -> None:
    """Keep the file open that every later import is read from (TD-5572).

    PyInstaller opens it by its path for each import. A package manager that
    put a newer version there meanwhile made the next one read another
    archive's bytes, and a file that was moved away ended the engine. Windows
    lets nobody replace a program that runs.
    """
    if sys.platform == "win32" or not getattr(sys, "frozen", False):
        return
    import pyimod01_archive  # PyInstaller's, there in the packed engine only
    import pyimod02_importers

    own = pyimod02_importers.pyz_archive._filename
    held = os.open(own, os.O_RDONLY)

    def open_archive(name: str, mode: str) -> Any:
        return _Held(held) if name == own else open(name, mode)

    pyimod01_archive.open = open_archive


if __name__ == "__main__":
    hold_archive()
    if sys.argv[1:2] == ["--read-aloud"]:
        # TD-5509: the voice's own process. It needs none of the daemon, and
        # whoever tapped the speaker waits for this start.
        from pathlib import Path

        from tstd.read_aloud_engine import serve

        raise SystemExit(serve(Path(sys.argv[2])))
    from tstd.daemon import main

    main()
