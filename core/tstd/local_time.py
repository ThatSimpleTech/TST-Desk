"""When a message was sent, in the person's own time zone (TD-5534).

The model cannot know the date by itself, so "tomorrow at 9" was a guess.
Each message from the person carries one line with the day, the time and
the zone. It is part of the message, not of the system prompt: the opening
text keeps its bytes from day to day, so a provider's prompt cache still
matches, and a turn once sent is never rewritten.
"""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_LOCALTIME = Path("/etc/localtime")
_TIMEZONE_FILE = Path("/etc/timezone")
_ZONEINFO = "/zoneinfo/"

#: How the line opens. A saved chat's text is cut here to show what was typed.
SENT_NOTE_PREFIX = "[Message sent "


def _now() -> datetime:
    return datetime.now(UTC)


def known_zone(raw: str | None) -> str | None:
    """*raw* as an IANA zone name, or None when it is not one."""
    name = (raw or "").strip()
    if not name:
        return None
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None
    return name


def _icu_zone(icu: Any) -> str | None:
    """The zone of this computer as the library *icu* names it."""
    # The first reads the computer's setting anew each time; older ones lack it.
    ask = getattr(icu, "ucal_getHostTimeZone", None) or icu.ucal_getDefaultTimeZone
    name = (ctypes.c_uint16 * 128)()
    error = ctypes.c_int(0)
    length = ask(name, ctypes.c_int32(len(name)), ctypes.byref(error))
    if error.value > 0 or not 0 < length < len(name):
        return None
    return known_zone(bytes(name)[: 2 * length].decode("utf-16-le", "replace"))


def _windows_zone() -> str | None:
    """Windows keeps names of its own; its ICU knows the IANA name (TD-5583)."""
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    try:
        # Part of Windows since 10, version 1903.
        return _icu_zone(ctypes.CDLL(rf"{root}\System32\icu.dll"))
    except (OSError, AttributeError):
        return None


def local_zone() -> str | None:
    """This computer's IANA zone, or None when it does not name one.

    Without one the line still has the local time and its offset.
    """
    env = os.environ.get("TZ")
    if env:
        return known_zone(env.removeprefix(":"))
    if sys.platform == "win32":
        return _windows_zone()
    # A link into the zone database on Linux and macOS; its target is the name.
    target = os.path.realpath(_LOCALTIME)
    if _ZONEINFO in target and (found := known_zone(target.rpartition(_ZONEINFO)[2])):
        return found
    try:
        return known_zone(_TIMEZONE_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


@dataclass(frozen=True)
class SentAt:
    """When a message was sent, and the zone the person was in."""

    at: datetime
    zone: str | None

    def again(self) -> SentAt:
        """Sent again now, by the same person."""
        return SentAt(_now(), self.zone)

    def local(self) -> str:
        """The time there, as a clock shows it."""
        return self._there().strftime("%Y-%m-%d %H:%M")

    def _there(self) -> datetime:
        return self.at.astimezone(ZoneInfo(self.zone) if self.zone else None)

    def note(self) -> str:
        local = self._there()
        offset = local.strftime("%z")
        utc = f"UTC{offset[:3]}:{offset[3:5]}"
        where = f"{self.zone} ({utc})" if self.zone else utc
        return f"{SENT_NOTE_PREFIX}{local.strftime('%A, %Y-%m-%d %H:%M')}, {where}]"


def sent_now(zone: str | None) -> SentAt:
    """A message sent now by a person in *zone*, or in this computer's.

    Reads the zone files: call it off the event loop.
    """
    return SentAt(_now(), known_zone(zone) or local_zone())


def with_sent_note(content: Any, sent: SentAt | None) -> Any:
    """A user message's *content* with its line after the person's words."""
    if sent is None:
        return content
    if isinstance(content, str):
        return f"{content}\n\n{sent.note()}"
    return [*content, {"type": "text", "text": sent.note()}]
