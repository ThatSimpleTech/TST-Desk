"""Doctor's ``display`` row: the host relaunched its window (TD-5427).

The desktop host sets ``TST_DESK_DISPLAY_NOTICE`` on the daemon it spawns
after relaunching itself because its web view did not draw. The value is the
reason. Without a relaunch there is no variable and no row.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping

from .protocol import DiagnosticCheck

NOTICE_ENV = "TST_DESK_DISPLAY_NOTICE"


def take(env: MutableMapping[str, str] | None = None) -> str | None:
    """Read and remove the reason, so nothing this daemon starts inherits it."""
    source = os.environ if env is None else env
    return source.pop(NOTICE_ENV, "").strip() or None


def doctor_row(reason: str) -> DiagnosticCheck:
    return DiagnosticCheck(
        name="display",
        status="warn",
        detail=f"relaunched without compositing because the web view did not draw ({reason})",
    )
