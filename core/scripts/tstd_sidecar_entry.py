"""PyInstaller entry for the bundled tstd sidecar (TD-1301).

Kept as a file because PyInstaller analyzes a script path, not a
``module:function`` spec.  Adds nothing to the installed package.
"""

import os
import sys


def hold_files() -> None:
    """Keep the two files open that later imports are read from (TD-5572).

    Both are opened by their path for each import: the program itself by
    PyInstaller, and ``base_library.zip`` by Python. A package manager that put
    a newer version there made the next import read another file's bytes. Linux
    opens a file that is held here by its number, whatever lies at its path.
    """
    if sys.platform != "linux" or not getattr(sys, "frozen", False):
        return
    import functools
    import zipimport

    import pyimod02_importers  # PyInstaller's, there in the packed engine only

    @functools.cache  # one importer for each folder in the library, one file
    def held(path: str) -> str:
        still = f"/proc/self/fd/{os.open(path, os.O_RDONLY)}"
        return still if os.path.exists(still) else path

    program = pyimod02_importers.pyz_archive
    program._filename = held(program._filename)
    for importer in sys.path_importer_cache.values():
        if isinstance(importer, zipimport.zipimporter):
            importer.archive = held(importer.archive)


if __name__ == "__main__":
    hold_files()
    if sys.argv[1:2] == ["--read-aloud"]:
        # TD-5509: the voice's own process. It needs none of the daemon, and
        # whoever tapped the speaker waits for this start.
        from pathlib import Path

        from tstd.read_aloud_engine import serve

        raise SystemExit(serve(Path(sys.argv[2])))
    if sys.argv[1:2] == ["--box-runner"]:
        # TD-5592: the program inside a chat's closed-off space.
        from tstd.sandbox.box_runner import run

        raise SystemExit(run(int(sys.argv[2])))
    if sys.argv[1:2] == ["--box-bridge"]:
        # TD-5592: that space's way to the listed websites, where there is no python3.
        from tstd.sandbox.egress import BRIDGE_SOURCE

        del sys.argv[0]
        exec(BRIDGE_SOURCE)
    if sys.argv[1:2] == ["--page-check"]:
        # TD-5591: the packaging job sees whether this package can look at a page.
        from pathlib import Path

        from tstd.browser.packed_check import run as look

        raise SystemExit(look(Path(sys.argv[2])))
    from tstd.daemon import main

    main()
