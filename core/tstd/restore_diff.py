"""The diff that "Restore files to here" shows (TD-5125, TD-5585).

Files that hold passwords and keys are shown by their name only, never what is
in them: the preview also goes to a phone.
"""

from __future__ import annotations

import difflib
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from .clip_text import keep_start

#: The shown diff stops here; the file list is always whole.
MAX_DIFF_CHARS = 200_000

_NAME_ONLY = (
    ".env",
    ".env.*",
    "*.env",
    ".envrc",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "credentials",
    "id_rsa",
    "id_ecdsa",
    "id_ed25519",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
)


def is_name_only(path: str) -> bool:
    """Whether the content of *path* is never shown."""
    name = PurePosixPath(path.replace("\\", "/")).name.casefold()
    return any(fnmatchcase(name, pattern) for pattern in _NAME_ONLY)


class DiffText:
    """Files' diffs one after the other, until the room is used up."""

    #: A bigger file is named and not compared: that takes long, and nobody reads it here.
    MAX_FILE_BYTES = 200_000

    def __init__(self) -> None:
        self.text = ""
        self.cut = False

    def add(self, diff: str) -> None:
        self.text, self.cut = cut_short(self.text + diff)


def cut_short(text: str) -> tuple[str, bool]:
    """*text* up to the last whole line that has room, and whether something is missing."""
    if len(text) <= MAX_DIFF_CHARS:
        return text, False
    cut = text.rfind("\n", 0, MAX_DIFF_CHARS)
    return text[:cut] if cut > 0 else keep_start(text, MAX_DIFF_CHARS, ""), True


def diff_of(path: str, then: bytes | None, now: bytes | None, *, gone: bool = False) -> str:
    """The lines from *then* to *now* as git writes them; None is a file that isn't there.

    "" when one of the two is no text, or *now* can't be shown and isn't *gone*.
    """
    if now is None and not gone:
        return ""
    try:
        old, new = (None if data is None else _lines(data) for data in (then, now))
    except UnicodeDecodeError:
        return ""
    before = "/dev/null" if old is None else f"a/{path}"
    after = "/dev/null" if new is None else f"b/{path}"
    lines = difflib.unified_diff(old or [], new or [], before, after, lineterm="")
    return "".join(f"{line}\n" for line in (f"diff --git a/{path} b/{path}", *lines))


def _lines(data: bytes) -> list[str]:
    if b"\0" in data:
        raise UnicodeDecodeError("utf-8", data, 0, 1, "not a text")
    return data.decode("utf-8").splitlines()


__all__ = [
    "MAX_DIFF_CHARS",
    "DiffText",
    "cut_short",
    "diff_of",
    "is_name_only",
]
