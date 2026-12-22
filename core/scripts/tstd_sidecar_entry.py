"""PyInstaller entry for the bundled tstd sidecar (TD-1301).

Kept as a file because PyInstaller analyzes a script path, not a
``module:function`` spec.  Adds nothing to the installed package.
"""

import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["--read-aloud"]:
        # TD-5509: the voice's own process. It needs none of the daemon, and
        # whoever tapped the speaker waits for this start.
        from pathlib import Path

        from tstd.read_aloud_engine import serve

        raise SystemExit(serve(Path(sys.argv[2])))
    from tstd.daemon import main

    main()
