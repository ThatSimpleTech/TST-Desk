"""Shorten a text that somebody gets to see: its secrets go first, then it is cut (TD-5612).

A key is known by its whole shape. Cut first, the rest of one no longer looks like a key, and
every later look for secrets lets it pass: a card, an alert and a mail then showed the first
half of a password. So whatever shortens a command, a check, an argument, a title or a reason
does it here. ``tests/test_secrets_before_the_cut.py`` finds a cut that does not.
"""

from __future__ import annotations

from .logging import REDACTED, redact_secrets
from .named_secrets import secret_spans

#: How much more of a long text is read for secrets than what is kept of it: a file's one line
#: can have millions of characters. A key that begins in the part that is kept is known by so
#: much of it, or it ends before.
_AHEAD = 20_000


def keep_start(text: str, limit: int, mark: str = "\u2026") -> str:
    """The beginning of *text* without its secrets, at most *limit* characters with *mark*."""
    return _start(_read(text, text[: limit + _AHEAD], limit), limit, mark)


def keep_end(text: str, limit: int, mark: str = "") -> str:
    """The end of *text* without its secrets, at most *limit* characters with *mark*."""
    near = _read(text, text[-(limit + _AHEAD) :], limit)
    if len(near) <= limit:
        return near
    keep = max(0, limit - len(mark))
    cut = len(near) - keep
    for match_start, val_start, val_end in secret_spans(near):
        if match_start < cut < val_end:
            rest = near[val_end:]
            head = near[cut : max(cut, val_start)] + REDACTED
            if len(head) + len(rest) <= keep:
                return mark + head + rest
            if len(REDACTED) + len(rest) <= keep:
                return mark + REDACTED + rest
            if rest:
                return mark + rest
            return mark + (REDACTED[-keep:] if keep else "")
        if match_start >= cut:
            break
    return mark + near[cut:]


def one_line(text: str, limit: int, mark: str = "\u2026") -> str:
    """:func:`keep_start` of *text* on one line."""
    # Before the lines are joined: a flag and its password can stand on two of them.
    return _start(" ".join(redact_secrets(text).split()), limit, mark)


def _read(text: str, near: str, limit: int) -> str:
    """*near*, the part of *text* that is read, without its secrets; all of *text* when so much
    of *near* was a secret that its far end would come into view."""
    clean = redact_secrets(near)
    if len(near) < len(text) and len(clean) < limit + _AHEAD // 2:
        return redact_secrets(text)
    return clean


def _start(text: str, limit: int, mark: str) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(mark))].rstrip() + mark if mark else text[:limit]
