"""Text with its line endings held apart, so an edit can leave them alone (TD-5496).

The model reads and writes ``\\n``. A file may use ``\\r\\n``, or a mix. Reading
one as plain text and writing it back gave every line the same ending, so a
one-word change showed up as a change to the whole file. Here the text is
matched with ``\\n`` only, while each line's own ending is carried along
beside it and put back when the file is written.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

_ENDING = re.compile(r"\r\n|\r|\n")
_NAMES = {"\r\n": "CRLF", "\r": "CR", "\n": "LF"}


def plain(text: str) -> str:
    """*text* with every line ending written as ``\\n``."""
    return _ENDING.sub("\n", text) if "\r" in text else text


@dataclass(frozen=True)
class EndedText:
    """``text`` uses ``\\n`` only; ``endings[i]`` is what its i-th ``\\n`` stands for."""

    text: str
    endings: list[str]

    @classmethod
    def of(cls, raw: str) -> EndedText:
        return cls(plain(raw), _ENDING.findall(raw))

    def raw(self) -> str:
        """The text with each line's own ending."""
        kinds = set(self.endings)
        if len(kinds) <= 1:
            return self.text.replace("\n", self.main)
        lines = self.text.split("\n")
        return "".join(line + end for line, end in zip(lines, [*self.endings, ""], strict=True))

    @property
    def main(self) -> str:
        """The ending most lines use, which is what an added line gets.

        Text with no line ending yet gets the system's own.
        """
        return Counter(self.endings).most_common(1)[0][0] if self.endings else os.linesep

    @property
    def kind(self) -> str:
        """The line endings by name, for a result the model reads."""
        kinds = set(self.endings)
        return _NAMES[self.main] if len(kinds) <= 1 else "mixed"

    def replace(self, old: str, new: str) -> tuple[EndedText, int]:
        """Every *old* turned into *new*, and how many there were.

        Lines outside them keep their endings. An ending the caller wrote
        out (``\\r``) and that is really in the file is taken at its word:
        that is how a call asks for the endings themselves to change. An
        empty *old* is found before every character and at the end, as
        ``str.replace`` has it, so it fits once in an empty file.
        """
        if not old or "\r" in old or "\r" in new:
            changed, found = _whole_endings(old).subn(lambda _match: new, self.raw())
            if found:
                return EndedText.of(changed), found
        old, new = plain(old), plain(new)
        main, span = self.main, old.count("\n")
        text: list[str] = []
        endings: list[str] = []
        at = line = found = 0
        while (hit := self.text.find(old, at)) != -1:
            before = self.text[at:hit]
            inside = line + before.count("\n")
            text += (before, new)
            endings += self.endings[line:inside]
            endings += _carried(old, self.endings[inside : inside + span], new, main)
            at, line = hit + len(old), inside + span
            found += 1
        return EndedText("".join([*text, self.text[at:]]), endings + self.endings[line:]), found

    def rewritten(self, new: str) -> EndedText:
        """The whole text replaced by *new*, whose endings are all ``\\n``."""
        return EndedText(new, _carried(self.text, self.endings, new, self.main))


def _whole_endings(old: str) -> re.Pattern[str]:
    """*old* as written, but never half of a ``\\r\\n``.

    Without this, turning ``\\n`` into ``\\r\\n`` would double the ``\\r`` on
    every line that already has one.
    """
    start = r"(?<!\r)" if old.startswith("\n") else ""
    end = r"(?!\n)" if old.endswith("\r") else ""
    return re.compile(start + re.escape(old) + end)


def _carried(old: str, endings: list[str], new: str, main: str) -> list[str]:
    """The endings for *new*, which takes the place of *old*.

    A line that is still there keeps its own, and so does one changed in
    place. A line that was added gets *main*.
    """
    wanted = new.count("\n")
    if set(endings) <= {main}:
        return [main] * wanted
    was, now = old.split("\n")[:-1], new.split("\n")[:-1]
    out = [main] * wanted
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, was, now).get_opcodes():
        if tag in ("equal", "replace"):
            kept = min(i2 - i1, j2 - j1)
            out[j1 : j1 + kept] = endings[i1 : i1 + kept]
    return out
