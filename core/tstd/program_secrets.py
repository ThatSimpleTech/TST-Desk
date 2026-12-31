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
_HINT = re.compile(r"curl|mysql|mariadb")
_BEFORE_NAME_BAD = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.@-")
_AFTER_NAME_BAD = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.=-")
_LOWER = frozenset("abcdefghijklmnopqrstuvwxyz")
_LOWER_UNDERSCORE = frozenset("abcdefghijklmnopqrstuvwxyz_")
_HOST_CHARS = frozenset("0123456789.")
_PORT_CHARS = frozenset("0123456789-")

# Blanks, with the line broken there by a shell's mark for that, also inside a JSON string.
_BLANKS = re.compile(r"(?:[ \t]|[\\`^]\r?\n|\\{3,}(?:r\\+)?n)+")
_COMMAND = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)|`[^`\n]+`")
_PLAIN = re.compile(r"(?:[^\s\"'`;|&()$\\]|\$(?!\()|\\(?![nrt\"'\\]))+")
# The flags of curl that take no value may stand before the -u: -sSu ana:X.
_CURL_FLAG = re.compile(
    r"(?:-[0-9aBfgGiIjJklLMnNOpqRsSvVZ:#]*[uU]|--(?:proxy-)?user(?:=|(?=\Z)))(?P<value>[\s\S]*)"
)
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


def _match_quote(text: str, at: int, stop: int) -> int | None:
    """End index of ``\\*["']`` at *at*, or None."""
    i = at
    while i < stop and text[i] == "\\":
        i += 1
    if i < stop and text[i] in "\"'":
        return i + 1
    return None


def _find_close_quote(text: str, at: int, stop: int, quoted: str) -> int | None:
    """Start index of the first unescaped *quoted* in ``text[at:stop]``, or None."""
    pos = at
    while (found := text.find(quoted, pos, stop)) != -1:
        if found == 0 or text[found - 1] != "\\":
            return found
        pos = found + 1
    return None


def _match_quoted(text: str, at: int, stop: int) -> int | None:
    """End index of a matched quote pair starting at *at*, or None."""
    q_end = _match_quote(text, at, stop)
    if q_end is None:
        return None
    quote = text[at:q_end]
    close = _find_close_quote(text, q_end, stop, quote)
    return None if close is None else close + len(quote)


def _match_named(text: str, at: int, stop: int) -> int | None:
    """End index of ``"$HOST"`` (with optional escaped quotes) at *at*, or None."""
    q_end = _match_quote(text, at, stop)
    if q_end is None or q_end >= stop or text[q_end] != "$":
        return None
    quote = text[at:q_end]
    i = q_end + 1
    while i < stop and not text[i].isspace() and text[i] not in "\"'\\":
        i += 1
    if i + len(quote) <= stop and text.startswith(quote, i, stop):
        return i + len(quote)
    return None


def _match_next_string(text: str, at: int, stop: int) -> tuple[int, str] | None:
    """``(end, quote)`` from one list string to the next (``["curl", "-u", ...]``), or None."""
    first_end = _match_quote(text, at, stop)
    if first_end is None:
        return None
    i = first_end
    while i < stop and text[i].isspace():
        i += 1
    if i >= stop or text[i] != ",":
        return None
    i += 1
    while i < stop and text[i].isspace():
        i += 1
    second_end = _match_quote(text, i, stop)
    if second_end is None:
        return None
    return second_end, text[i:second_end]


def _match_opened(text: str, at: int, stop: int) -> str | None:
    """Opener (quote, backtick, or ``$(``) at *at*, or None."""
    q_end = _match_quote(text, at, stop)
    if q_end is not None:
        return text[at:q_end]
    if at < stop and text[at] == "`":
        return "`"
    if text.startswith("$(", at, stop):
        return "$("
    return None


def _is_unfinished(text: str, at: int) -> bool:
    """Whether ``text[at:]`` may still complete a quote, comma, or variable with the next piece."""
    n = len(text)
    if n - at == 1 and text[at] in "`^$":
        return True
    i = at
    while i < n and text[i] == "\\":
        i += 1
    if i == n:
        return True
    if text[i] not in "\"'":
        return False
    i += 1
    if i < n and text[i] == "$":
        i += 1
        while i < n and not text[i].isspace() and text[i] not in "\"'\\":
            i += 1
        return i == n
    while i < n and text[i].isspace():
        i += 1
    if i < n and text[i] == ",":
        i += 1
        while i < n and text[i].isspace():
            i += 1
    while i < n and text[i] == "\\":
        i += 1
    return i == n


def _is_no_value(text: str, at: int, end: int) -> bool:
    """Not a password but a placeholder or a docker port map (``host:p1:p2/proto``)."""
    if at >= end:
        return False
    if text[at] in "$<{(`":
        return True
    val = text[at:end]
    if "/" in val:
        main, _, proto = val.partition("/")
        if not proto or any(ch not in _LOWER for ch in proto):
            return False
    else:
        main = val
    parts = main.split(":")
    if len(parts) == 3:
        host, p1, p2 = parts
        if not host or any(ch not in _HOST_CHARS for ch in host):
            return False
    elif len(parts) == 2:
        p1, p2 = parts
    else:
        return False
    return (
        bool(p1)
        and bool(p2)
        and all(ch in _PORT_CHARS for ch in p1)
        and all(ch in _PORT_CHARS for ch in p2)
    )


def _find_name(text: str, start: int, stop: int) -> tuple[int, int, bool] | None:
    """Next ``(start, end, is_curl)`` program name in ``text[start:stop]`` in O(N) time."""
    pos = start
    while pos < stop:
        match = _HINT.search(text, pos, stop)
        if match is None:
            return None
        best = match.start()
        best_hint = match.group(0)
        left_ok = (
            best == 0
            or text[best - 1] not in _BEFORE_NAME_BAD
            or (best >= 2 and text[best - 2] == "\\" and text[best - 1] in "nrt")
        )
        if not left_ok:
            pos = best + len(best_hint)
            continue
        b = best + len(best_hint)
        if best_hint == "mysql":
            while b < stop and text[b] in _LOWER_UNDERSCORE:
                b += 1
        elif best_hint == "mariadb":
            while b + 1 < stop and text[b] == "-" and text[b + 1] in _LOWER:
                b += 2
                while b < stop and text[b] in _LOWER:
                    b += 1
        if b + 4 <= stop and text.startswith(".exe", b, stop):
            b += 4
        if b == stop or text[b] not in _AFTER_NAME_BAD:
            return best, b, best_hint == "curl"
        # Every char in text[best:b] is in _BEFORE_NAME_BAD and none is '\\', so no
        # interior index in (best, b) can satisfy left_ok.
        pos = b
    return None


def _word_end(text: str, at: int, stop: int, line: _Line) -> int:
    """Where the word at *at* ends."""
    start, plain = at, False
    while at < stop:
        if _match_next_string(text, at, stop) is not None:
            return at
        # After a letter a quote is the end of what the command stands in, but not in
        # `-p"X"`, `--user="ana:X"` or `ana:"X"`.
        glued = plain and text[at - 1] not in ":=" and text[start:at] not in ("-p", "-u", "-U")
        cmd = _COMMAND.match(text, at, stop) if not (glued and text[at] == "`") else None
        piece_end = cmd.end() if cmd is not None else None
        if piece_end is None:
            piece_end = _match_named(text, at, stop) if glued else _match_quoted(text, at, stop)
        if piece_end is not None:
            line.inner.append((at + 1, piece_end))
            plain = False
            at = piece_end
        elif (plain_match := _PLAIN.match(text, at, stop)) is not None:
            plain = True
            at = plain_match.end()
        elif (opened := _match_opened(text, at, stop)) is not None and (
            not glued or text[at] == "$"
        ):
            line.quote = opened
            return stop
        else:
            return at
    return at


def _read(text: str, name_start: int, name_end: int, is_curl: bool, stop: int) -> _Line:
    line = _Line(text[name_start:name_end], name_start)
    at = name_end
    if (quote_end := _match_quote(text, at, stop)) is not None and _BLANKS.match(
        text, quote_end, stop
    ):
        at = quote_end  # "C:\tools\curl.exe" -u …
    flag = False
    while at < stop:
        quoted: str | None = None
        if (blank := _BLANKS.match(text, at, stop)) is not None:
            start = at = blank.end()
        elif (nxt := _match_next_string(text, at, stop)) is not None:
            start = at = nxt[0]
            quoted = nxt[1]
        else:
            return _ended(text, at, stop, line)
        if quoted is not None:
            close = _find_close_quote(text, at, stop, quoted)
            at = close if close is not None else stop
        else:
            at = _word_end(text, at, stop, line)
            if at == start and at < stop:
                return _ended(text, at, stop, line)
        line.words.append((start, at))
        flag = _take_value(text, line, is_curl, flag)
    return _ended(text, stop, stop, line)


def _ended(text: str, at: int, stop: int, line: _Line) -> _Line:
    """*line*, which nothing goes on with at *at*, unless a stream's next piece may."""
    if stop < len(text) or (at < stop and not _is_unfinished(text, at)):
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
        opened_end = _match_quote(text, start, end)
        at = opened_end if opened_end is not None else start
        at = at + 2 if text.startswith("-p", at) else end
    if (line_end := text.find("\n", at, end)) != -1:  # a quote that nothing closed
        end = line_end
    if (opened_end := _match_quote(text, at, end)) is not None:
        at = opened_end
    while at < end and text[end - 1] in "\"'":
        end -= 1
        while at < end and text[end - 1] == "\\":
            end -= 1
    if at < end and not _is_no_value(text, at, end):
        line.values.append((at, end))
    return False


def _lines(text: str, start: int = 0, stop: int | None = None) -> Iterator[_Line]:
    stop = len(text) if stop is None else stop
    while (found := _find_name(text, start, stop)) is not None:
        name_start, name_end, is_curl = found
        line = _read(text, name_start, name_end, is_curl, stop)
        yield line
        start = max(name_end, stop if line.end is None else line.end)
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
