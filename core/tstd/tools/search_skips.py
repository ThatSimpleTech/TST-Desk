"""What a search did not look into, so "no matches" is never taken as proof (TD-5501).

``fs_grep`` leaves some files out: big ones, binary ones, ignored ones. It
used to say nothing about it, and a search of a 3 MB log for an error that is
in it answered "(no matches)". Everything left out is collected here and
named in a note under the result.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

#: Names one reason lists before it says how many more there are.
_NAMES_SHOWN = 5

LARGE, BINARY, UNREADABLE, OUTSIDE = "large", "binary", "unreadable", "outside"


class NotSearched(Exception):
    """A file the search can't look into; ``why`` is one of the reasons above."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class LeftOut:
    """The files and folders one search left out, by reason."""

    def __init__(self) -> None:
        self._files: dict[str, list[str]] = defaultdict(list)
        self.ignored: list[str] = []
        self.shut: list[str] = []

    def add(self, why: str, name: str) -> None:
        self._files[why].append(name)

    def notes(self, root: Path, size_limit: int) -> list[str]:
        """The bracketed notes for the result; none when all was searched."""
        parts: list[str] = []
        if large := self._files[LARGE]:
            size = f"over {size_limit // (1024 * 1024)} MB"
            parts.append(
                f"{_count(large, 'file')} {size} ({_names(large)}; name one as path to search it)"
            )
        if binary := self._files[BINARY]:
            parts.append(f"{_count(binary, 'binary file')} ({_names(binary)})")
        if unreadable := self._files[UNREADABLE]:
            parts.append(f"{_count(unreadable, 'unreadable file')} ({_names(unreadable)})")
        if self.shut:
            parts.append(f"{_count(self.shut, 'unreadable folder')} ({_names(self.shut)})")
        if self.ignored:
            # Folders nearest the root say the most.
            nearest = sorted(self.ignored, key=lambda name: (name.rstrip("/").count("/"), name))
            parts.append(
                f"{_count(nearest, 'ignored path')} ({_names(nearest)}; "
                "include_ignored=true searches them)"
            )
        out = [f"[not searched: {', '.join(parts)}]"] if parts else []
        if outside := self._files[OUTSIDE]:
            out.append(
                f"[skipped {len(outside)} linked file(s) that point outside {root}: "
                f"{_names(outside)}]"
            )
        return out


def _count(names: list[str], what: str) -> str:
    return f"{len(names)} {what}{'' if len(names) == 1 else 's'}"


def _names(names: list[str]) -> str:
    more = len(names) - _NAMES_SHOWN
    return ", ".join(names[:_NAMES_SHOWN]) + (f" and {more} more" if more > 0 else "")
