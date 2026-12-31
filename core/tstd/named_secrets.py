"""A password that only its name gives away, taken out of what is read outside the chat (TD-5612).

``redact_secrets`` knows a key by its shape. "--password correcthorse" and "API_KEY=hunter2" have
none: the name beside it says what it is. The agent must read such text whole, also a manual with
"password: ..." in it, and the chat, the approval card and the list show a call as it will run.
So this is a step of its own, for what somebody gets outside the chat or at a glance: an alert, a
notice, a mail, a message to a channel, the card at the end.

It knows a flag with its value, ``NAME=value``, ``KEY=value`` and a field of JSON, each by the
words of its name (:func:`names_secret`): ``NODE_ENV=production`` stays. So does a value that only
says where the secret is, as ``$API_KEY`` does.

The window's notices do the same (``ui/src/lib/named-secrets.ts``). Both are tested with
``tests/fixtures/named_secrets.json``.
"""

from __future__ import annotations

from collections.abc import Iterator

from .late import late_re as re
from .logging import REDACTED

_PAIR = re.compile(
    # "password": and \"password\": and 'password':
    r"(?<!\\)(?P<slash>\\*)(?P<quote>[\"'])(?P<field>[A-Za-z0-9_ .-]{1,80})(?P=slash)(?P=quote)"
    r"\s*:\s*"
    # API_KEY=, --api-key=, user[password]= and api_key = "...
    r"|(?<![A-Za-z0-9_.-])(?P<set>[A-Za-z0-9_.-]+)\]?(?:=(?!=)|[ \t]=[ \t](?=[\"']))"
    # --password and -Password, with the value behind it
    r"|(?<![A-Za-z0-9_-])--?(?P<flag>[A-Za-z][A-Za-z0-9_-]*)(?:\s|\\\n)+"
)
_NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
#: Also at the end of a word: PGPASSWORD, authtoken.
_SECRET = ("password", "passwd", "secret", "token", "apikey")
#: Such a flag has no value: what stands behind it is something else.
_NO_VALUE = re.compile(r"^no-|-stdin$")
#: It says where the secret is, or that there is none.
_NO_SECRET = re.compile(
    r"\"?\$(?:env:)?(?:[A-Z_][A-Z0-9_]*|\{[A-Z_][A-Z0-9_]*\})\"?|\"?\$(?:\(.*)?|%[A-Z_][A-Z0-9_]*%"
    r"|true|false|null|None",
    re.DOTALL,
)
_SCALAR = re.compile(r"(?![{\[](?!REDACTED))[^\s,}\"']*")


def name_words(name: str) -> list[str]:
    """The words of a name such as ``API_KEY``, ``--api-key`` or ``apiKey``, in small letters."""
    return [word.lower() for word in _NAME_WORDS.findall(name)]


def names_secret(name: str) -> bool:
    """Whether what has this *name* is a password, a secret, a token or a key."""
    return any(word == "key" or word.endswith(_SECRET) for word in name_words(name))


def secret_spans(text: str) -> Iterator[tuple[int, int, int]]:
    """Yield ``(match_start, value_start, value_end)`` for each named secret in *text*."""
    quotes = _Quotes(text)
    at = 0
    while found := _PAIR.search(text, at):
        at = found.end()
        name = found["field"] or found["set"] or found["flag"]
        if not names_secret(name):
            continue
        if found["field"]:
            end = _field_end(text, at, len(found["slash"]))
        elif found["flag"] and (text[at : at + 1] == "-" or _NO_VALUE.search(name)):
            continue
        else:
            end = _word_end(text, at, quotes.open_at(found.start()))
        if end == at or _NO_SECRET.fullmatch(text, at, end):
            continue
        yield found.start(), at, end
        at = end


def without_named_secrets(text: str) -> str:
    """*text* with [REDACTED] for each value whose name says that it is a secret."""
    out: list[str] = []
    done = 0
    for _, start, end in secret_spans(text):
        out += [text[done:start], REDACTED]
        done = end
    return "".join([*out, text[done:]])


class _Quotes:
    """Which quotation mark is open at a place of a text, read from left to right once."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._at = 0
        self._open = ""

    def open_at(self, end: int) -> str:
        text = self._text
        while self._at < end:
            char = text[self._at]
            if char == "\\" and self._open != "'":
                self._at += 2
                continue
            if char == "\n":  # an apostrophe further up opens nothing here
                self._open = ""
            elif self._open:
                self._open = "" if char == self._open else self._open
            elif char == '"' or (char == "'" and not self._in_word()):
                self._open = char
            self._at += 1
        return self._open

    def _in_word(self) -> bool:
        """Whether it is an apostrophe, as in "can't", and opens nothing."""
        before, after = self._text[: self._at][-1:], self._text[self._at + 1 : self._at + 2]
        return before.isalpha() and after.isalpha()


def _field_end(text: str, at: int, slashes: int) -> int:
    """Where the value of a JSON field ends whose quotation marks have *slashes* before them."""
    mark = text[at + slashes : at + slashes + 1]
    if mark not in ('"', "'") or text[at : at + slashes].strip("\\"):
        scalar = _SCALAR.match(text, at)
        return scalar.end() if scalar else at
    place = text.find(mark, at + slashes + 1)
    while place >= 0:
        before = place
        while text[before - 1] == "\\":
            before -= 1
        more = place - before - slashes
        if more >= 0 and more % (2 * (slashes + 1)) == 0:
            return place + 1
        place = text.find(mark, place + 1)
    return len(text)  # it was cut


def _word_end(text: str, at: int, outer: str) -> int:
    """Where the word of a command ends that begins at *at*, inside the quotation mark *outer*."""
    if outer and text[at : at + 1] == outer and text[at + 1 : at + 2].isalnum():
        outer = ""
    kept = at + 1  # one letter, or as far as the last quotation mark
    while at < len(text):
        char = text[at]
        if char.isspace() or char in ";&|<>()`" or char == outer:
            break
        if char == "\\":
            if outer and text[at + 1 : at + 2] == outer:  # \"correct horse\" inside "..."
                end = text.find(f"\\{outer}", at + 2)
                at = kept = len(text) if end < 0 else end + 2
            else:
                at += 2
        elif char in "\"'":
            at = kept = _quote_end(text, at)
        else:
            at += 1
    at = min(at, len(text))
    # The end of a sentence is none of it.
    while at > kept and text[at - 1] in ".,?" and text[at : at + 1] in _BLANK:
        at -= 1
    return at


_BLANK = ("", " ", "\n", "\t")


def _quote_end(text: str, at: int) -> int:
    """Behind the quotation mark that closes the one at *at*, or the end of a text that was cut."""
    mark, at = text[at], at + 1
    while at < len(text) and text[at] != mark:
        at += 2 if text[at] == "\\" and mark == '"' else 1
    return min(at + 1, len(text))
