"""Passwords in the short flags of single programs: ``mysql -pX``, ``curl -u name:X`` (TD-5608).

``-p`` and ``-u`` mean something else to every other program, so these are read only on the
command line of the program itself, from its name to the ``;``, ``|``, ``&`` or line end that
ends it. A stream reads the same line in pieces: :func:`open_command` keeps what is needed of
the part that went out, so that a password is still known for one when it comes.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

#: Without one of these in the text there is nothing to read.
_HINTS = ("curl", "mysql", "mariadb")
_NAME = re.compile(
    r"(?:(?<![A-Za-z0-9_.@-])|(?<=\\[nrt]))"
    r"(?:(?P<curl>curl)|mysql[a-z_]*|mariadb(?:-[a-z]+)*)(?:\.exe)?(?![A-Za-z0-9_.=-])"
)
# Blanks, with the line broken there by a shell's mark for that, also inside a JSON string.
_BLANKS = re.compile(r"(?:[ \t]|[\\`^]\r?\n|\\{3,}(?:r\\+)?n)+")
# From one string of a list to the next: ["curl", "-u", "ana:X"], as it is or in JSON.
_NEXT_STRING = re.compile(r"\\*[\"']\s*,\s*(?P<quote>\\*[\"'])")
_QUOTED = re.compile(r"(?P<quote>\\*[\"'])[\s\S]*?(?<!\\)(?P=quote)")
_QUOTE = re.compile(r"\\*[\"']")
_NAMED = re.compile(
    r"(?P<quote>\\*[\"'])\$[^\s\"'\\]*(?P=quote)"
)  # "$HOST" in the middle of a word
_OPENED = re.compile(r"\\*[\"']|`|\$\(")
_COMMAND = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)|`[^`\n]+`")
_PLAIN = re.compile(r"(?:[^\s\"'`;|&()$\\]|\$(?!\()|\\(?![nrt\"'\\]))+")
# What may still become one of these with the next piece of a stream.
_UNFINISHED = re.compile(r"[`^$]|\\*(?:[\"'](?:\s*(?:,\s*)?\\*|\$[^\s\"'\\]*))?")
# The flags of curl that take no value may stand before the -u: -sSu ana:X.
_CURL_FLAG = re.compile(
    r"(?:-[0-9aBfgGiIjJklLMnNOpqRsSvVZ:#]*[uU]|--(?:proxy-)?user(?:=|(?=\Z)))(?P<value>[\s\S]*)"
)
# Not a value but the place of one, or what docker's -p takes after an image named mysql.
_NO_VALUE = re.compile(r"[$<{(`][\s\S]*|(?:[0-9.]+:)?[0-9-]+:[0-9-]+(?:/[a-z]+)?")
#: How much of a long word a stream goes on reading with.
_KEPT = 128


@dataclass
class _Line:
    """One command line, as far as it has come."""

    name: str
    start: int
    words: list[tuple[int, int]] = field(default_factory=list)
    inner: list[tuple[int, int]] = field(default_factory=list)  # quotes and $(…)
    values: list[tuple[int, int]] = field(default_factory=list)
    #: Where it ended; None while it may go on.
    end: int | None = None
    #: The quote, or the start of a command inside it, that nothing has closed yet.
    quote: str = ""


def _word_end(text: str, at: int, stop: int, line: _Line) -> int:
    """Where the word at *at* ends."""
    start, plain = at, False
    while at < stop:
        if _NEXT_STRING.match(text, at, stop):
            return at
        # After a letter a quote is the end of what the command stands in, but not in
        # `-p"X"`, `--user="ana:X"` or `ana:"X"`.
        glued = plain and text[at - 1] not in ":=" and text[start:at] not in ("-p", "-u", "-U")
        piece = _COMMAND.match(text, at, stop) if not (glued and text[at] == "`") else None
        if piece is None:
            piece = (_NAMED if glued else _QUOTED).match(text, at, stop)
        if piece is not None:
            line.inner.append((at + 1, piece.end()))
            plain = False
        elif (piece := _PLAIN.match(text, at, stop)) is not None:
            plain = True
        elif (opened := _OPENED.match(text, at, stop)) and (not glued or text[at] == "$"):
            line.quote = opened.group()
            return stop
        else:
            return at
        at = piece.end()
    return at


def _read(text: str, name: re.Match[str], stop: int) -> _Line:
    line = _Line(name.group(), name.start())
    at = name.end()
    if (quote := _QUOTE.match(text, at, stop)) and _BLANKS.match(text, quote.end(), stop):
        at = quote.end()  # "C:\tools\curl.exe" -u …
    flag = False
    while at < stop:
        gap = _BLANKS.match(text, at, stop) or _NEXT_STRING.match(text, at, stop)
        if gap is None:
            return _ended(text, at, stop, line)
        start = at = gap.end()
        if (quoted := gap.groupdict().get("quote")) is not None:
            close = re.compile(r"(?<!\\)" + re.escape(quoted)).search(text, at, stop)
            at = close.start() if close else stop
        else:
            at = _word_end(text, at, stop, line)
            if at == start and at < stop:
                return _ended(text, at, stop, line)
        line.words.append((start, at))
        flag = _take_value(text, line, name.group("curl") is not None, flag)
    return _ended(text, stop, stop, line)


def _ended(text: str, at: int, stop: int, line: _Line) -> _Line:
    """*line*, which nothing goes on with at *at*, unless a stream's next piece may."""
    if stop < len(text) or (at < stop and _UNFINISHED.fullmatch(text, at) is None):
        line.end = at
    return line


def _take_value(text: str, line: _Line, curl: bool, flag: bool) -> bool:
    """Note the password in the last word of *line*. Whether that word is a flag whose value
    is the next one; *flag*: the word before it was."""
    start, end = line.words[-1]
    if curl and not flag:
        found = _CURL_FLAG.fullmatch(text[start:end].strip("\"'\\"))
        if found is None:
            return False
        if not found.group("value"):
            return True
        start = text.index(found.group("value"), start, end)
    word = text[start:end]
    if curl:
        name, colon, _ = word.partition(":")
        at = start + len(name) + 1 if colon else end
    else:
        opened = _QUOTE.match(word)
        at = start + (opened.end() if opened else 0)
        at = at + 2 if text.startswith("-p", at) else end
    if (line_end := text.find("\n", at, end)) != -1:  # a quote that nothing closed
        end = line_end
    if (opened := _QUOTE.match(text, at, end)) is not None:
        at = opened.end()
    while at < end and (last := re.search(r"\\*[\"']\Z", text[at:end])) is not None:
        end -= len(last.group())
    if at < end and _NO_VALUE.fullmatch(text, at, end) is None:
        line.values.append((at, end))
    return False


def _lines(text: str, start: int = 0, stop: int | None = None) -> Iterator[_Line]:
    stop = len(text) if stop is None else stop
    while (name := _NAME.search(text, start, stop)) is not None:
        line = _read(text, name, stop)
        yield line
        start = max(name.end(), stop if line.end is None else line.end)
        if line.quote:  # one that may never be closed hides nothing after it
            start = line.words[-1][0]
        for a, b in line.inner:
            yield from _lines(text, a, b)


def program_secret_spans(text: str) -> list[tuple[int, int]]:
    """Where those passwords are in *text*, whatever they look like."""
    if not any(hint in text for hint in _HINTS):
        return []
    return [span for line in _lines(text) for span in line.values]


def open_program_value(text: str) -> int | None:
    """Where the password begins that runs to the end of *text*, if one does."""
    return next((a for a, b in reversed(program_secret_spans(text)) if b == len(text)), None)


def open_command(text: str) -> str | None:
    """What to read before the next piece of a stream where a command line of these programs
    has not ended: all of it, or of a long one the name and the last words. None if none is
    open."""
    if not any(hint in text for hint in _HINTS):
        return None
    line = next((line for line in _lines(text) if line.end is None), None)
    if line is None:
        return None
    if len(text) - line.start <= 2 * _KEPT:
        return text[line.start :]
    if line.values and line.values[-1][1] == len(text):
        flag = line.words[-2:][0][0]
        return f"{line.name} {text[flag : line.values[-1][0] + _KEPT]}"
    for start, _ in line.words[-3:]:
        if len(text) - start <= _KEPT:
            return f"{line.name} {text[start:]}"
    return f"{line.name} {line.quote}{text[-_KEPT:]}"
