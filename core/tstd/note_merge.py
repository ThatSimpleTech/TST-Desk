"""Put a change to a note onto what the note says by now (TD-5605).

A proposed change can wait for long, and two chats of one project each have
theirs. Joined line by line, a line of one change ended up in the middle of the
other: a command in the wrong code block, a setting under the wrong heading.
Here a code block is one piece, and what either side wrote stays together and
under the heading it was written under.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"(#{1,6})\s")


@dataclass(frozen=True)
class _Piece:
    """A line, or a whole code block or comment."""

    text: str
    gap: int  # the blank lines before it; -1: none, as it began the note

    @property
    def level(self) -> int:
        """1 to 6 for a heading, else 0."""
        found = _HEADING.match(self.text)
        return len(found.group(1)) if found else 0


def _pieces(note: str) -> list[_Piece]:
    lines = note.splitlines()
    found: list[_Piece] = []
    at = gap = 0
    while at < len(lines):
        line = lines[at]
        if not line.strip():
            at, gap = at + 1, gap + 1
            continue
        end = at + 1
        fence = _FENCE.match(line)
        if fence is not None:
            closing = re.compile(rf" {{0,3}}{re.escape(fence.group(1))}[`~]*\s*")
            while end < len(lines) and not closing.fullmatch(lines[end]):
                end += 1
            end += 1
        elif line.lstrip().startswith("<!--") and "-->" not in line:
            while end < len(lines) and "-->" not in lines[end]:
                end += 1
            end += 1
        found.append(_Piece("\n".join(lines[at:end]), gap if found or gap else -1))
        at, gap = end, 0
    return found


def _same(a: Sequence[_Piece], b: Sequence[_Piece]) -> SequenceMatcher[str]:
    return SequenceMatcher(None, [p.text for p in a], [p.text for p in b], autojunk=False)


def _new(before: Sequence[_Piece], now: Sequence[_Piece]) -> set[int]:
    """Where in *now* the pieces stand that *before* did not have."""
    codes = _same(before, now).get_opcodes()
    return {i for how, _a, _b, lo, hi in codes if how != "equal" for i in range(lo, hi)}


_Path = tuple[str, ...]


@dataclass
class _Section:
    """What stands under one heading, with the headings above it and that heading first."""

    path: _Path
    pieces: list[_Piece]


def _sections(pieces: Sequence[_Piece]) -> list[_Section]:
    """*pieces* by heading; first what stands under none of theirs."""
    found = [_Section((), [])]
    under: list[_Piece] = []
    for piece in pieces:
        if piece.level:
            under = [*(p for p in under if p.level < piece.level), piece]
            found.append(_Section(tuple(p.text for p in under), []))
        found[-1].pieces.append(piece)
    return found


def _joined(first: list[_Piece], second: list[_Piece]) -> list[_Piece]:
    """Both, one after the other, without what they share."""
    texts, others = [p.text for p in first], [p.text for p in second]
    for small, big, whole in ((others, texts, first), (texts, others, second)):
        if any(big[i : i + len(small)] == small for i in range(len(big) - len(small) + 1)):
            return whole
    kept = []
    for i, piece in enumerate(second):
        alone = i + 1 == len(second) or not second[i + 1].text[:1].isspace()
        if not (alone and piece.text in texts and piece.text.startswith(("- ", "* "))):
            kept.append(piece)
    return [*first, *kept]


def _place(sections: list[_Section], heading: _Piece, path: _Path) -> _Section:
    """The section at *path*, put in where it belongs when there is none."""
    for section in sections:
        if section.path == path:
            return section
    inside = [i for i, s in enumerate(sections) if s.path[: len(path) - 1] == path[:-1]]
    at = inside[-1] + 1
    if len(path) == 1:  # and before a heading that would take it in
        shallow = (i for i in inside if i and sections[i].pieces[0].level < heading.level)
        at = next(shallow, at)
    made = _Section(path, [heading])
    sections.insert(at, made)
    return made


def _both(before: list[_Piece], now: list[_Piece], after: list[_Piece]) -> list[_Piece]:
    """Two changes in one place: *after*, and what is new in *now*, by heading."""
    gone = _new(now, before)  # taken out since, so it stays out
    stays = {p.text for i, p in enumerate(before) if i not in gone}
    out = {before[i].text for i in gone} - stays
    added = _new(before, after)  # and no other line that says the same
    result = _sections(
        [p for i, p in enumerate(after) if p.level or i in added or p.text not in out]
    )
    fresh, at = _new(before, now), 0
    headings: dict[_Path, _Piece] = {}
    for section in _sections(now):
        path, places = section.path, range(at, at + len(section.pieces))
        at = places.stop
        if path:
            headings[path] = section.pieces[0]
            places = places[1:]
        lines = [now[i] for i in places if i in fresh]
        if not lines and not (path and at - len(section.pieces) in fresh):
            continue
        for depth in range(1, len(path)):
            _place(result, headings[path[:depth]], path[:depth])
        held = _place(result, headings[path], path) if path else result[0]
        head = held.pieces[: len(path[:1])]
        held.pieces = [*head, *_joined(held.pieces[len(head) :], lines)]
    left = [
        s
        for i, s in enumerate(result)
        if not (
            [p.text for p in s.pieces if p.level and p.text in out] == [p.text for p in s.pieces]
            and s.path
            and not any(o.path[: len(s.path)] == s.path for o in result[i + 1 :])
        )
    ]
    return [piece for section in left for piece in section.pieces]


def _regions(
    before: list[_Piece], now: list[_Piece], after: list[_Piece]
) -> Iterator[tuple[list[_Piece], list[_Piece], list[_Piece], list[_Piece]]]:
    """What stands between the pieces all three share, with the shared ones that follow."""
    mine = _same(before, now).get_matching_blocks()
    theirs = _same(before, after).get_matching_blocks()
    at = (0, 0, 0)
    i = j = 0
    while i < len(mine) and j < len(theirs):
        a, b = mine[i], theirs[j]
        start, end = max(a.a, b.a), min(a.a + a.size, b.a + b.size)
        if start < end or start == len(before):
            here = (start, a.b + start - a.a, b.b + start - b.a)
            if start == len(before):
                here = (len(before), len(now), len(after))
            size = max(0, end - start)
            shared = now[here[1] : here[1] + size]
            yield before[at[0] : here[0]], now[at[1] : here[1]], after[at[2] : here[2]], shared
            at = (here[0] + size, here[1] + size, here[2] + size)
            if start == len(before):
                return
        if a.a + a.size < b.a + b.size:
            i += 1
        else:
            j += 1


def onto(now: str, before: str, after: str) -> str:
    """*now* with what *before* -> *after* changes."""
    out: list[_Piece] = []
    for was, mine, theirs, shared in _regions(_pieces(before), _pieces(now), _pieces(after)):
        texts = [[p.text for p in part] for part in (was, mine, theirs)]
        if texts[1] == texts[0]:
            out += theirs
        elif texts[2] in (texts[0], texts[1]):
            out += mine
        else:
            out += _both(was, mine, theirs)
        out += shared
    lines: list[str] = []
    for piece in out:
        # What began its own note has a blank line before it once it follows something.
        gap = piece.gap if piece.gap >= 0 else int(bool(lines and piece.level))
        lines += [""] * gap + [piece.text]
    return "\n".join(lines) + "\n" if lines else ""
