"""The whole sentence that a piece of the user's message stands in (TD-5597).

Of "Never touch the css folder." a model may send back "touch the css folder". That is the
opposite, and it would head every request from then on as a rule of the user. So the app
looks for the sentence itself: with that a rule is kept, and a piece that leaves out what
turns the sentence around, its "never" or "don't", is refused.

A line of a list counts together with the line above the list when that one turns it around:
"Don't do these:" and "- push to main".
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from typing import NamedTuple

#: Signs that a keyboard and a model write differently.
_SIGNS = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b\u0060\u00b4", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f\u00ab\u00bb", '"'),
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212", "-"),
        "\u2026": "...",
    }
)
#: What may stand around a rule and is no part of it.
_AROUND = " \t\r\n\"'.,;:!"

_END = re.compile(r"[.!?\u2026]+[\"'\u201d\u2019\u00bb)\]*_]*\s+")
#: A full stop that ends no sentence: "e.g. the css folder".
_SHORTENED = re.compile(
    r"(?:^|[\s(])(?:\w|e\.g|i\.e|z\.b|d\.h|u\.a|p\.ej|etc|vs|approx|resp|bzw|ca)\.\s+$", re.I
)
_ITEM = re.compile(r"\s*(?:[-*+\u2022\u2013]|\d{1,3}[.)]|\[[ xX]?\])\s+")
_HEADING = re.compile(r"\s*#{1,6}\s+")
#: From this length on a line may have been broken for its width only.
_WIDE = 60

#: In English, Spanish and German: what turns a sentence around (negation or restriction).
_TURNS = re.compile(
    r"\b(?:never|not|no|nor|neither|none|nobody|nothing|without|avoid|stop|unless|except|cannot"
    r"|only|forbid(?:s|den|ding)?|prohibit(?:s|ed|ing)?|skip(?:s|ped|ping)?|refrain(?:s|ed|ing)?"
    r"|ban(?:s|ned|ning)?"
    r"|\w+n't|(?:do|does|did|is|are|was|wo|ca|must|should|would|could)nt"
    r"|nunca|jam\u00e1s|jamas|ni|sin|tampoco|nada|ninguna?|evitar?|prohib\w*|s\u00f3lo|solo|omit\w*"
    r"|nie|niemals|nicht|nichts|kein\w*|ohne|verbiet\w*|verboten|nur)\b"
)


class Piece(NamedTuple):
    """Where words of a rule stand."""

    words: str  # as the user wrote them
    sentence: str  # the whole of it, or of the few that they reach over, without its full stop
    turned: bool  # whether the words leave out what turns it around


class _Sentence(NamedTuple):
    text: str
    mark: str  # "- " or "1. " of a line in a list
    lead: str  # what stands above and turns it around


def one_line(text: str) -> str:
    """*text* on one line, as a rule is kept."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def _plain(text: str) -> tuple[str, list[int]]:
    """*text* as two copies of it are compared, and where in it each sign stands."""
    signs: list[str] = []
    places: list[int] = []
    for at, sign in enumerate(text):
        for plain in sign.translate(_SIGNS).casefold():
            signs.append(plain)
            places.append(at)
    return "".join(signs), places


def key_of(rule: str) -> str:
    """*rule* as it is compared."""
    return _plain(one_line(rule))[0].strip(_AROUND)


def _turns(text: str) -> bool:
    return _TURNS.search(_plain(text)[0]) is not None


def _drops(words: str, outside: str) -> bool:
    """Whether *words* leave *outside* what turns their sentence around, and have none of it."""
    return _turns(outside) and not _turns(words)


def _spans(wanted: str, line: str) -> Iterator[tuple[int, int]]:
    """Each place in *line* that *wanted* repeats, in whole words."""
    plain, places = _plain(line)
    found = plain.find(wanted)
    while found >= 0:
        begin, end = places[found], places[found + len(wanted) - 1] + 1
        while begin and line[begin].isalnum() and line[begin - 1].isalnum():
            begin -= 1
        while end < len(line) and line[end - 1].isalnum() and line[end].isalnum():
            end += 1
        yield begin, end
        found = plain.find(wanted, found + len(wanted))


def _split(text: str) -> Iterator[str]:
    begin = 0
    for end in _END.finditer(text):
        if not _SHORTENED.search(text, begin, end.end()):
            yield text[begin : end.end()]
            begin = end.end()
    yield text[begin:]


def _sentences(text: str) -> list[_Sentence]:
    """The sentences of a message in their order. A line ends one, unless it is as wide as a
    line that was broken for its width, or ends with a comma."""
    found: list[_Sentence] = []
    lead = ""
    before = ""  # the line above, "" for none
    listed = False  # whether that belongs to a list
    for line in unicodedata.normalize("NFC", text).splitlines():
        if not line.strip():
            before = ""
            continue
        mark = _ITEM.match(line) or _HEADING.match(line)
        goes_on = (
            mark is None
            and bool(before)
            and (len(before) >= _WIDE or before.endswith(","))
            and not before.endswith((".", "!", "?", ":"))
        )
        heading = mark is not None and "#" in mark.group()
        if heading or (mark is None and not goes_on and (listed or not before)):
            lead = ""
        listed = (mark is not None and not heading) or (goes_on and listed)
        own = line[mark.end() :] if mark is not None else line
        for n, one in enumerate(filter(None, map(one_line, _split(own)))):
            if goes_on and n == 0 and found:
                last = found.pop()
                found.append(last._replace(text=f"{last.text} {one}"))
            else:
                sign = one_line(mark.group()) + " " if mark is not None and n == 0 else ""
                found.append(_Sentence(one, sign, lead))
        before = line.strip()
        if found and (heading or before.endswith(":")) and _turns(found[-1].text):
            lead = found[-1].text.rstrip(":") + ":"
    return found


def _in_text(wanted: str, text: str) -> Iterator[Piece]:
    sentences = _sentences(text)
    line, ends = "", []
    for one in sentences:
        line += f"{' ' if line else ''}{one.mark}{one.text}"
        ends.append(len(line))
    for begin, end in _spans(wanted, line):
        first = next(n for n, last in enumerate(ends) if begin < last)
        last = next(n for n, last in enumerate(ends) if end <= last)
        lead = sentences[first].lead
        starts = ends[first] - len(sentences[first].text)
        outside = f"{lead} {line[starts:begin]} | {line[end : ends[last]]}"
        whole = f"{lead} {line[starts : ends[last]]}" if lead else line[starts : ends[last]]
        yield Piece(line[begin:end], whole.rstrip(".!"), _drops(line[begin:end], outside))
    for one in sentences:
        whole = f"{one.lead} {one.text}"
        for begin, end in _spans(wanted, whole) if one.lead else ():
            if begin < len(one.lead) < end:  # else it was found above
                outside = f"{whole[:begin]} | {whole[end:]}"
                yield Piece(whole[begin:end], whole.rstrip(".!"), _drops(whole[begin:end], outside))


def find_piece(rule: str, said: Iterable[str]) -> Piece | None:
    """Where the words of *rule* stand in *said*, what the user wrote; None when nowhere.

    The first text that has them counts. When they stand in it more than once, one place
    where they leave out what turns the sentence around is enough to say so.
    """
    wanted = key_of(rule)
    if not wanted:
        return None
    for text in said:
        found = list(_in_text(wanted, text))
        if found:
            return next((piece for piece in found if piece.turned), found[0])
    return None


__all__ = ["Piece", "find_piece", "key_of", "one_line"]
