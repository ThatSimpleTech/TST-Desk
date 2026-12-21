"""Frame ids, and skipping a screenshot image the model has already seen.

Every full screenshot this process returns gets a ``frame_id`` (1, 2, ...).
A caller that passes back the last one as ``since_id`` gets only the text
metadata, marked ``"status": "unchanged"``, when a fresh capture of the same
display, region and ``max_long_edge`` is pixel-identical to it. The capture
always happens; only the image is left out. The idea is DeskDive's
``since_observation_id``.

The comparison is on the image as returned (after any downscale), so
"unchanged" means the model would have received the same pixels.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import Any

from tst_cu_mcp.capture import ScreenshotResult


@dataclass(frozen=True)
class _Sent:
    frame_id: int
    key: tuple[object, ...]
    digest: bytes
    metadata: dict[str, Any]


class FrameBook:
    """The last frame this process returned."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next = 1
        self._last: _Sent | None = None

    def observe(
        self, result: ScreenshotResult, *, max_long_edge: int, since_id: int | None = None
    ) -> tuple[dict[str, Any], bool]:
        """The metadata to return for *result*, and whether to leave the image out."""
        key = (result.display.display_id, result.region_points, max_long_edge)
        digest = hashlib.sha256(result.png_bytes).digest()
        with self._lock:
            last = self._last
            if (
                since_id is not None
                and last is not None
                and since_id == last.frame_id
                and last.key == key
                and last.digest == digest
            ):
                return {**last.metadata, "status": "unchanged", "frame_id": since_id}, True
            frame_id = self._next
            self._next += 1
            metadata = {**result.metadata(), "frame_id": frame_id}
            self._last = _Sent(frame_id, key, digest, metadata)
            return metadata, False


_BOOK = FrameBook()


def observe(
    result: ScreenshotResult, *, max_long_edge: int, since_id: int | None = None
) -> tuple[dict[str, Any], bool]:
    """:meth:`FrameBook.observe` on this process's book."""
    return _BOOK.observe(result, max_long_edge=max_long_edge, since_id=since_id)


def reset() -> None:
    """Forget every frame (tests)."""
    global _BOOK
    _BOOK = FrameBook()


__all__ = ["FrameBook", "observe", "reset"]
