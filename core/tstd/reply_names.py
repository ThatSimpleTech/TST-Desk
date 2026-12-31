"""Which of a job's files its reply names (TD-5600).

"The cards are in `cards.html`" says which file a person will look for, so the window should
name that one. A name counts only when it means exactly one file that the job made or changed:
with ``a/index.html`` and ``b/index.html``, "index.html" means neither. A name in a code block is
part of an example or of what a command printed, and doesn't count.
"""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Collection, Iterator
from pathlib import Path
from urllib.parse import unquote

from .late import late_re as re

_FENCE = re.compile(r" {0,3}(?:>\s?)*\s*(`{3,}|~{3,})(.*)")
_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")
#: Where a link leads: ``](tea%20cards.html "The cards")`` or ``](<tea cards.html>)``.
_LINK = re.compile(
    r"""\]\(\s*(?:<([^<>\n]*)>|((?>[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)))(?>[^()\n]*)\)"""
)
#: A sign of the reply's own that its text keeps from being read as a mark: ``my\_cards.html``.
_KEPT = re.compile(r"\\([_*`~\[\]()#])")
#: A longer name goes on: ``cards.html.bak``, ``cards.html/a``, ``cards.html-old.zip``.
_GOES_ON = re.compile(r"[a-z0-9_~]|[./]\w|-[\w-]*\.\w", re.IGNORECASE)
#: What stands around a whole name. With more in it than the name, it is a longer one or a command.
_AROUND = (("`", "`"), ('"', '"'), ("\u201c", "\u201d"), ("\u201e", "\u201c"), ("\u00ab", "\u00bb"))
#: So many words before a name may belong to it, and the marks that may stand before them.
_WORDS, _MARKS = 5, "*_`'\"([<\u201c\u201e\u00ab"
#: Where a link led, once it is written out.
_TO, _END = "\ue000", "\ue001"


def named_in_reply(reply: str, paths: Collection[str], folder: Path) -> list[str]:
    """Those of *paths*, files in *folder* or whole paths, that *reply* names for certain."""
    text = _plain(_LINK.sub(_written_out, _KEPT.sub(r"\1", _without_code(reply))))
    low = _lower(text)
    at: dict[tuple[int, int], dict[str, str]] = {}
    for path in paths:
        for name in _names(_plain(path), _plain(str(folder / path))):
            for place in _places(low, _lower(name)):
                at.setdefault(place, {})[path] = name
    found: set[str] = set()
    for (start, end), files in at.items():
        if any(a <= start and end <= b and (a, b) != (start, end) for a, b in at):
            continue  # part of a longer name
        if len(files) > 1:  # two names that differ in capitals only
            files = {path: name for path, name in files.items() if name == text[start:end]}
        if len(files) != 1 or not _is_whole(text, start, end):
            continue
        [(path, name)] = files.items()
        if not _longer_there(text[:start], name, str(folder / path)):
            found.add(path)
    return [path for path in paths if path in found]


def _without_code(reply: str) -> str:
    """*reply* without its code blocks, fenced or set in by four spaces."""
    kept: list[str] = []
    fence = ""
    blank, code, item = True, False, False
    for line in reply.splitlines():
        mark = _FENCE.match(line)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
            continue
        if mark and not (mark[1][0] == "`" and "`" in mark[2]):
            fence, blank, code = mark[1], False, False
            continue
        if not line.strip():
            blank = True
            continue
        set_in = line.expandtabs(4).startswith("    ")
        code = set_in and not item and (blank or code)
        blank = False
        if code:
            continue
        if not set_in:
            item = _ITEM.match(line) is not None or (item and line.startswith(" "))
        kept.append(line)
    return "\n".join(kept)


def _written_out(link: re.Match[str]) -> str:
    return f"]{_TO}{unquote(link[1] if link[1] is not None else link[2])}{_END}"


def _plain(text: str) -> str:
    """One way to write each letter, and each folder's stroke."""
    return unicodedata.normalize("NFC", text).replace("\\", "/").replace("file:///", "/")


def _lower(text: str) -> str:
    """*text* in small letters, each sign still at its place."""
    return "".join(low if len(low := sign.lower()) == 1 else sign for sign in text)


def _names(path: str, whole: str) -> Iterator[str]:
    """How a reply may name the file: its whole path, or its name with folders before it. A
    word without an ending ("notes", "tea cards") names a file only with its folder."""
    yield from {whole, f"./{path}"}
    parts = path.strip("/").split("/")
    for first in range(len(parts)):
        name = "/".join(parts[first:])
        if "." in parts[-1].lstrip(".") or "/" in name:
            yield name


def _places(text: str, name: str) -> Iterator[tuple[int, int]]:
    """Where *name* stands in *text* by itself."""
    start = text.find(name)
    while start >= 0:
        end = start + len(name)
        if not _joined(text[:start][-1:], name[0]) and not _more(name[-1], text[end : end + 200]):
            yield start, end
        start = text.find(name, start + 1)


def _joined(before: str, first: str) -> bool:
    """Whether the sign *before* a name that begins with *first* belongs to a longer one. In a
    script that writes no spaces it is the word before it."""
    if not before or (unicodedata.category(before) == "Lo" and first.isascii()):
        return False
    return before.isalnum() or before in "_-./~@#$%&+" or unicodedata.category(before)[0] == "M"


def _more(last: str, rest: str) -> bool:
    """Whether a name that ends with *last* goes on in *rest*, and not only the sentence of a
    script that writes no spaces."""
    return _GOES_ON.match(rest) is not None if last.isascii() else rest[:1].isalnum()


def _is_whole(text: str, start: int, end: int) -> bool:
    """Whether the marks around a name, if there are any, hold nothing but the name."""
    line = text.rfind("\n", 0, start) + 1
    before, after = text[line:start], text[end : end + 1]
    if after == _END:
        return before.endswith(_TO)
    for opens, closes in _AROUND:
        if after == closes:
            inside = (
                before.count(opens) % 2 == 1
                if opens == closes
                else before.rfind(opens) > before.rfind(closes)
            )
            if inside and not before.endswith(opens):
                return False
    return True


def _longer_there(before: str, name: str, whole: str) -> bool:
    """Whether the words *before* a name belong to it: with a ``tea cards.html`` beside it,
    which the job only read, "I took them from tea cards.html" doesn't mean ``cards.html``."""
    if not before.endswith(" "):
        return False
    words = before.rpartition("\n")[2].split(" ")[-_WORDS - 1 : -1]
    top = whole[: len(whole) - len(name)]
    return any(
        os.path.exists(f"{top}{' '.join(words[first:]).lstrip(_MARKS)} {name}")
        for first in range(len(words))
        if words[first].strip(_MARKS)
    )


__all__ = ["named_in_reply"]
