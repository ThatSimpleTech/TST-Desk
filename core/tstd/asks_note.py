"""The one note before the person is asked about held calls, and its ``Needed:`` answer (TD-5593).

When something waits for the user's yes at the end of a turn, the todo loop does not push with
"You ended the turn with … Carry on". Instead this note lists what waits, numbered, so the agent
can drop what the job no longer needs, finish what doesn't rest on it, and ask ahead for later
commands that will need a yes too.

The ``Needed:`` first line is for the app alone and never shown to the user (:class:`NeededPrefix`).
Without such a line, or with an out-of-range number, every waiting entry stays.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from .ask_ahead import ASK_AHEAD, named
from .clip_text import one_line
from .protocol import HeldAsk
from .todo_notes import NOTE_PREFIX

#: Begins the note so tests and conversation replays recognise it.
WAITING_HEAD = f"{NOTE_PREFIX} The user is asked next. Waiting:"

#: Maximum length of one entry's summary in the numbered list.
_ITEM_CHARS = 200

_NEEDED_LINE = re.compile(
    r"\A([ \t\r\n]*[*_`]{0,3}needed[*_`]{0,3}[ \t]*:[*_`]{0,3}[ \t]*([^\r\n]*)(?:\r?\n)*)",
    re.IGNORECASE,
)
_NEEDED_START = re.compile(r"^needed[*_`]{0,3}[ \t]*:", re.IGNORECASE)
_NEEDED_OPEN = re.compile(r"^needed[*_`]{0,3}[ \t]*$", re.IGNORECASE)
_NONE = re.compile(r"^none\.?(?:\s*(?:[\u2014\u2013(].*))?$", re.IGNORECASE)
_COMMENT = re.compile(r"\s+(?:[\u2014\u2013]|\()")
_SEP = re.compile(r"[,;&]|\band\b", re.IGNORECASE)
_NUM = re.compile(r"^#?(-?\d+)$")


def _entry_line(number: int, ask: HeldAsk) -> str:
    what = f"Run {named(ask.parts)}" if ask.parts else one_line(ask.summary, _ITEM_CHARS)
    if ask.ahead:
        what += " (asked ahead)"
    return f"{number}. {what}"


def waiting_note(asks: Sequence[HeldAsk]) -> str:
    """The note sent once before the user is asked about *asks*."""
    lines = "\n".join(_entry_line(n, ask) for n, ask in enumerate(asks, 1))
    return (
        f"{WAITING_HEAD}\n{lines}\n"
        "Begin your reply with Needed: <numbers> (or Needed: none): only what the job still "
        "needs, the rest is dropped. Nothing brings the yes sooner: don't try these again, "
        "and start them through no other program. First finish what doesn't rest on them; "
        "what helps as a provisional version, make and name as such. For each later command "
        f"that will need a yes too, call it now with `{ASK_AHEAD}: true`; it won't run."
    )


def asks_for_needed(text: str) -> bool:
    """Whether *text* is the waiting-list note that asks for a ``Needed:`` first line."""
    return WAITING_HEAD in text


def _parse_needed_body(body: str) -> frozenset[int] | None:
    """Parse the numbers (or ``none``) of a ``Needed:`` line without range-checking."""
    body = body.strip().strip("*_`").strip()
    if not body:
        return None
    if _NONE.fullmatch(body):
        return frozenset()
    head = _COMMENT.split(body, maxsplit=1)[0].strip().rstrip(".")
    tokens = _SEP.sub(" ", head).split()
    if not tokens:
        return None
    picked: set[int] = set()
    for token in tokens:
        m = _NUM.fullmatch(token.strip("*_`"))
        if m is None:
            return None
        picked.add(int(m.group(1)))
    return frozenset(picked)


def split_needed(text: str) -> tuple[str, str] | None:
    """Split a leading ``Needed: <numbers|none>`` line from *text*, or None."""
    found = _NEEDED_LINE.match(text)
    if found is None or _parse_needed_body(found.group(2)) is None:
        return None
    end = found.end(1)
    return text[:end], text[end:]


def without_needed(text: str) -> str:
    """*text* without a leading ``Needed:`` line, if one is there."""
    split = split_needed(text)
    return split[1] if split is not None else text


def parse_needed(text: str, count: int) -> frozenset[int] | None:
    """1-based entry numbers named on a leading ``Needed:`` line, or None to keep all.

    ``Needed: none`` returns an empty set (drop all). A missing line, unparseable list, or any
    number outside ``1..count`` returns None so nothing is dropped by mistake.
    """
    found = _NEEDED_LINE.match(text)
    if found is None:
        return None
    picked = _parse_needed_body(found.group(2))
    if picked is None or any(number < 1 or number > count for number in picked):
        return None
    return picked


def _could_be_needed(probe: str) -> bool:
    if _NEEDED_START.match(probe):
        return True
    low = probe.lower()
    if len(low) <= len("needed"):
        return "needed".startswith(low)
    return bool(_NEEDED_OPEN.fullmatch(low))


class NeededPrefix:
    """Streams the first line of a reply, routing a leading ``Needed:`` line to thinking."""

    def __init__(self) -> None:
        self._buf = ""
        self._done = False
        self.stripped = False

    def feed(self, text: str) -> tuple[str | None, str]:
        """Return ``(for_app_or_None, for_rest)`` as chunks arrive."""
        if self._done:
            return None, text
        self._buf += text
        lead = self._buf.lstrip(" \t\r\n")
        if not lead:
            return None, ""
        probe = lead.lstrip("*_`")
        if not _could_be_needed(probe):
            self._done = True
            buf, self._buf = self._buf, ""
            return None, buf
        if "\n" not in lead:
            return None, ""
        after_first = lead.partition("\n")[2]
        if not after_first.strip("\r\n"):
            return None, ""
        self._done = True
        buf, self._buf = self._buf, ""
        split = split_needed(buf)
        if split is None:
            return None, buf
        self.stripped = True
        return split

    def close(self) -> tuple[str | None, str]:
        """Flush anything still buffered when the reply ends."""
        if self._done:
            return None, ""
        self._done = True
        buf, self._buf = self._buf, ""
        if not buf:
            return None, ""
        split = split_needed(buf)
        if split is None:
            return None, buf
        self.stripped = True
        return split
