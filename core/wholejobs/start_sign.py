"""The outer app's patience with a start: what it reads in ``starting.json`` and when it gives up.

The app waits for the port file. While the engine works at its start it writes ``starting.json``
anew each second, with a count of what it has done. The numbers here and what follows from them
are the app's own (``shell/src/daemon/mod.rs``: ``wait_for_port_file``, ``start_stalls``).
"""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: So long the app waits for the port file of an engine that gives no sign.
NO_SIGN_S = 30.0
#: So long it waits at most, however well the signs look.
MOST_S = 300.0
#: A sign older than this is none.
OLD_S = 15.0
#: A count that stands still for so long is an engine that hangs, before the port file or after.
STILL_S = 30.0


@dataclass
class StartSign:
    """The signs of one start, as the app would read them."""

    file: Path
    #: The process that was started; an older sign is not about this start.
    began: float = field(default_factory=lambda: time.time())
    #: Each sign that said something new: seconds after the start, its count, what it is doing.
    signs: list[tuple[float, int, str]] = field(default_factory=list)
    _at: float = 0.0
    _moved: float = 0.0

    def look(self) -> None:
        """Read the sign once more."""
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            sign: dict[str, Any] = json.loads(self.file.read_bytes())
            at, count = float(sign["at"]), int(sign["progress"])
            if at <= max(self._at, self.began):
                return
            self._at = at
            if not self.signs or self.signs[-1][1] != count:
                self._moved = time.time()
            self.signs.append((round(at - self.began, 3), count, str(sign.get("phase"))))

    @property
    def stands_still(self) -> bool:
        """Whether there are signs and their count has not moved for too long."""
        return bool(self.signs) and time.time() - self._moved >= STILL_S

    def given_up(self) -> str:
        """Why the app waits no longer for the port file, or nothing."""
        waited = time.time() - self.began
        fresh = time.time() - self._at <= OLD_S
        if waited < NO_SIGN_S or (waited < MOST_S and fresh and not self.stands_still):
            return ""
        return f"no port file after {waited:.0f} s, {self._told()}: the app gives up here"

    def _told(self) -> str:
        if not self.signs:
            return "and no sign that the engine is at work"
        at, count, phase = self.signs[-1]
        return f"and the last sign, {count} ({phase}), is of {at:.0f} s after the start"
