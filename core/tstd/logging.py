"""Structured JSON logging with secrets redaction.

Logs are written as newline-delimited JSON objects to a rotating file.
A logging filter redacts known credential patterns before anything is written.
"""

from __future__ import annotations

import bisect
import contextlib
import json
import logging
import logging.handlers
import os
import re
import string
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import cached_property
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .program_secrets import open_command, open_program_value, program_secret_spans

# Rotating daemon log. ``--data-dir`` relocates this with the rest of that
# tree (TD-4842); the default data dir keeps today's platform path.
LOG_FILE_NAME = "tstd.log"
# The daemon's stderr, written there by whoever starts it: the host
# (shell/src/daemon/log_files.rs) or ``tst`` (cli_start.py).
STDERR_LOG_NAME = "tstd.stderr.log"

#: What each secret-shaped match becomes in every output path.
REDACTED = "[REDACTED]"

# A run after "sk-" that reads as words, not a key (TD-5160): segments
# split by "-" or "_", each a short lowercase or Title-case word with up
# to four digits after it ("v2", "api03"), a version/dimension tag
# ("v2beta", "v3dev", "1080p"), a short acronym ("API"), or a short number
# ("2026"), up to the end of the run. A key's random part has a long
# segment or mixed case inside one, so it never fits.
_SK_WORD = (
    r"(?:[A-Z]?[a-z]{1,24}[0-9]{0,4}"
    r"|[a-z]{1,8}[0-9]{1,4}[a-z]{1,12}"
    r"|[0-9]{1,6}[a-z]{1,4}"
    r"|[A-Z]{1,4}[0-9]{0,4}"
    r"|[0-9]{1,8})"
)
_SK_WORDS = rf"{_SK_WORD}(?:[-_]+{_SK_WORD})*[-_]*(?![a-zA-Z0-9_-])"
# Standalone lowercase hyphenated identifiers (CSS classes like
# "sk-layout-container-primary") with at least two short plain-letter words
# after "sk-" and no digits, uppercase, or underscores.
_SK_CSS_WORD = r"[a-z]{1,16}"
_SK_CSS_WORDS = rf"{_SK_CSS_WORD}(?:-{_SK_CSS_WORD})+(?![a-zA-Z0-9_-])"
_SK_WORD_RE = re.compile(_SK_WORD)
_SK_RUN = re.compile(r"[a-zA-Z0-9_-]*")
_SK_SEPARATORS = re.compile(r"[-_]+")


class _SkFound:
    """One sk- key found by _SkKeys, shaped like the regex's re.Match.

    The regex had one group, the whole key, so group 0 and group 1 are the same.
    """

    __slots__ = ("_span", "_text")

    def __init__(self, text: str, span: tuple[int, int]) -> None:
        self._text = text
        self._span = span

    def span(self, group: int = 0) -> tuple[int, int]:
        _sk_group(group)
        return self._span

    def start(self, group: int = 0) -> int:
        return self.span(group)[0]

    def end(self, group: int = 0) -> int:
        return self.span(group)[1]

    def group(self, group: int = 0) -> str:
        start, end = self.span(group)
        return self._text[start:end]

    def __getitem__(self, group: int) -> str:
        return self.group(group)


def _sk_group(group: int) -> None:
    if group not in (0, 1):
        raise IndexError("no such group")


class _SkKeys:
    """The sk- key pattern, found in one pass (TD-5449).

    It finds exactly what this regex finds::

        (?:(?<![a-z])|(?!sk-{_SK_WORDS}))sk-[a-zA-Z0-9][a-zA-Z0-9_-]{15,}

    The regex tried its _SK_WORDS lookahead at every "sk-" after a lowercase
    letter, and the lookahead reads to the end of the run, so a run of n
    "xsk-" took n²/2 steps: about 3 s for 32 KB, 149 s for a feed read. Here
    a run is read once. The text after "sk-" starts a segment of its run
    (split by "-" and "_"), so "the rest of the run reads as words" is "every
    segment from here to the run's end is a word": it starts after the run's
    last segment that isn't a word, found in one pass.
    """

    pattern = (
        rf"((?!sk-{_SK_CSS_WORDS})(?:(?<![a-z])|(?!sk-{_SK_WORDS}))"
        r"sk-[a-zA-Z0-9][a-zA-Z0-9_-]{15,})"
    )

    def _spans(self, text: str) -> list[tuple[int, int]]:
        spans: list[tuple[int, int]] = []
        pos = 0
        run_from = run_end = -1
        last_non_word: int | None = None  # of the current run, read when first needed
        css_bounds: tuple[int, int] | None = None
        while (at := text.find("sk-", pos)) >= 0:
            body = at + 3
            if body >= len(text) or not (text[body].isascii() and text[body].isalnum()):
                pos = at + 1
                continue
            if not run_from <= body < run_end:  # a new run: every later body in it ends there too
                run_from, run_end = body, _SK_RUN.match(text, body).end()  # type: ignore[union-attr]
                last_non_word = None
                css_bounds = None
            if run_end - body < 16:
                pos = at + 1
                continue
            if css_bounds is None:
                css_bounds = _sk_css_bounds(text, run_from, run_end)
            last_non_css, last_hyphen = css_bounds
            if body > last_non_css and body < last_hyphen:
                pos = at + 1
                continue
            if at > 0 and "a" <= text[at - 1] <= "z":
                if last_non_word is None:
                    last_non_word = _sk_last_non_word(text, run_from, run_end)
                if body > last_non_word:  # every segment from here is a word
                    pos = at + 1
                    continue
            spans.append((at, run_end))
            pos = run_end
        return spans

    def finditer(self, text: str) -> Iterator[_SkFound]:
        return iter([_SkFound(text, span) for span in self._spans(text)])

    def search(self, text: str) -> _SkFound | None:
        return next(self.finditer(text), None)

    def sub(self, repl: str | Callable[[_SkFound], str], text: str, count: int = 0) -> str:
        """As re.sub: *repl* is a string or a function of the match.

        A string is put in as written; a regex template ("\\1", "\\g<0>") is
        refused rather than put in literally.
        """
        if isinstance(repl, str) and "\\" in repl:
            raise ValueError("_SkKeys.sub takes no regex template")
        parts: list[str] = []
        last = 0
        for n, found in enumerate(self.finditer(text)):
            if count and n >= count:
                break
            start, end = found.span()
            parts += [text[last:start], repl if isinstance(repl, str) else repl(found)]
            last = end
        if not parts:
            return text
        parts.append(text[last:])
        return "".join(parts)


def _sk_last_non_word(text: str, start: int, end: int) -> int:
    """Where the last segment of text[start:end] that isn't a word starts; -1 if none.

    Every segment after it is a word, so the text from a segment start reads
    as words exactly when it starts after this one. One number per run, so
    the memory doesn't grow with the run (TD-5449 review).
    """
    last = -1
    at = start
    for sep in _SK_SEPARATORS.finditer(text, start, end):
        if sep.start() > at and _SK_WORD_RE.fullmatch(text, at, sep.start()) is None:
            last = at
        at = sep.end()
    if at < end and _SK_WORD_RE.fullmatch(text, at, end) is None:
        last = at
    return last


def _sk_css_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """``(last_bad, last_hyphen)`` for ``_SK_CSS_WORDS`` over ``text[start:end]`` in O(n).

    A segment-aligned suffix ``text[body:end]`` matches ``[a-z]{1,16}(?:-[a-z]{1,16})+``
    iff ``body > last_bad`` and ``body < last_hyphen``.
    """
    if start >= end or text[end - 1] == "-":
        return (end, -1)
    last_bad = -1
    last_hyphen = -1
    at = start
    while at < end:
        nxt = text.find("-", at, end)
        seg_end = end if nxt < 0 else nxt
        seg = text[at:seg_end]
        if not (1 <= len(seg) <= 16 and seg.isascii() and seg.isalpha() and seg.islower()):
            last_bad = at
        if nxt < 0:
            break
        last_hyphen = nxt
        at = nxt + 1
    return (last_bad, last_hyphen)


# TD-5447: a private key's body when the block has no END line (a key cut
# short by an output limit, or pasted without it). Its lines are split by any
# line break, real or written as an escape at any depth: "\n" in a JSON or
# .env value or a Python repr, "\\n" in JSON inside JSON, "\u000a", "\012",
# "%0A", "&#10;", "<br>", or one JSON string per line ("…", "…"). Around a
# break there may be spaces, quotes, commas, "+", a shell's "\", ANSI colours
# or zero-width characters, and in front of a line a comment or quote mark, a
# diff's "-"/"+", or a tool's line number ("12 | ", "2:", "key.pem:2:"). A
# key character may itself be escaped ("\/", "%2F", "&#x2F;").
# The first line must read as key text: a DER or OpenSSH key's start, or a
# digit, "+" or "/" in it, and no "=", ":", "(" or ".name" after it. So prose
# after a BEGIN line ("Paste your key here") and code after one
# (HEADER = "…"\nkey_bytes = b64decode(body)) stay. Once a key line is seen,
# every key-character line after it goes too. A key on one line with spaces
# for its newlines goes run by run the same way.
# A literal start, so the search skips ahead to "-----" (an any-case group
# here would make every "-" a place to try). The spaces in the line may be
# URL- or JSON-encoded ("BEGIN%20PRIVATE%20KEY", "BEGIN+PRIVATE+KEY"), and
# there may be more than one ("BEGIN RSA  PRIVATE KEY", as main allowed).
_PEM_SP = r"(?: |%20|\+|\\+u0020)+"
# In any case ("-----Begin RSA Private Key-----", TD-5451), and with spaces
# before the closing dashes ("…PRIVATE KEY  -----").
_PEM_BEGIN = (
    rf"-----(?i:BEGIN{_PEM_SP}(?:[A-Z0-9]+{_PEM_SP})*?PRIVATE{_PEM_SP}KEY(?:{_PEM_SP}BLOCK)?)"
    rf"(?:{_PEM_SP})?-----"
)
_PEM_END = (
    rf"-----(?i:END{_PEM_SP}(?:[A-Z0-9]+{_PEM_SP})*?PRIVATE{_PEM_SP}KEY(?:{_PEM_SP}BLOCK)?)"
    rf"(?:{_PEM_SP})?-----"
)
_SSH2_BEGIN = r"---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----"
_SSH2_END = r"---- END SSH2 ENCRYPTED PRIVATE KEY ----"
_PEM_NEXT_BEGIN = rf"(?:-----(?i:BEGIN){_PEM_SP}|---- BEGIN )"
_PEM_BREAKS = r"\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
_PEM_VBREAK = rf"[{_PEM_BREAKS}]"
_PEM_HSPACE = rf"[^\S{_PEM_BREAKS}]"
# What follows the backslashes of an escaped line break.
_PEM_ESCAPED_BREAK = (
    r"(?:[nrfv]|u(?:000[a-dA-D]|001[c-eC-E]|0085|202[89])|x(?:0[a-dA-D]|85)|0?1[25])"
)
_PEM_BREAK_ENTITY = r"(?:(?:amp;)*+#(?:0*1[03]|[xX]0*[aAdD]);|NewLine;)"
_PEM_QUOTE = r"\\*[\"'`]"
# An HTML line: <br>, or a block or cell tag (<p>, </div>, <td class="x">).
_PEM_TAG = r"<(?:br\s*/?|/?(?:p|div|li|line|tr|td|pre|code|span)(?![A-Za-z0-9])[^<>]{0,64})>"
_PEM_NEWLINE = (
    rf"(?:\r\n|{_PEM_VBREAK}|\\+r\\+n|`r`n|`[nr]|\\+{_PEM_ESCAPED_BREAK}|%0[dD]%0[aA]|%0[aAdD]|&{_PEM_BREAK_ENTITY}"
    rf"|{_PEM_TAG}|\\+N\{{(?:LINE FEED|LF|NEW LINE|CARRIAGE RETURN|CR)\}}"
    # SQL: '…' || chr(10) || '…'
    rf"|{_PEM_QUOTE}{_PEM_HSPACE}*+\|\|{_PEM_HSPACE}*+(?i:chr|char)\(1[03]\)"
    rf"{_PEM_HSPACE}*+\|\|{_PEM_HSPACE}*+{_PEM_QUOTE})"
)
_PEM_ANSI = r"(?:\x1b|\\+u001[bB]|\\+x1[bB]|\\+e)\[[0-9;]*m"
_PEM_DECOR = (
    rf"(?:{_PEM_HSPACE}|\\+t|\\+u00(?:[aA]0|09)|{_PEM_ANSI}|[,+|$]"
    r"|[\u200b-\u200d\u2060\ufeff]|\\+u(?:200[b-dB-D]|2060|[fF][eE][fF][fF])|\\++(?=\r?\n))"
)
# A line's prefix: a log line's time and source (syslog, journalctl, an ISO
# time, "[INFO]"), a line number (cat -n, less -N, grep, bat), a comment, quote
# or diff mark, or the Python prompt. Several may stack ("> > ").
# A key line as a log line holds it (TD-5451). Its run of key text (base64
# or base64url) has an upper-case letter, a lower-case one and a digit, "+",
# "/", "_" or "-", and reads as random: a whole line has 48 characters or more,
# three digits or more (about 7 in a random 48), and changes between lower
# case and upper case or digits at least 12 times (about 21 in a random 48; a
# path or a hash 2 to 8, a CamelCase name of six words or more 12 or more,
# but with fewer digits). The
# line ends with it; or with a closing quote and the rest of the line's
# fields (logfmt's msg="…" caller=…, a JSON line's "…", "level": 30}), up to
# 256 characters with no backslash. A key's shorter last line counts only
# right after a whole one (_PEM_SEP).
_PEM_LINE_END = rf"(?:\r?\n|[{_PEM_BREAKS}]|\\+[nr]|\Z)"
# Key text: base64 or base64url, with "=" only as padding at its end.
_PEM_LOGGED = r"A-Za-z0-9+/_-"
_PEM_LOGGED_MIXED = r"(?=[a-z0-9+/_-]*+[A-Z])(?=[A-Z0-9+/_-]*+[a-z])(?=[A-Za-z]*+[0-9+/_-])"
_PEM_LOGGED_TAIL = (
    rf"={{0,3}}(?:[ \t]*+|\\*+[\"'`](?:[^{_PEM_BREAKS}\\]|\\++[\"']){{0,256}}?){_PEM_LINE_END}"
)
_PEM_LOGGED_LINE = (
    rf"(?=[{_PEM_LOGGED}]{{48}}){_PEM_LOGGED_MIXED}"
    # each step atomic: the next switch, found once (no subsets of them tried)
    rf"(?=(?:(?>[{_PEM_LOGGED}]*?(?=[a-z][A-Z0-9]|[A-Z0-9][a-z]))[{_PEM_LOGGED}]){{12}})"
    # not a long name: fewer than three digits and three CamelCase words in a
    # row ("…MembersWithRolesV2"); a random line is both about 1 in 37,000
    r"(?!(?=[A-Za-z+/_-]*+(?:[0-9][A-Za-z+/_-]*+){0,2}(?![0-9]))"
    r"(?>[A-Za-z0-9+/_-]*?(?:[A-Z][a-z]{2,}){3}))"
    rf"[{_PEM_LOGGED}]++{_PEM_LOGGED_TAIL}"
)
_PEM_LOGGED_LAST = (
    rf"(?=[{_PEM_LOGGED}]{{16}}){_PEM_LOGGED_MIXED}[{_PEM_LOGGED}]++{_PEM_LOGGED_TAIL}"
)


def _pem_any_prefix(line: str) -> str:
    """Any other line prefix, before a logged key line: a logger's own
    ("INFO:root:", "2026/12/03 10:00:00 ", "[main] INFO  c.e.App - ",
    "web.1    | ", "E   ", 'level=info msg="', '{"level": 30, "msg": "'), up to
    256 characters with no backslash, ending in a space, ":", "|", "]", ">" or
    "=", and the line's opening quote if it has one. Never indentation alone
    before a quote, which a source string's rule reads (_PEM_NEXT_STRING)."""
    return (
        rf"(?![ \t]*+\\*+[\"'`])(?:[^{_PEM_BREAKS}\\`]|\\++[\"']){{1,256}}?(?<=[ \t:|\]>=])"
        rf"(?:\\*+[\"'`])?(?={line})"
    )


_PEM_ANY_PREFIX = _pem_any_prefix(_PEM_LOGGED_LINE)
_PEM_ANY_PREFIX_LAST = _pem_any_prefix(_PEM_LOGGED_LAST)
_PEM_KNOWN_PREFIX = (
    r"(?:[A-Z][a-z]{2}[ \t]++\d{1,2}[ \t]++\d\d:\d\d:\d\d[ \t]++[^\s:]++[ \t]++[^\s:]++:"
    r"|\d{4}-\d\d-\d\d[T ][\d:.,]++(?:Z|[-+]\d\d:?\d\d)?"
    r"(?:[ \t]++(?:stdout|stderr)[ \t]++[FP])?"  # a container log line
    rf"|\[[^\]{_PEM_BREAKS}]{{1,64}}\]"
    r"|(?:[\w./-]+?[:_-])?\d{1,7}"
    r"(?:\t|\\+t|→|\\+u2192|[ \t]*+(?:│|\\+u2502|\||-(?!-))|:|\.(?=[ \t])|[ \t]++)"
    # a level, and a logger's name after it ("… INFO app: ", Python's padded
    # "INFO     app: ")
    r"|(?:TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)(?![A-Za-z0-9]):?"
    r"(?:[ \t]++[a-z_][\w.]{0,63}:(?=[ \t]))?"
    r"|[^\s\"'`]{1,32}\t"  # a column before a tab
    r"|//+|#+|>+|<+(?=[ \t])|;+|%++(?!0[aAdD])|\*+|\|+|--?(?!-)|\.\.\."
)
_PEM_PREFIX = rf"{_PEM_KNOWN_PREFIX}|{_PEM_ANY_PREFIX})"
_PEM_PREFIX_LAST = rf"{_PEM_KNOWN_PREFIX}|{_PEM_ANY_PREFIX_LAST})"
# The rest of a line, to its line break, real or escaped; read once.
_PEM_REST_OF_LINE = (
    rf"(?:[^\\%&<{_PEM_BREAKS}]++|\\++(?!{_PEM_ESCAPED_BREAK})|%(?!0[aAdD])"
    rf"|&(?!{_PEM_BREAK_ENTITY})|(?!{_PEM_TAG})<)*+"
)


# A string ends and the next one starts: one per line in source code
# ('"…\n" +' then '"…'), or one after another on one line ('"…", "…"'). A
# quote is crossed only so: a closing quote alone ends the key, and so does a
# run of quotes ('"""').
def _pem_next_string(prefix: str) -> str:
    return (
        rf"{_PEM_QUOTE}{_PEM_DECOR}*+(?:\.{_PEM_DECOR}*+)?"  # PHP joins strings with "."
        rf"(?:(?:#|//){_PEM_REST_OF_LINE})?"  # a comment after it
        rf"(?:{_PEM_NEWLINE}{_PEM_DECOR}*+(?:{prefix}{_PEM_DECOR}*+)*+)*+{_PEM_QUOTE}(?![\"'`])"
        # not a JSON object's key ('"…", "level": 30}'): a key line never is one
        r"(?![^\"'`\n]{0,64}?\\*[\"'`][ \t]*+:)"
    )


def _pem_sep(prefix: str, any_prefix: str) -> str:
    next_string = _pem_next_string(prefix)
    return (
        rf"(?:(?:{next_string}|{_PEM_DECOR}*+{_PEM_NEWLINE}"
        # A logged line's closing quote and its other fields, before a next
        # logged line.
        rf"|\\*+[\"'`](?:[^{_PEM_BREAKS}\\]|\\++[\"']){{0,256}}?{_PEM_NEWLINE}"
        rf"(?={_PEM_DECOR}*+{any_prefix}))"
        rf"(?:{_PEM_DECOR}*+{prefix})*+{_PEM_DECOR}*+"
        rf"(?:{next_string}(?:{_PEM_DECOR}*+{prefix})*+{_PEM_DECOR}*+)?)++"
    )


_PEM_NEXT_STRING = _pem_next_string(_PEM_PREFIX)
# Right after a whole key line (48 characters or more of key text), a logged
# line may be the key's shorter last one.
_PEM_SEP = (
    rf"(?:(?<=[={_PEM_LOGGED}]{{48}}){_pem_sep(_PEM_PREFIX_LAST, _PEM_ANY_PREFIX_LAST)}"
    rf"|{_pem_sep(_PEM_PREFIX, _PEM_ANY_PREFIX)})"
)
_PEM_CHARS = r"A-Za-z0-9+/=_-"
# One key character, plain or escaped ("\\/", "\\u002b", "%2F", "&#x2F;", "&sol;").
_PEM_ONE_CHAR = (
    rf"(?:[{_PEM_CHARS}]|\\+/|\\+u00(?:2[bBfF]|3[dD])|%2[bBfF]|%3[dD]"
    r"|&#(?:[xX]0*2[bBfF]|[xX]0*3[dD]|0*4[37]|0*61);|&(?:sol|plus|equals);)"
)
_PEM_CHAR = rf"(?:[{_PEM_CHARS}]++|{_PEM_ONE_CHAR})"
_PEM_RUN = rf"(?!--){_PEM_CHAR}++"
_PEM_LONG = rf"(?=[{_PEM_CHARS}]{{40}}){_PEM_RUN}"
# Key text: a DER key's start, OpenSSH's, or a digit, "+" or "/" in the run.
_PEM_KEYISH = (
    rf"(?=M[IHC]|b3Blbn|[A-Za-z_-]*+(?:[0-9+/]|\\+/|\\+u00|%2|&))"
    rf"(?={_PEM_ONE_CHAR}{{8}}){_PEM_RUN}"
)
# What makes a run code, not a key line: an assignment, a dict key, a call,
# an attribute.
_PEM_CODE_NEXT = rf"(?:\.(?=[A-Za-z_])|\(|{_PEM_HSPACE}*+{_PEM_QUOTE}?{_PEM_HSPACE}*+[=:])"
# A first key line is not followed by words on the same line
# ("sha256sum key.pem", "base64encoded body here"), only by more key text,
# a line break, a cut or a string's end.
_PEM_LINE_ENDS = rf"(?!{_PEM_HSPACE}++(?!{_PEM_KEYISH})[A-Za-z_])"
# A DER or OpenSSH key's start ("MIIEvQ…", not "MIN_KEY_LEN") is a key line
# whatever follows; any other first line must not read as code or run on into
# words.
_PEM_FIRST = (
    rf"(?:(?=M[IHC][A-Z0-9+/]*+[a-z0-9]|b3Blbn)(?={_PEM_ONE_CHAR}{{8}}){_PEM_RUN}"
    rf"(?!{_PEM_CODE_NEXT})|{_PEM_KEYISH}(?!{_PEM_CODE_NEXT}){_PEM_LINE_ENDS})"
)
# A later line that is one plain word ("hello", "Then", "return") is not key
# text: a key line's random letters never read as one.
_PEM_NOT_A_WORD = rf"(?!(?:[A-Z]?[a-z]++|[A-Z]{{1,7}})(?!{_PEM_ONE_CHAR}))"
# An old-style key's or an armored block's header line, read to its line break.
_PEM_INFO = rf"(?:Proc-Type|DEK-Info|Version|Comment|Charset|Hash|Subject):{_PEM_REST_OF_LINE}"
_PEM_CUT = r"(?=\Z|[\"'…\]}]|\\+u2026)"
_PEM_BODY_CUT_SHORT = (
    rf"(?:(?:{_PEM_SEP}(?:{_PEM_INFO}|{_PEM_FIRST})|{_PEM_HSPACE}*+{_PEM_FIRST})"
    rf"(?:{_PEM_SEP}(?:{_PEM_INFO}|{_PEM_NOT_A_WORD}{_PEM_RUN}(?!{_PEM_CODE_NEXT}))"
    rf"|{_PEM_HSPACE}++(?:{_PEM_LONG}|{_PEM_KEYISH}|{_PEM_RUN}{_PEM_CUT}"
    # a one-line key cut mid-run, then a line break, a cut, an escaped quote or
    # a note ("(truncated)"): the last run, unless a word
    rf"|{_PEM_NOT_A_WORD}{_PEM_RUN}"
    rf"(?={_PEM_HSPACE}*+(?:{_PEM_NEWLINE}|\(|\\+[\"']|{_PEM_CUT}))))*+)?"
)


class _KeyBlock:
    """The pattern of a private key's block, compiled when a text has one (TD-5572).

    *body* describes every way a key's lines are written and takes longer to
    compile than the rest of the engine's patterns together. Nothing matches
    without the BEGIN line that *begin* finds, so a text without that line is
    read with the small pattern alone.
    """

    def __init__(self, begin: str, body: str) -> None:
        self.pattern = begin + body
        self._begin = re.compile(begin)

    @cached_property
    def _whole(self) -> re.Pattern[str]:
        return re.compile(self.pattern)

    def finditer(self, text: str) -> Iterator[re.Match[str]]:
        return self._whole.finditer(text) if self._begin.search(text) else iter(())

    def search(self, text: str) -> re.Match[str] | None:
        return self._whole.search(text) if self._begin.search(text) else None

    def sub(self, repl: str | Callable[[re.Match[str]], str], text: str) -> str:
        return self._whole.sub(repl, text) if self._begin.search(text) else text


# Patterns that must be redacted in log output (from tst-cua policy.py).
SECRET_PATTERNS: list[re.Pattern[str] | _SkKeys | _KeyBlock] = [
    # SECUX-02: the whole PEM block, body and END line too. A block cut
    # short (no END line) loses its body: every line after the BEGIN line
    # that reads as key text (TD-5447, see _PEM_BODY_CUT_SHORT). The search
    # for the END line stops at the next BEGIN line, so a text with many
    # BEGIN lines and no END line is read once, not once per BEGIN line.
    # Before the sk- keys: one that a BEGIN line follows at once took its dashes
    # and "BEGIN" along, and the private key was no longer seen (TD-5606).
    _KeyBlock(
        _PEM_BEGIN, rf"(?:(?:(?!{_PEM_NEXT_BEGIN})[\s\S])*?{_PEM_END}|{_PEM_BODY_CUT_SHORT})"
    ),
    _KeyBlock(
        _SSH2_BEGIN, rf"(?:(?:(?!{_PEM_NEXT_BEGIN})[\s\S])*?{_SSH2_END}|{_PEM_BODY_CUT_SHORT})"
    ),
    # OpenAI / OpenRouter / Anthropic key. Dashed forms (sk-or-v1-…,
    # sk-proj-…, sk-ant-…) are the shapes the shipped presets actually
    # hold. Straight after a lowercase letter (TD-5160) a match is let go
    # only when the run after "sk-" reads as words (_SK_WORDS): that is
    # "task-tool-availability" or "tst-desk-gap-audit-2026-10-14". A key
    # glued to a letter is still caught, as after an ANSI colour code
    # ("\x1b[31msk-…"), a JSON escape ("\u003esk-…") or "\nsk-…", because a
    # key's random part never reads as words. The UI belt in
    # ui/src/lib/redact.ts uses the same sk- rule (TD-5161): it also cleans
    # OS notification banners, which a person reads.
    # Found in one pass by _SkKeys: the same regex is quadratic on "xsk-" runs (TD-5449).
    _SkKeys(),
    re.compile(r"(github_pat_[a-zA-Z0-9_]{36,})"),  # GitHub fine-grained PAT
    re.compile(r"(ghp_[a-zA-Z0-9]{36,})"),  # GitHub classic PAT
    re.compile(r"(ghu_[A-Za-z0-9_]{20,})"),  # GitHub user-to-server token
    re.compile(r"(ghr_[A-Za-z0-9_]{20,})"),  # GitHub refresh token
    re.compile(r"(gho_[A-Za-z0-9_]{20,})"),  # GitHub OAuth token
    re.compile(r"(ghs_[A-Za-z0-9_]{20,})"),  # GitHub server token
    re.compile(r"(AKIA[0-9A-Z]{16})"),  # AWS access key
    re.compile(r"(-----BEGIN\s+(RSA |EC |DSA |OPENSSH )?PRIVATE KEY)"),  # a header alone
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe secret / restricted
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),  # Slack token
    re.compile(r"\bxapp-[0-9]-[A-Za-z0-9-]{10,}"),  # Slack app token
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),  # Google API key
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),  # GitLab personal access token
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),  # Hugging Face token
    # A JSON Web Token: three base64url parts, the first two JSON objects.
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    # The token after "Bearer " in a header (the word stays), skipping obvious
    # documentation placeholders with no digits (e.g. YOUR_API_KEY_HERE, example-token-name).
    re.compile(
        r"(?i)(?<=\bbearer )"
        r"(?!(?:your|example|sample|placeholder|replace|insert)[_-]"
        r"[A-Za-z_-]{4,}(?![A-Za-z0-9._~+/=-]))"
        r"(?!(?-i:[A-Z]{2,}(?:_[A-Z]{2,})+)(?![A-Za-z0-9._~+/=-]))"
        r"[A-Za-z0-9._~+/=-]{12,}"
    ),
]

# SECUX-02: an env-style secret assignment, ``DB_PASSWORD=hunter2`` or
# ``API_TOKEN: "abc…"``. Only the value goes. Names must be in that shape
# (capitals, digits, underscores) so code the agent reads, such as
# ``token = get_token()``, is left alone, and a reference (``$VAR``,
# ``${VAR}``) or a call is never taken for a value.
#
# TD-5454: the name is read once. Written as "[A-Z][A-Z0-9_]*WORD[A-Z0-9_]*",
# a long name with many credential words and no "=" ("TOKEN" 8,000 times,
# 5 s) tried every word in it against every end. The name's characters can't
# be "=", ":" or a space, so a name is always the whole run: a lookahead finds
# a credential word in it after its first letter, and the run is read once.
# It matches exactly what the regex before it did (tests/test_security_suite.py).
_SECRET_NAME_WORDS = r"(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY)"
_SECRET_ASSIGNMENT = re.compile(
    rf"\b(?=[A-Z][A-Z0-9_]*?{_SECRET_NAME_WORDS})"
    r"([A-Z][A-Z0-9_]*+\s*[=:]\s*[\"']?)(?![$({\[<])([^\s\"'(){}\[\],;&]{4,})"
)
# TD-5450: the same, right after an escaped line break or tab ("a\nDB_PASSWORD=…"),
# where "\b" doesn't hold. Found on the text itself, beside main's rules
# (_assignment_spans), so main's rules run exactly as they did.
_ESCAPED_SECRET_ASSIGNMENT = re.compile(r"(?<=\\[nrt])" + _SECRET_ASSIGNMENT.pattern[2:])
# TD-5447: the same names in any case, as in ~/.aws/credentials
# (``aws_secret_access_key = …``) or a lower-case .env. Code the agent reads
# names values the same way (``next_token = pos+1``, ``apiToken: Uint8Array``,
# ``max_tokens=4096``, ``auth_token_ttl=3600s``), and a mask written back into
# a file breaks it. So here the name must end in a credential word
# ("db_password", "apiToken", "password", not "token_ttl" or "tokenizer"),
# quoted or not (a JSON or dict key, TD-5450); "=" or ":" must not start a
# comparison ("=="); and the value must hold a digit, "/", "+" or "=", may not
# run into "(" or "[", and may not read as code (_looks_like_code): a
# comparison, a number, version or hex literal, a word with up to 3 digits
# after it ("secret1"), a snake_case, dotted or type name ("Uint8Array"), or
# arithmetic on names and numbers. A name in code has at most 3 digits in each
# part (TD-5450): "npm_aBc…789", "SG.aBc….uVw…" and "Summer2024" are values.
# A backslash ends a value only as an escape that ends it (\n, \", \\);
# JSON's "\/" stays inside (TD-5450 review: wJalr…\/K7MDENG\/… showed).
_ASSIGNED = r"(?:[^\s\"'`(){}\[\],;&\\]|\\(?![nrt\"'\\]))"
_SECRET_NAME_ENDS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "accesskey",
    "private_key",
    "privatekey",
    "secret_key",
    "secretkey",
    "api-key",  # an HTTP header: X-API-Key (TD-5450)
)
# Longest word first: the search doesn't overlap, so "secret" tried first
# would hide "secret_key" and "secretkey" (re-review of TD-5447).
_SECRET_NAME_END_ANY_CASE = re.compile(
    "|".join(
        "".join(f"[{c.upper()}{c.lower()}]" if c.isalpha() else c for c in word)
        for word in sorted(_SECRET_NAME_ENDS, key=len, reverse=True)
    )
)
# A value may hold a mask a pattern above already made ("AKIA…abc+/="
# becomes "[REDACTED]abc+/="): the value still goes whole, as secret_spans says.
# What stands between a command-line flag and its value besides "=": blanks, with
# the line broken there by a shell's mark for that, or the next string of a list
# (["login", "--password", "X"]), as it is or in JSON (TD-5605).
_FLAG_GAP = (
    r"(?:(?:[ \t]|[\\`^]\r?\n|\\{3,}(?:r\\+)?n)++[\"']?"
    r"|\\*+[\"'][ \t]*+,\s*+\\*+[\"'])"
)
_FLAG_VALUE = re.compile(rf"{_FLAG_GAP}(?![-$({{<])((?:{_ASSIGNED})++)")
# Words that name a secret only as a flag: --pass X, --client-private-key X.
_FLAG_WORDS = ("pass", "access-key", "private-key", "secret-key")
_FLAG_NAME_CHARS = 64  # the most of a flag's name that is read before the word
# A path, or the name of a place where the secret is: --private-key C:\keys\a1.pem,
# -pass file:/run/a1.
_FLAG_PLACE = re.compile(
    r"(?:env|file|fd):.*|(?:~|\.\.?|[A-Za-z]:)?(?:[/\\][A-Za-z0-9._-]+)+[/\\]?"
)
_LONG_HEX = re.compile(r"0[xX][0-9a-fA-F]{32,}")
_FLAG_WORD = re.compile(
    "[-_](?:"
    + "|".join(
        "".join(f"[{c.upper()}{c.lower()}]" if c.isalpha() else c for c in word)
        for word in _FLAG_WORDS
    )
    + ")"
)
# A separator and a key with its "=": ;user=, &id=.
_NEXT_KEY = re.compile(r"[,;&][ \t]*+[A-Za-z_][A-Za-z0-9_.-]*+=")
_ANY_CASE_LEAD = (
    r"\\*+[\"']?\]?[ \t]*+(?:=>|:=|\?=|=(?![=>])|:(?![:=]))"  # =, :, PHP's =>, Go's :=, Make's ?=
    r"[ \t]*+(?:\\++(?=[\"'`]))?"  # an escaped quote's backslashes: {\"k\":\"…
    r"(?:[bBrRuUfF]{1,2}(?=[\"']))?(?:'''|\"\"\"|[\"'`])?"  # b'…', r"…", '''…'''
)
_ANY_CASE_VALUE = re.compile(
    rf"{_ANY_CASE_LEAD}(?!\$|[({{<]|\[(?!REDACTED\]))"
    rf"((?:\[REDACTED\]|{_ASSIGNED})(?:\[REDACTED\]|{_ASSIGNED})*+)"
)
_LOOKS_LIKE_CODE = re.compile(
    r"v?[0-9]++(?:\.[0-9]++)*+(?:[eE][-+]?[0-9]++)?"  # a number or version: 4096, 1e10, v1.2.3
    r"|[~^][0-9]++(?:\.(?:[0-9]++|[xX*]))*+(?:-[0-9A-Za-z.-]++)?"  # a range: ^1.0.0, ^1.0-beta.2
    r"|npm:@?[A-Za-z0-9/._-]++@[~^]?[0-9][0-9A-Za-z.+-]*+"  # an npm alias: npm:jsonwebtoken@9.0.0
    r"|v?[0-9]++(?:\.[0-9]++)++(?:-[0-9A-Za-z.-]++)?(?:\+[0-9A-Za-z.-]++)?"  # 1.0.0-rc.1+build.5
    r"|[0-9]++(?:_[0-9]++)++|0[oO][0-7]++|0[bB][01]++"  # 1_000, 0o755, 0b1010
    r"|[0-9]++(?:[_.][0-9]++)*+[A-Za-z]{1,5}"  # a number and its unit: 3600s, 0.5f, 10_000ns
    r"|[0-9]++(?::[0-9]++)++"  # a time: 12:30, 10:30:00
    r"|[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9:.]++(?:Z|[-+][0-9:]++)?)?"  # a date: 2024-01-01T00:00:00Z
    r"|[A-Za-z]++(?:/[A-Za-z]++)++"  # words joined by "/": image/png, Password/secret
    # a relative path to a file, in lower-case names: docs/auth/v2.md
    r"|[a-z][a-z0-9_-]*+(?:/[a-z][a-z0-9_-]*+)++\.[a-z][a-z0-9]{0,4}"
    r"|0[xX][0-9a-fA-F]++"  # a hex literal
    r"|#(?:[0-9a-fA-F]{3,4}){1,2}"  # a colour: #fff, #d8dee9, #d8dee9ff
    r"|[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?::[0-9]++)?"  # an address: 127.0.0.1:8080
    r"|~?(?:/[a-z0-9._-]++){2,}/?"  # a lower-case path: /run/secrets/db.pem, ~/.keys/a.txt
    r"|(?:md5|sha1|sha224|sha256|sha384|sha512):[0-9a-f]++"  # a digest: sha256:ab12…
    r"|[A-Za-z]++[0-9]{0,3}"  # a word, up to 3 digits after it: secret1, gpt2
)
# One part of a name between "_", "." and "::": lower or camelCase, PascalCase,
# UPPER or a number, digits only at the end of a word (x25519, PayloadU8,
# Http2Client). A key's random mix of cases and digits is none of these.
_NAME_PART = re.compile(
    r"[a-z]++[0-9]*+(?:[A-Z][a-z]++[0-9]*+)*+(?:[A-Z][0-9]*+)?"
    r"|(?:[A-Z][a-z]++[0-9]*+)++(?:[A-Z][0-9]*+)?"
    r"|[A-Z]++[0-9]*+"
    r"|[0-9]++"
    r"|[a-z]{1,2}[0-9]{1,2}[a-z]{1,3}"  # a numeronym: k8s, i18n, e2e, a11y, l10n
)
# A lower-case word and its digits: an algorithm's name (x25519, sha256, utf8).
_ALGORITHM = re.compile(r"[a-z]++[0-9]++")
_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_]*+")  # "$" only first: $crate, not Pa$$w0rd
_OPERAND_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*+")
# A minified name: one or two characters (i=e.value). A password's "=" has a
# longer run before it (Pa55=word, Welcome=3).
_MINIFIED_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]?")
# A type as an annotation names it, after ":" with no quote (TD-5450 review of
# real code): PascalCase, acronyms and digits in any number (Ed25519PrivateKey,
# PKCS7PrivateKeyTypes, MLKEM768X25519PrivateKey, HANDLE).
_TYPE = re.compile(r"(?:[A-Z]++[a-z]*+(?:[0-9]++(?:[a-z][0-9]++)?)?)++")  # Secp256k1
# A one-letter word after a capital: "Ed" in Ed25519 (re-review of TD-5450: a
# random key has many, "RVdD53X83RZJ…"; a type has one at most).
_ONE_LETTER_WORD = re.compile(r"(?<=[A-Z])[a-z](?![a-z])")
# An acronym then a one-letter word ("RVd…", "NJv…"): a type splits an acronym
# from a word ("PKCSPrivate"), and its two-letter words stand alone ("Ed").
_ACRONYM_ONE_LETTER = re.compile(r"[A-Z]{2}[a-z](?![a-z])")
_DIGIT_GROUP = re.compile(r"[0-9]++")
_ACRONYM = re.compile(r"[A-Z]{2,}")  # a type has one at most: MLKEM768X25519PrivateKey
# What joins the names of a path: "." and "::"; in an annotation also a
# type's generics and operators: Zeroizing<PayloadU8>, Foo|None, *const T.
_PATH_JOINS = re.compile(r"\.|::")
_NAME_PARTS_SPLIT = re.compile(r"[_$]")
_TYPE_JOINS = re.compile(r"\.|::|[<>|*?]")
_UPPER_TYPE = re.compile(r"[A-Z]++[0-9]{0,3}")
# A name on a lower-case module or object path, in any case after it:
# rust_openssl.hpke.MLKEM768X25519PrivateKey. A key's first part ("SG.") isn't one.
_ON_MODULE_PATH = re.compile(r"(?:[a-z_][a-z0-9_]*+(?:\.|::))++[A-Za-z_][A-Za-z0-9_]*+")
# A name as code writes it: lower or snake case, camelCase or PascalCase
# words (a key's random letters are none of these), dotted or not.
_WORD = r"(?:[a-z_$][a-z0-9_]*+(?:[A-Z][a-z][a-z0-9_]*+)*+|(?:[A-Z][a-z][a-z0-9_]*+)++)[A-Z]?"
_OPERATORS = "-+*/%?|^<>!"
_NUMBER = r"[0-9]++(?:\.[0-9]++)?(?:[eE][-+]?[0-9]++)?"  # 1, 0.5, 1e3
_EXPRESSION = re.compile(
    rf"(?:{_WORD}(?:\.{_WORD})*+|{_NUMBER})?"
    rf"(?:[-+*/%?|^<>!]{{1,3}}(?:{_WORD}(?:\.{_WORD})*+|{_NUMBER}))*+"
    r"[-+*/%?|^<>!]{0,3}"
)
_NUMBER_OPERAND = re.compile(r"(?:^|[-+*/%?|^<>!])[0-9]")


def _looks_like_code(
    value: str, annotation: bool = False, quoted: bool = False, flag: bool = False
) -> bool:
    """Does *value*, assigned to a credential name, read as code rather than a secret?

    *annotation*: it follows ":" after a name with no quote, where code names a
    type (``private_key: Ed25519PrivateKey``) or a field's value. *quoted*: it
    is a string, which holds no code's assignments, conditionals or module paths.
    *flag*: it is a command-line flag's value, which is no arithmetic (TD-5581).
    """
    if not any(c.isdigit() or c in "/+=" for c in value):
        return True
    if flag and _LONG_HEX.fullmatch(value):  # a key, not a number (TD-5605)
        return False
    # A comparison: a===b, t!==null, n>=1. Not a key's "==" padding at its end.
    if any(op in value.rstrip("=") for op in ("==", "!=", ">=", "<=")):
        return True
    # An assignment inside it, as minified code writes one: i=e.value, a=b=c+1.
    # A key's "=" is padding at its end.
    names, sep, rest = value.rstrip("=").rpartition("=")
    if (
        sep
        and not quoted
        and all(_MINIFIED_NAME.fullmatch(name) for name in names.split("="))
        and _looks_like_code(rest)  # holds no "=": one level deep
    ):
        return True
    # A regular expression literal: /--ease-out:\s*…/, /^v[0-9]+/. A path starts
    # with a name ("/etc/…"), and so does a key's run.
    if value[0] == "/" and len(value) > 1 and not (value[1].isalnum() or value[1] in "._~/+"):
        return True
    # A conditional: e?1:0.
    if not quoted and "?" in value and ":" in value and _looks_like_code(value.replace(":", "?")):
        return True
    if _LOOKS_LIKE_CODE.fullmatch(value):
        return True
    # A lone lower-case word with its digits was settled above ("secret1" is
    # code, "abc12345" isn't); the rest are names joined or typed.
    if (not value.isalnum() or value[:1].isupper()) and _reads_as_names(value, annotation):
        return True
    if not quoted and _ON_MODULE_PATH.fullmatch(value):  # "ya29.a0AfH6…" is a token
        return True
    # Arithmetic on names and numbers: pos+1, offset+limit, 2**16, a??n+1. Division
    # alone counts only with a number in it, as a key's "/" joins random runs.
    # e.data.token+ (the rest is a quoted string) counts too.
    return (
        not flag
        and _EXPRESSION.fullmatch(value) is not None
        and (
            any(c in _OPERATORS and c != "/" for c in value)
            or _NUMBER_OPERAND.search(value) is not None
        )
        and all(_reads_as_names(name) for name in _operand_names(value))
    )


# What _EXPRESSION joins names and numbers with, as spaces (see _operand_names).
_EXPRESSION_JOINS = str.maketrans(dict.fromkeys(_OPERATORS + ".", " "))


def _operand_names(expression: str) -> set[str]:
    """The names in an expression _EXPRESSION matched: pos+1 → {"pos"}, e.x → {"e", "x"}.

    The same as the set of _OPERAND_NAME.findall(expression), in a few string
    calls: a long expression ("a+a+…") has many operands, most of them alike.
    """
    parts = set(expression.translate(_EXPRESSION_JOINS).split())
    names = {part.lstrip("0123456789") for part in parts}
    names.discard("")
    return names


def _is_type(name: str) -> bool:
    """Is *name* shaped like a type: Ed25519PrivateKey, PKCS7PrivateKeyTypes, HANDLE?

    Capitalised words and at most one acronym, digits after a word in at most 2
    groups, and at most one one-letter word ("Ed"), not right after the
    acronym. A random key's mix of cases has many of each.
    """
    return (
        _TYPE.fullmatch(name) is not None
        and len(_DIGIT_GROUP.findall(name)) <= 2
        and len(_ONE_LETTER_WORD.findall(name)) <= 1
        and _ACRONYM_ONE_LETTER.search(name) is None
        and len(_ACRONYM.findall(name)) <= 1
    )


def _reads_as_names(value: str, annotation: bool = False) -> bool:
    """Is *value* names as code writes them, joined by "." or "::"?

    Each name's parts (split by "_") read as words (_NAME_PART), and outside an
    annotation a part with more than 3 digits is an algorithm's name ("x25519").
    In an annotation a name may be a type in any form, and generics and type
    operators may join names. "Summer2024", "Abc123Def456" and "npm_aBcD…789"
    are not names; "MySuperSecretKey2024" is only as a type.
    """
    # A name doesn't end in "." (summer2024., COMPANY66.); outside an
    # annotation it doesn't start or end with "::" either.
    if (
        value.endswith(".")
        or value.startswith(".")
        or (not annotation and (value.startswith("::") or value.endswith("::")))
    ):
        return False
    # A lone upper-case word after ":" is a type as letters and up to 3 digits
    # (UINT32, X509, HANDLE); ORACLE2024 and QJLKNTG0U are values.
    if annotation and value.isalnum() and not any(c.islower() for c in value):
        return _UPPER_TYPE.fullmatch(value) is not None
    joins = _TYPE_JOINS if annotation else _PATH_JOINS
    # Each name once: a long path repeats its names ("a.a.a…").
    for name in set(joins.split(value)):
        if not name:
            continue
        if _IDENTIFIER.fullmatch(name) is None:
            return False
        for part in _NAME_PARTS_SPLIT.split(name):
            if not part or part.isdigit():
                continue
            if annotation and _is_type(part):  # D3DKMT_PRESENTHISTORYTOKEN_0
                continue
            if _NAME_PART.fullmatch(part) is None or len(_ONE_LETTER_WORD.findall(part)) > 1:
                return False
            if (
                not annotation
                and sum(c.isdigit() for c in part) > 3
                and not _ALGORITHM.fullmatch(part)
            ):
                return False
    return True


# The user info of a URL (``https://user:pass@host`` or ``https://token@host``)
# is a credential on every output path (LIVE2-01).
_URL_USERINFO = re.compile(
    # Any scheme (SECUX-02): postgres://, mongodb+srv://, redis://, amqp://
    # carry a password in a connection string just as https:// does.
    r"(?i)\b([a-z][a-z0-9+.-]{1,20}://)([^\s/?#@:\"'<>]+)(:[^\s/?#@\"'<>]*)?@"
)
# A URL's query string: search words, share links, signed parameters. Cut
# from the log only (LIVE2-01): redact_secrets also cleans what the agent
# reads, where a link without its query would be a different link.
_URL_QUERY = re.compile(r"(?i)\b((?:https?|wss?)://[^\s?#\"'<>]+)\?[^\s#\"'<>]*")
QUERY_REMOVED = "?[query removed]"


def strip_url_queries(text: str) -> str:
    """*text* with every URL's query string cut, for the log."""
    return _URL_QUERY.sub(lambda m: m.group(1) + QUERY_REMOVED, text)


# XDG leaf. The Tauri identifier is ``com.thatsimpletech.tstdesk``; a
# host that joined that name onto ``dirs::data_dir()`` split Linux GUI
# state from the CLI. Canonical name matches ``docs/configuration.md``.
LINUX_DATA_DIR_NAME = "tst-desk"
LINUX_LEGACY_DATA_DIR_NAME = "com.thatsimpletech.tstdesk"


def linux_user_data_dir(base: Path) -> Path:
    """Resolve the Linux / BSD data dir under *base*.

    If only the reverse-DNS leftover exists, rename it once. When both
    exist, the documented ``tst-desk`` tree wins and the leftover is left
    alone — do not merge two live stores.
    """
    canonical = base / LINUX_DATA_DIR_NAME
    legacy = base / LINUX_LEGACY_DATA_DIR_NAME
    if canonical.exists() or not legacy.exists():
        return canonical
    try:
        legacy.rename(canonical)
    except OSError:
        return legacy
    return canonical


def user_data_dir() -> Path:
    """Return the platform-appropriate user data directory for TST Desk."""
    system = sys.platform
    if system == "darwin":
        return Path.home() / "Library" / "Application Support" / "com.thatsimpletech.tstdesk"
    if system == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "com.thatsimpletech.tstdesk"
        return Path.home() / "AppData" / "Roaming" / "com.thatsimpletech.tstdesk"
    # Linux / BSD
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return linux_user_data_dir(base)


def log_directory(data_dir: Path) -> Path:
    """Directory that holds ``tstd.log`` for a daemon data directory."""
    return data_dir / "logs"


#: Exact secret texts this process has read or stored (TD-5110), longest
#: first. A token in an MCP server's env or header can have any shape, so
#: the patterns above may miss it; its exact text never will. Rebound as a
#: whole tuple, so a reader on another thread sees the old or the new one.
_KNOWN_SECRETS: tuple[str, ...] = ()

#: Shorter texts would also match ordinary words.
MIN_KNOWN_SECRET_CHARS = 8


# Escapes that end a value: \n, \r, \t, \", \', \\ (as in _ASSIGNED).
_ESCAPE_ENDS = frozenset("nrt\"'\\")


# An ARN names a resource, a secret's name included:
# arn:aws:secretsmanager:…:secret:prod/app-token-AbCdEf.
_ARN = re.compile(r"arn:aws[a-z-]*+:[^\s\"'`,;&=]++")


def _is_flag(text: str, start: int) -> bool:
    """Is the word at *start* the end of a command-line flag's name: ``--db-password``,
    ``-password``? A line of a diff begins with one "-" too."""
    at = start
    least = max(0, start - _FLAG_NAME_CHARS)
    while at > least and (text[at - 1] == "-" or _is_name_char(text[at - 1])):
        at -= 1
    if text.startswith("--", at):
        return at < start
    return text.startswith("-", at) and at < start and text[at - 1 : at] != "\n"


def _any_case_assignments(text: str) -> list[tuple[int, int]]:
    """Where the values of the any-case secret assignments in *text* are, in order.

    The credential words are found by plain search on a lower-cased copy: a
    regex tried at every position of long prose costs several times more. A
    value is read once: a credential word inside a value already read is skipped.
    """
    lowered = text.lower()
    # Where each credential word starts, by where it ends: the name ends there,
    # if a name character doesn't follow.
    starts: dict[int, int] = {}
    if len(lowered) == len(text):
        for word in _SECRET_NAME_ENDS:
            for at in _find_all(lowered, word):
                starts.setdefault(at + len(word), at)
    else:  # a few characters change length when lower-cased ("İ"); positions would drift
        for m in _SECRET_NAME_END_ANY_CASE.finditer(text):
            starts.setdefault(m.end(), m.start())
    only_flags = {
        m.end(): m.start() + 1 for m in _FLAG_WORD.finditer(text) if m.end() not in starts
    }
    starts |= only_flags
    found: list[tuple[int, int]] = []
    arns = [m.span() for m in _ARN.finditer(text)] if "arn:" in text else []
    arn_at = 0
    read_to = 0
    for end in sorted(starts):
        if end < read_to or (end < len(text) and _is_name_char(text[end])):
            continue
        start = starts[end]
        while arn_at < len(arns) and arns[arn_at][1] <= start:
            arn_at += 1
        if arn_at < len(arns) and arns[arn_at][0] <= start:  # a word inside an ARN
            continue
        flag = _is_flag(text, start)
        if end in only_flags and not flag:
            continue
        match = _ANY_CASE_VALUE.match(text, end)
        if match is None and flag:  # --password X
            match = _FLAG_VALUE.match(text, end)
        elif flag:
            flag = text.startswith("=", end)  # --password=X
        if match is None:
            continue
        value_at, read_to = match.span(1)
        quote = text[value_at - 1]
        quoted = quote in "\"'`"
        if quoted:
            # A quoted value runs to its closing quote: 'django-insecure-h7#q!x2v@k9$z&3m'.
            # Not past a space or a bracket: the quote may close a string
            # instead (", token: "+t);…), and "inp[type=password]" is a selector.
            close = read_to
            while (
                close < len(text)
                and text[close] not in (quote, "(", "[", "{")
                and not text[close].isspace()
                and not (text[close] == "\\" and text[close + 1 : close + 2] in _ESCAPE_ENDS)
            ):
                close += 1
            # Not into the next key: "ab1;user="bob" ends at ";".
            if (
                close < len(text)
                and text[close] == quote
                and _NEXT_KEY.search(text, read_to, close) is None
            ):
                read_to = close
        elif read_to < len(text) and text[read_to] in "([":
            continue
        value = text[value_at:read_to]
        if len(value) < 4:
            continue
        lead = text[end:value_at]
        annotation = lead.lstrip(" \t").startswith(":") and not quoted
        if end in only_flags and _FLAG_PLACE.fullmatch(value):
            continue
        if not _looks_like_code(value, annotation, quoted, flag):
            found.append((value_at, read_to))
    return found


# ── TD-5447's any-case rule, as main had it ───────────────────────────────
# TD-5450 only adds masks: everything this rule masked stays masked (the bar for
# TD-5450 is no value main masked shows). Kept as it was, with "_V1"/"_v1"
# names; _assignment_spans masks what either rule finds. The newer rule above
# finds more (the credential word alone, quoted keys, values that only looked
# like names) and is not bound by this one's limits.
_V1_ASSIGNED = r"[^\s\"'`(){}\[\],;&]"
_V1_SECRET_NAME_ENDS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "accesskey",
    "private_key",
    "privatekey",
    "secret_key",
    "secretkey",
)
# Longest word first: the search doesn't overlap, so "secret" tried first
# would hide "secret_key" and "secretkey" (re-review of TD-5447).
_V1_SECRET_NAME_END_ANY_CASE = re.compile(
    "|".join(
        "".join(f"[{c.upper()}{c.lower()}]" if c.isalpha() else c for c in word)
        for word in sorted(_V1_SECRET_NAME_ENDS, key=len, reverse=True)
    )
)
# A value may hold a mask a pattern above already made ("AKIA…abc+/="
# becomes "[REDACTED]abc+/="): the value still goes whole, as secret_spans says.
_V1_ANY_CASE_VALUE = re.compile(
    r"[ \t]*+[=:](?!=)[ \t]*+[\"']?(?!\$|[({<]|\[(?!REDACTED\]))"
    rf"((?:\[REDACTED\]|{_V1_ASSIGNED})(?:\[REDACTED\]|{_V1_ASSIGNED})*+)"
)
_V1_LOOKS_LIKE_CODE = re.compile(
    r"v?[0-9]++(?:\.[0-9]++)*+(?:[eE][-+]?[0-9]++)?"  # a number or version: 4096, 1e10, v1.2.3
    r"|v?[0-9]++(?:\.[0-9]++)++[-+][0-9A-Za-z.-]++"  # a version's build: 1.0.0+build.5
    r"|[0-9]++(?:_[0-9]++)++|0[oO][0-7]++|0[bB][01]++"  # 1_000, 0o755, 0b1010
    r"|[0-9]++(?:[_.][0-9]++)*+[A-Za-z]{1,5}"  # a number and its unit: 3600s, 0.5f, 10_000ns
    r"|[0-9]++(?::[0-9]++)++"  # a time: 12:30, 10:30:00
    r"|[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9:.]++(?:Z|[-+][0-9:]++)?)?"  # a date: 2024-01-01T00:00:00Z
    r"|[a-z]++(?:/[a-z]++)++"  # words joined by "/": image/png, a/b/c
    r"|0[xX][0-9a-fA-F]++"  # a hex literal
    r"|[A-Za-z]++[0-9]{0,3}"  # a word, up to 3 digits after it: secret1, gpt2
    r"|[A-Za-z_][A-Za-z0-9_]*+(?:\.[A-Za-z_][A-Za-z0-9_]*+)++"  # a dotted name: cfg.token
    r"|(?:[A-Z][a-z]++[0-9]*+)++"  # a type name: Uint8Array, Base64String
)
_V1_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*+")
# A name as code writes it: lower or snake case, camelCase or PascalCase
# words (a key's random letters are none of these), dotted or not.
_V1_WORD = r"(?:[a-z_$][a-z0-9_$]*+(?:[A-Z][a-z][a-z0-9_]*+)*+|(?:[A-Z][a-z][a-z0-9_]*+)++)[A-Z]?"
_V1_OPERATORS = "-+*/%?|^<>!"
_V1_EXPRESSION = re.compile(
    rf"(?:{_V1_WORD}(?:\.{_V1_WORD})*+|[0-9]++(?:\.[0-9]++)?)?"
    rf"(?:[-+*/%?|^<>!]{{1,3}}(?:{_V1_WORD}(?:\.{_V1_WORD})*+|[0-9]++(?:\.[0-9]++)?))*+"
    r"[-+*/%?|^<>!]{0,3}"
)
_V1_NUMBER_OPERAND = re.compile(r"(?:^|[-+*/%?|^<>!])[0-9]")


def _v1_looks_like_code(value: str) -> bool:
    if not any(c.isdigit() or c in "/+=" for c in value):
        return True
    if any(op in value for op in ("==", "!=", ">=", "<=")):  # a===b, t!==null, n>=1
        return True
    if _V1_LOOKS_LIKE_CODE.fullmatch(value):
        return True
    if "_" in value and _V1_IDENTIFIER.fullmatch(value):  # a snake_case name: token_v2
        return True
    # Arithmetic on names and numbers: pos+1, offset+limit, 2**16, a??n+1. Division
    # alone counts only with a number in it, as a key's "/" joins random runs.
    # e.data.token+ (the rest is a quoted string) counts too.
    return _V1_EXPRESSION.fullmatch(value) is not None and (
        any(c in _V1_OPERATORS and c != "/" for c in value)
        or _V1_NUMBER_OPERAND.search(value) is not None
    )


def _v1_any_case_assignments(text: str) -> list[tuple[int, int]]:
    """Where the values of the any-case secret assignments in *text* are, in order.

    The credential words are found by plain search on a lower-cased copy: a
    regex tried at every position of long prose costs several times more. A
    value is read once: a credential word inside a value already read is skipped.
    """
    lowered = text.lower()
    # Where each credential word starts, by where it ends; the first word in
    # _V1_SECRET_NAME_ENDS wins when two end at the same place.
    starts: dict[int, int] = {}
    if len(lowered) == len(text):
        for word in _V1_SECRET_NAME_ENDS:
            for at in _find_all(lowered, word):
                starts.setdefault(at + len(word), at)
    else:  # a few characters change length when lower-cased ("İ"); positions would drift
        for m in _V1_SECRET_NAME_END_ANY_CASE.finditer(text):
            starts.setdefault(m.end(), m.start())
    found: list[tuple[int, int]] = []
    read_to = 0
    for end in sorted(starts):
        if end < read_to or (end < len(text) and _is_name_char(text[end])):
            continue
        start = starts[end]
        # A name character before the word, or a mask a pattern made of the
        # name's first part ("AKIA…token" is "[REDACTED]token" by now).
        if start == 0 or not (_is_name_char(text[start - 1]) or text.endswith(REDACTED, 0, start)):
            continue
        match = _V1_ANY_CASE_VALUE.match(text, end)
        if match is None:
            continue
        read_to = match.end()
        if len(match.group(1)) < 4 or (read_to < len(text) and text[read_to] in "(["):
            continue
        if not _v1_looks_like_code(match.group(1)):
            found.append(match.span(1))
    return found


def _merged(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """*spans* in order, empty ones dropped, overlapping or touching ones joined."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(span for span in spans if span[1] > span[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _userinfo_spans(text: str) -> list[tuple[int, int]]:
    """The secret parts of URL user info: the password of ``user:password@``,
    or a token-shaped bare ``token@`` (never plain SSH usernames like ``git@<host>``)."""
    found = []
    for m in _URL_USERINFO.finditer(text):
        if m.group(3) is None:
            user = m.group(2)
            scheme = m.group(1).lower()
            is_web = scheme in ("http://", "https://")
            # Plain usernames (git, postgres, deploy, alice) stay untouched;
            # long or token-shaped userinfo on web URLs still redacts.
            if len(user) >= 16 or (
                is_web and len(user) >= 6 and any(c.isdigit() or c in "_-" for c in user)
            ):
                found.append(m.span(2))
        elif len(m.group(3)) > 1:
            found.append((m.start(3) + 1, m.end(3)))
    return found


def _masked_with_origin(
    text: str, spans: list[tuple[int, int]]
) -> tuple[str, Callable[[list[tuple[int, int]]], list[tuple[int, int]]]]:
    """*text* with the merged *spans* masked, and a function that takes spans
    found in the masked text back to *text*: a span that touches a mask
    takes in all the text that mask hides."""
    if not spans:
        return text, lambda found: found
    masked_at: list[int] = []  # where each mask starts in the masked text
    shifts: list[int] = []  # how much shorter the masked text is after it
    parts, last, shift = [], 0, 0
    for start, end in spans:
        parts += [text[last:start], REDACTED]
        masked_at.append(start - shift)
        shift += end - start - len(REDACTED)
        shifts.append(shift)
        last = end
    parts.append(text[last:])

    def origin(at: int, is_end: bool) -> int:
        # The mask that holds the character at *at* (or before it, for an end).
        char = at - 1 if is_end else at
        i = bisect.bisect_right(masked_at, char) - 1
        if i < 0:
            return at
        if char < masked_at[i] + len(REDACTED):  # inside the mask
            return spans[i][1] if is_end else spans[i][0]
        return at + shifts[i]

    def back(found: list[tuple[int, int]]) -> list[tuple[int, int]]:
        return [(origin(a, False), origin(b, True)) for a, b in found if b > a]

    return "".join(parts), back


_UPPER_SECRET_END = re.compile(
    r"(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY|SECRET_KEY|SECRETKEY)$"
)
_UPPER_BENIGN_VALUE = re.compile(
    r"^(?:"
    r"v?[0-9]+(?:\.[0-9]+)*(?:[eE][-+]?[0-9]+)?[A-Za-z]{0,5}"  # numbers/versions/units: 4096, 3600s
    r"|[0-9]+(?:_[0-9]+)+"  # underscored numbers: 10_000
    r"|true|false|none|null|yes|no|off|on"
    r"|~?(?:/[A-Za-z0-9._-]+){2,}/?"  # absolute/home paths: /etc/ssl/key.pem
    r"|\.\.?/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+"  # relative paths: ./keys/dev.pem
    r"|[A-Za-z]+/[A-Za-z0-9.+-]+"  # MIME types: application/json
    r"|X-[A-Za-z0-9-]+"  # HTTP header names: X-CSRF-Token
    r")$",
    re.IGNORECASE,
)


def _upper_secret_spans(pattern: re.Pattern[str], text: str) -> list[tuple[int, int]]:
    """Upper-case secret assignment value spans, skipping non-secret config constants."""
    spans: list[tuple[int, int]] = []
    for m in pattern.finditer(text):
        name = m.group(1).rstrip(" \t=:\"'")
        if _UPPER_SECRET_END.search(name) is None:
            continue
        value = m.group(2)
        if _UPPER_BENIGN_VALUE.fullmatch(value) is not None:
            continue
        spans.append(m.span(2))
    return spans


def _assignment_spans(text: str) -> list[tuple[int, int]]:
    """Where the secret assignments and URL user info in *text* are, merged."""
    upper = _upper_secret_spans(_SECRET_ASSIGNMENT, text)
    after_upper, back = _masked_with_origin(text, _merged(upper))
    main = _merged(upper + back(_v1_any_case_assignments(after_upper)))
    found = main + _any_case_assignments(text) + program_secret_spans(text)
    if "\\" in text:
        found += _upper_secret_spans(_ESCAPED_SECRET_ASSIGNMENT, text)
    if "@" in text:
        after_main, back = _masked_with_origin(text, main)
        found += back(_userinfo_spans(after_main)) + _userinfo_spans(text)
    return _merged(found)


def _is_name_char(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char == "_")


def _masked(text: str, spans: list[tuple[int, int]]) -> str:
    """*text* with each of the (in order, not overlapping) *spans* replaced by REDACTED."""
    if not spans:
        return text
    parts, last = [], 0
    for start, end in spans:
        parts += [text[last:start], REDACTED]
        last = end
    parts.append(text[last:])
    return "".join(parts)


def _find_all(text: str, word: str) -> list[int]:
    found, at = [], text.find(word)
    while at != -1:
        found.append(at)
        at = text.find(word, at + 1)
    return found


# What a local server that wants no key is given for one, by its own manual. A
# word like these protects nothing, and hidden it is missing from every chat (TD-5581).
_NO_KEYS = frozenset(
    {"lm-studio", "not-needed", "not-required", "no-key", "no-key-required"}
    | {"sk-no-key-required", "empty"}
)
_AUTH_SCHEMES = frozenset({"bearer", "token", "basic", "apikey", "api-key", "digest"})


def register_secret_value(value: str) -> None:
    """Scrub *value* from every output path for the life of the process.

    A two-part auth header (``Bearer <token>``, ``Custom <token>``) or
    ``Authorization: <scheme> <token>`` also registers the bare token part
    without registering ordinary English words or header names. Nothing is
    ever unregistered: a rotated token is still worth hiding.
    """
    global _KNOWN_SECRETS
    stripped = value.strip()
    parts: set[str] = {stripped}
    tokens = stripped.split()
    if len(tokens) == 2 and not tokens[1].isalpha():
        parts.add(tokens[1])
    elif (
        len(tokens) == 3
        and tokens[0].rstrip(":").casefold() == "authorization"
        and tokens[1].casefold() in _AUTH_SCHEMES
    ):
        parts.add(tokens[2])
    parts = {p for p in parts if p.split()[-1:] and p.split()[-1].casefold() not in _NO_KEYS}
    fresh = {p for p in parts if len(p) >= MIN_KNOWN_SECRET_CHARS} - set(_KNOWN_SECRETS)
    if fresh:
        _KNOWN_SECRETS = tuple(sorted({*_KNOWN_SECRETS, *fresh}, key=len, reverse=True))


def known_secrets_count() -> int:
    """How many exact secret texts are registered. It only grows (nothing is ever
    unregistered), so a cache of scrubbed text that notes it can tell when its text
    was scrubbed without a secret registered since (TD-5444)."""
    return len(_KNOWN_SECRETS)


def redact_token_patterns(text: str) -> str:
    """Replace known keychain secrets and explicit token prefixes (no assignment heuristics)."""
    for known in _KNOWN_SECRETS:
        if known in text:
            text = text.replace(known, REDACTED)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def redact_secrets(text: str) -> str:
    """Replace known credential patterns in *text* with ``[REDACTED]``.

    This is the single redaction implementation shared by every output
    path — logs (SecretsRedactionFilter), the audit store (TD-901), and
    the event pipeline (TD-1405) — so a pattern added here protects all
    of them at once. Secrets registered with :func:`register_secret_value`
    are replaced by their exact text first.
    """
    text = redact_token_patterns(text)
    return _masked(text, _assignment_spans(text))


# ── A key streamed in chunks (TD-5451) ─────────────────────────────────
# A chat reply or a command's output arrives in chunks, and each chunk was
# scrubbed alone: a key whose BEGIN line came in one chunk showed its body in
# the chunks after it. Once a key's BEGIN line has come, a stream now holds
# what follows until the key's END line, the stream's end or _STREAM_OPEN
# characters, and scrubs what it held in one piece, exactly as the whole text
# would be scrubbed. Before that, each chunk is scrubbed as it comes, as
# before, but for a line's end that may be the start of a BEGIN line
# ("-----BEG"), read with the next chunk. Nothing is guessed about what is
# key text and what is not: that is the whole-text scrub's to say.
_STREAM_KEY_BEGIN = re.compile(rf"{_PEM_BEGIN}|{_SSH2_BEGIN}")
_STREAM_KEY_END = re.compile(rf"{_PEM_END}|{_SSH2_END}")
# The most a stream holds after a BEGIN line. An RSA-16384 key is about
# 12.6 KB. Past this much, what was held is scrubbed and goes out, and the
# stream reads on as before.
_STREAM_OPEN = 16384
_STREAM_LINE_BREAK = re.compile(rf"{_PEM_NEWLINE}|\\+[nr]")
# The start of a BEGIN line at the end of the text: dashes, "-----BEG", or a
# BEGIN line not yet closed ("-----BEGIN RSA PRI", spaces and all).
_STREAM_HEADER_START = re.compile(
    r"(?i)(?:-{4,5} ?B(?:E(?:G(?:I(?:N[^\n]{0,1000})?)?)?)?|-{1,5} ?)\Z"
)
# How far back an END line may have started in what was held.
_STREAM_END_OVERLAP = 2048

# ── The start of any other key at a stream's end (TD-5568) ─────────────
# A model writes a key a few letters at a time, and each piece alone is just
# text: all of it showed. So the end of a stream's text is held as well while
# it may be the start of what redact_secrets masks: "sk-or-v1-55ee", the value
# after "password=", the user info of a link. It goes out as soon as it can't
# be one any more, mostly with the next word. What is masked is still the
# whole-text scrub's to say: it reads the held text after the word before it,
# or the name and "=" that stand before a value, and what it adds to those goes
# out.
_STREAM_CONTEXT = 128  # the most of that, for a name far back or a long word
# What the tokens in SECRET_PATTERNS are written with, each in one run.
_STREAM_RUN = string.ascii_letters + string.digits + "._~+/=-"


def _begun(start: str, rest: str) -> str:
    """A regex for *start* then *rest*, as far as the text goes: "s", "sk", "sk-", "sk-ab"."""
    for char in reversed(start):
        rest = f"{re.escape(char)}(?:{rest})?"
    return rest


_STREAM_JWT = _begun("eyJ", r"[A-Za-z0-9_-]++(?:\.[A-Za-z0-9_-]*+)?")
_STREAM_TOKENS = [  # as SECRET_PATTERNS has them, in its order
    _begun("sk-", "[a-zA-Z0-9][a-zA-Z0-9_-]*+"),
    _begun("github_pat_", "[a-zA-Z0-9_]++"),
    _begun("ghp_", "[a-zA-Z0-9]++"),
    _begun("gh", "[uros](?:_[A-Za-z0-9_]*+)?"),
    _begun("AKIA", "[0-9A-Z]{1,15}+"),
]
_STREAM_WORD_TOKENS = [  # those that start where a word does
    *(_begun(f"{kind}_", "[A-Za-z0-9]++") for kind in ("sk_live", "sk_test", "rk_live", "rk_test")),
    _begun("xox", "[abposr](?:-[A-Za-z0-9-]*+)?"),
    _begun("xapp-", "[0-9](?:-[A-Za-z0-9-]*+)?"),
    _begun("AIza", "[0-9A-Za-z_-]{1,34}+"),
    _begun("glpat-", "[A-Za-z0-9_-]++"),
    _begun("hf_", "[A-Za-z0-9]++"),
    _begun("eyJ", rf"[A-Za-z0-9_-]++(?:\.(?:{_STREAM_JWT})?)?"),
]
_STREAM_TOKEN = re.compile(
    rf"(?:{'|'.join(_STREAM_TOKENS)}|\b(?:{'|'.join(_STREAM_WORD_TOKENS)}))\Z"
)
_STREAM_BEARER = re.compile(r"(?i)bearer \Z")
_STREAM_SCHEME = re.compile(r"(?i)[a-z][a-z0-9+.-]{1,20}://\Z")
_STREAM_USERINFO = re.compile(r"[^\s/?#@\"'<>]++")
# A credential's name and what stands between it and its value, for each of the
# assignment rules: the upper-case one may have line breaks there.
_STREAM_NAME = rf"(?:{_SECRET_NAME_END_ANY_CASE.pattern}|{_FLAG_WORD.pattern})"
_STREAM_NAMED = re.compile(rf"(?:{_STREAM_NAME}|(?i:bearer))(?:[\s=:>?,\"'`^\]]|\\++[rn]?)*+\Z")
_STREAM_LEAD = _ANY_CASE_LEAD.replace(r"[ \t]", r"\s")
_STREAM_VALUE_LEAD = re.compile(
    rf"{_STREAM_NAME}{_STREAM_LEAD}|(?<=-)[A-Za-z0-9_-]{{0,{_FLAG_NAME_CHARS}}}?{_STREAM_NAME}{_FLAG_GAP}"
)
# A value that has not ended yet; a quoted one runs to its quote.
_STREAM_VALUE = re.compile(r"(?![$({\[<])[^\s\"'(){}\[\],;&]++")
_STREAM_QUOTED = {q: re.compile(rf"(?![$<])[^\s(\[{{{q}]++") for q in "\"'"}
_STREAM_QUOTED["`"] = re.compile(r"[^\s(\[{`]++")  # the upper-case rule reads it as a value's start
# What ends a sentence or a part of one in Chinese and Japanese, which have no
# blanks: no key and no password holds it.
_STREAM_SENTENCE = re.compile("[\u3001\u3002\uff01\uff0c\uff1a\uff1b\uff1f\u300c\u300d]")


def _is_no_key(value: str) -> bool:
    """Whether *value*, which has not ended, can be no key any more (TD-5569).

    Without a digit, "/", "+" or "=" the whole-text scrub takes it for words
    ("token: words-with-dashes"), and a key has one of them early: of a billion
    random keys, less than one has none in its first 128 letters.
    """
    if any(c.isdigit() or c in "/+=" for c in value):
        return False
    return len(value) >= _STREAM_CONTEXT or _STREAM_SENTENCE.search(value) is not None


def _open_values(text: str) -> Iterator[int]:
    """Where the values begin that a credential's name stands before and that run
    to the end of *text*."""
    if "=" in text or ":" in text or "-" in text:
        for lead in _STREAM_VALUE_LEAD.finditer(text):
            at = lead.end()
            quote = text[at - 1]
            value = _STREAM_QUOTED.get(quote, _STREAM_VALUE)
            if value.fullmatch(text, at) is not None or (quote == "`" and at == len(text)):
                yield at


def _open_secret(text: str, scrubbed: str) -> bool:
    """Whether a value a name or "Bearer" stands before runs to the end of *text* and
    may still be hidden, though not all of it is in *scrubbed*, its scrub (TD-5606).

    ``"password": "WinterLantern222`` reads as a word with a number after it, and one
    more digit makes it a password: shown at a pause, most of it stood there.
    """
    if (run := len(text.rstrip(_STREAM_RUN))) < len(text) and _STREAM_BEARER.search(
        text, max(0, run - 7), run
    ):
        values = [run]
    else:
        values = [at for at in _open_values(text) if not _is_no_key(text[at:])]
    if not values:
        return False
    start, end = (secret_spans(text) or [(0, 0)])[-1]
    if end < len(text) or min(values) < start:
        return True
    # A key in a value may be masked alone: "token=[REDACTED]@db".
    return not scrubbed.endswith(text[max(0, start - 8) : start] + REDACTED)


# The user info of a link that reads as its host and port: a quiet stream lets it
# go ("http://localhost:3000"). A lone word is more often a name, and the digits
# after it the password ("http://admin:48213", TD-5606).
_STREAM_HOST = re.compile(
    r"(?:\[[0-9A-Fa-f:.]*\]?|localhost|[0-9]{1,3}(?:\.[0-9]{0,3}){1,3})(?::[0-9]{0,5})?"
    r"|[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+\.?"
)
_STREAM_WEB_HOST = re.compile(r"[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+:[0-9]{0,5}")
# A key's fixed start, whole: no word goes on after it.
_STREAM_KEY_PREFIX = re.compile(
    r"gh[pousr]_|github_pat_|AKIA|AIza|xox[abposr]-|xapp-[0-9]|glpat-|eyJ|[sr]k_(?:live|test)_"
    r"|sk-[a-z_-]*[0-9A-Z]"  # "sk-" alone begins a class of a page too: sk-spinner
)


def _open_userinfo(text: str) -> int | None:
    """Where the user info of a link that runs to the end of *text* begins."""
    host = text.rfind("://") + 3
    if (
        2 < host < len(text)
        and _STREAM_USERINFO.fullmatch(text, host) is not None
        and _STREAM_SCHEME.search(text, max(0, host - 24), host) is not None
    ):
        return host
    return None


def _open_known(text: str) -> Iterator[int]:
    """Where the first letters of a known secret begin that run to the end of *text*."""
    for known in _KNOWN_SECRETS:
        at = text.find(known[0], max(0, len(text) - len(known) + 1))
        while at != -1 and not known.startswith(text[at:]):
            at = text.find(known[0], at + 1)
        if at != -1:
            yield at


def _has_much_of_a_key(text: str) -> bool:
    """Whether the end of *text* has so much of a key's start that a quiet stream
    goes on holding it (TD-5569): most of it would show. A word with "sk-" in it
    ("disk-usage-report") has no digit and no capital."""
    token = _STREAM_TOKEN.search(text, len(text.rstrip(_STREAM_RUN)))
    if token is not None:
        begun, at = token.group(), token.start()
        if _STREAM_KEY_PREFIX.match(begun) and not text[max(0, at - 1) : at].isalnum():
            return True
        if len(begun) >= 12 and any(c.isdigit() or c.isupper() for c in begun[4:]):
            return True
    if any(len(text) - at >= 4 for at in _open_known(text)):
        return True
    host = _open_userinfo(text)
    if host is None or _STREAM_HOST.fullmatch(text, host) is not None:
        return False
    web = text[:host].lower().endswith(("http://", "https://", "ws://", "wss://"))
    return not (web and _STREAM_WEB_HOST.fullmatch(text, host) is not None)


def _still_read(text: str) -> str:
    """The end of *text*, which went out, that what comes next is read after: its
    last word, and all before it that may name a value ("password = ", "Bearer ",
    "curl -u ")."""
    if (command := open_command(text)) is not None:
        return command
    cut = max(text.rfind(" "), text.rfind("\n")) + 1
    before = text[max(0, cut - _STREAM_CONTEXT) : cut].rstrip()
    if before and not _STREAM_NAMED.search(before):
        return text[cut:]
    return text


def _key_start(text: str, holds_key: bool) -> int:
    """Where the end of *text* that may be the start of a key begins: its length if
    none may. *holds_key* says whether the scrub of *text* masks anything."""
    end = len(text)
    starts = [end]
    keys = secret_spans(text) if holds_key else []
    if "-" in text and (header := _STREAM_HEADER_START.search(_line_end(text))) is not None:
        starts.append(end - len(header.group()))
    run = len(text.rstrip(_STREAM_RUN))
    if run < end:
        if (token := _STREAM_TOKEN.search(text, run)) is not None:
            starts.append(token.start())
        for _, after in keys:  # a key glued to one before it
            if run < after and (token := _STREAM_TOKEN.search(text[after:])) is not None:
                starts.append(after + token.start())
        if _STREAM_BEARER.search(text, max(0, run - 7), run) is not None:
            starts.append(run)
    if (userinfo := _open_userinfo(text)) is not None:
        starts.append(userinfo)
    starts += _open_known(text)
    if (value := open_program_value(text)) is not None:
        starts.append(value)
    for at in _open_values(text):
        if any(a <= at < b for a, b in keys) or not _is_no_key(text[at:]):
            # The upper-case rule masks a backtick with the value.
            starts.append(at - 1 if text[at - 1] == "`" else at)
            break
    start = min(starts)
    if start < end:
        # A key that goes on there, or ends there, is held with it.
        start = min([start, *(a for a, b in keys if a < start <= b)])
    lone = start == end - 1 and start != value
    if lone and text[start].isalnum() and text[start - 1 : start].isalnum():
        return end  # the last letter of a word ("keys") starts nothing until more comes
    return start


class KeyStreams:
    """Scrub streams of chunks so a key split across chunks never shows.

    ``scrub(stream, chunk)`` returns what of *chunk* can go out now, scrubbed:
    while a key is open (its BEGIN line came, its END line not yet) nothing,
    until its END line comes, and otherwise all but an end that may be the
    start of a key. ``flush(stream)`` returns what *stream* holds, scrubbed as
    the end of its text; ``flush_quiet(stream)`` does so for a stream that may
    go on. ``end(stream)`` forgets it.
    """

    def __init__(self) -> None:
        self._held: dict[object, str] = {}
        self._open: set[object] = set()
        # The end of what went out of each stream, as it was and scrubbed.
        self._before: dict[object, tuple[str, str]] = {}
        # What of an open key's BEGIN line went out while its stream was quiet.
        self._shown: dict[object, str] = {}

    def __len__(self) -> int:
        return len(self._held.keys() | self._open | self._before.keys())

    def holding(self) -> list[object]:
        """The streams that hold text back."""
        return list(self._held)

    def in_key(self, stream: object) -> bool:
        """Whether *stream* holds a private key whose END line has not come."""
        return stream in self._open

    def end(self, stream: object) -> None:
        self._held.pop(stream, None)
        self._open.discard(stream)
        self._before.pop(stream, None)
        self._shown.pop(stream, None)

    def end_where(self, done: Callable[[object], bool]) -> None:
        """Forget every stream *done* says is over."""
        streams = self._held.keys() | self._open | self._before.keys()
        for stream in [s for s in streams if done(s)]:
            self.end(stream)

    def scrub(self, stream: object, chunk: str) -> str:
        held = self._held.pop(stream, "")
        if stream in self._open:
            return self._read_key(stream, held, chunk)
        if _STREAM_CONTEXT < len(held) < _STREAM_OPEN and chunk.isalnum():
            # A long key or value goes on: it is read when it ends, not on every chunk.
            self._held[stream] = held + chunk
            return ""
        return self._read(stream, held + chunk)

    def flush(self, stream: object) -> str:
        """What *stream* holds, scrubbed as the end of its text."""
        held = self._held.pop(stream, "")
        if stream in self._open:
            self._open.discard(stream)
            return self._after_shown(stream, redact_secrets(held))
        return self._go_out(stream, held)

    def flush_quiet(self, stream: object) -> str:
        """What *stream* holds, scrubbed as the end of its text, though more may
        come: if it was a key's start after all, what comes is still read after
        it. A private key, what has much of another, and a value behind a
        credential's name that may still be hidden stay held."""
        held = self._held.get(stream, "")
        whole = self._before.get(stream, ("", ""))[0] + held
        scrubbed = redact_secrets(whole)
        if stream in self._open or _open_secret(whole, scrubbed) or _has_much_of_a_key(scrubbed):
            return ""
        self._held.pop(stream, None)
        out = self._go_out(stream, held, scrubbed)
        if (start := _key_start(whole, scrubbed != whole)) < len(whole):
            begun = open_command(whole) or whole[max(0, start - _STREAM_CONTEXT) :]
            self._before[stream] = (begun, redact_secrets(begun))
        return out

    def _read(self, stream: object, text: str) -> str:
        """*text* with no key open before it."""
        before = self._before.get(stream, ("", ""))[0]
        whole = before + text
        begin = None
        for match in _STREAM_KEY_BEGIN.finditer(whole):
            if match.end() > len(before):
                begin = match
        if begin is not None and not _STREAM_KEY_END.search(whole, begin.end()):
            # A key opens: what comes before it goes out, the rest is held.
            self._open.add(stream)
            at = begin.start()
            out = self._go_out(stream, whole[len(before) : at])
            if at < len(before):
                self._shown[stream] = before[at:]
            self._before.pop(stream, None)
            return out + self._read_key(stream, whole[at:], "")
        return self._let_go(stream, text)

    def _after_shown(self, stream: object, out: str) -> str:
        """*out*, the text of an open key, without what of it had gone out."""
        return out.removeprefix(self._shown.pop(stream, ""))

    def _let_go(self, stream: object, text: str) -> str:
        """*text* scrubbed, but for an end that may be the start of a key
        (held, to be read with the next chunk)."""
        whole = self._before.get(stream, ("", ""))[0] + text
        scrubbed = redact_secrets(whole)
        start = _key_start(whole, scrubbed != whole)
        hold = min(len(whole) - start, len(text))
        if not hold:
            return self._go_out(stream, text, scrubbed)
        if hold <= _STREAM_OPEN:
            self._held[stream] = text[len(text) - hold :]
            return self._go_out(stream, text[: len(text) - hold])
        # Past the most it holds, all of it goes. What comes next is read
        # after its start, where the name of a value stands.
        out = self._go_out(stream, text, scrubbed)
        start_of_key = (
            open_command(whole) or (whole[: start + _STREAM_CONTEXT][-2 * _STREAM_CONTEXT :])
        )
        self._before[stream] = (start_of_key, redact_secrets(start_of_key))
        return out

    def _go_out(self, stream: object, text: str, scrubbed: str | None = None) -> str:
        """What the scrub of *text*, read after what went out before it, adds to
        that. *scrubbed* is the scrub of both, where it was made already."""
        if not text:
            return ""
        before, shown = self._before.get(stream, ("", ""))
        whole = before + text
        if scrubbed is None:
            scrubbed = redact_secrets(whole)
        # Near a key all of it: the next one may stand right after it.
        kept = _still_read(whole) if scrubbed == whole else whole
        if len(kept) > 2 * _STREAM_CONTEXT:
            value = next(_open_values(kept), None)
            if value is None:
                kept = open_command(kept) or kept[-_STREAM_CONTEXT:]
            else:  # of a long value its start, where its name stands
                kept = kept[: value + _STREAM_CONTEXT][-2 * _STREAM_CONTEXT :]
        self._before[stream] = (kept, scrubbed if kept == whole else redact_secrets(kept))
        if scrubbed.startswith(shown):
            return scrubbed[len(shown) :]
        # A mask now covers the end of what went out (a letter of "sk-", what a
        # reply said before it went on thinking): the rest of it is masked.
        out = len(before)
        spans = [(max(a - out, 0), b - out) for a, b in _all_spans(whole) if b > out]
        return _masked(text, spans)

    def _read_key(self, stream: object, held: str, chunk: str) -> str:
        """*held* (from an open key's BEGIN line on) and *chunk* after it."""
        text = held + chunk
        end = _STREAM_KEY_END.search(text, max(0, len(held) - _STREAM_END_OVERLAP))
        if end is not None:
            self._open.discard(stream)
            out = self._after_shown(stream, redact_secrets(text[: end.end()]))
            return out + self._read(stream, text[end.end() :])
        if len(text) > _STREAM_OPEN:
            # Past the most it holds: what comes before the last BEGIN line in
            # it goes out, and it holds on from that line (a grep hit's header
            # opened it, and a whole key came later). With no later BEGIN
            # line, one key over 16 KB: all of it goes.
            self._open.discard(stream)
            later = None
            for match in _STREAM_KEY_BEGIN.finditer(text, 1):
                later = match
            if later is None:
                return self._after_shown(stream, self._let_go(stream, text))
            out = self._after_shown(stream, redact_secrets(text[: later.start()]))
            return out + self._read(stream, text[later.start() :])
        self._held[stream] = text
        return ""


def _line_end(text: str) -> str:
    """The end of *text*'s last line, real or escaped: at most 1024 characters
    (a BEGIN line may hold a long run of spaces)."""
    tail = text[-1024:]
    breaks = list(_STREAM_LINE_BREAK.finditer(tail))
    return tail[breaks[-1].end() :] if breaks else tail


def secret_spans(text: str) -> list[tuple[int, int]]:
    """Where :func:`redact_secrets` would mask *text*, as merged (start, end) spans.

    The same patterns, found on the original text, so a caller can say how
    much each mask hides (the folder trust card, audit of 0.5.11).
    """
    found: list[tuple[int, int]] = []
    for known in _KNOWN_SECRETS:
        start = text.find(known)
        while known and start != -1:
            found.append((start, start + len(known)))
            start = text.find(known, start + len(known))
    for pattern in SECRET_PATTERNS:
        found += [m.span() for m in pattern.finditer(text)]
    found += _assignment_spans(text)
    merged = _merged(found)
    return merged


def _all_spans(text: str) -> list[tuple[int, int]]:
    """:func:`secret_spans`, and the keys :func:`redact_secrets` finds only once
    the one before them is masked: "AIza…eyJ…", glued to it (TD-5569)."""
    spans = secret_spans(text)
    while True:
        masked, back = _masked_with_origin(text, spans)
        more = _merged(spans + back(secret_spans(masked)))
        if more == spans:
            return spans
        spans = more


# A URL, without the sentence punctuation that may follow it.
_LOG_URL = re.compile(r"(?i)\b(https?|wss?)://[^\s\"'<>]*[^\s\"'<>).,;:!?]")


def _url_class(match: re.Match[str]) -> str:
    from .net_log import host_class, named_host_labels

    try:
        host = urlsplit(match.group(0)).hostname or ""
    except ValueError:
        # Already cleaned (``http://[lan]``), or not a URL urlsplit reads.
        inner = re.match(r"(?i)[a-z]+://\[([^\]]*)\]", match.group(0))
        if inner is not None and (
            inner.group(1) in _HOST_CLASSES or inner.group(1) in named_host_labels()
        ):
            return f"{match.group(1)}://[{inner.group(1)}]"
        return f"{match.group(1)}://[internet]"
    return f"{match.group(1)}://[{host_class(host)}]"


# A host:port written without a scheme (the audit of 0.5.10, LIVE2-01): a
# dotted IPv4, a bracketed IPv6, localhost, a dotted name, or a hyphenated
# single label (``gpu-box``). A file and line (``daemon.py:605``) is not a host.
_LOG_HOST_PORT = re.compile(
    r"(?<![\w./:-])"
    r"(?P<host>(?:\d{1,3}\.){3}\d{1,3}|\[[0-9A-Fa-f:.]+\]|localhost"
    r"|[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+"
    r"|[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)"
    r":(?P<port>\d{1,5})(?![\w-]|[.:][\w\[])"
)
# An address with no port (the audit of 0.5.11): a dotted IPv4, or an IPv6
# address checked by ``ipaddress`` so a clock time is never taken for one.
_LOG_BARE_IP = re.compile(
    r"(?<![\w.:\[-])"
    r"(?P<ip>(?:[0-9A-Fa-f]{0,4}:){2,6}(?:\d{1,3}\.){3}\d{1,3}"
    r"|(?:\d{1,3}\.){3}\d{1,3}"
    r"|[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})"
    r"(?P<zone>%[\w.]+)?"
    # A full stop or colon that ends a sentence still ends the address.
    r"(?![\w\]-]|[.:][\w\[])"
)
#: Words a number follows in a log line that are never hosts.
_NOT_HOSTS = frozenset(
    {
        "pid",
        "tid",
        "port",
        "tokens",
        "token",
        "step",
        "steps",
        "size",
        "bytes",
        "count",
        "len",
        "length",
        "line",
        "offset",
        "timeout",
        "retry",
        "retries",
        "status",
        "code",
        "seq",
        "ms",
        "id",
        "n",
        "turn",
        "turns",
        "limit",
        "max",
        "min",
        "total",
        "batch",
    }
)
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_CODE_SUFFIXES = frozenset(
    {
        "py",
        "pyi",
        "rs",
        "ts",
        "js",
        "mjs",
        "svelte",
        "md",
        "json",
        "jsonl",
        "yaml",
        "yml",
        "toml",
        "txt",
        "log",
        "html",
        "css",
        "sh",
        "kt",
        "swift",
        "c",
        "h",
        "go",
        "lock",
    }
)


def _host_port_class(match: re.Match[str]) -> str:
    from .net_log import host_class

    host = match.group("host")
    port = int(match.group("port"))
    if not 0 < port < 65536:
        return match.group(0)
    if "." not in host and not (host.startswith("[") or host == "localhost"):
        # A single label is a host on a server's port (``nas:8000``, the
        # audit of 0.5.11), not a small number after a word: ``retry-after:30``.
        if port < 1024 and port not in (22, 80, 443):
            return match.group(0)
        if host.isdigit() or host.lower() in _NOT_HOSTS:
            return match.group(0)  # a clock time, ``12:30``; ``pid:12345``
    last = host.rsplit(".", 1)[-1].lower()
    if (
        "." in host
        and not _IPV4.match(host)
        and not host.startswith("[")
        and (not last.isalpha() or last in _CODE_SUFFIXES)
    ):
        # A file and line, or a version (``v0.5.10:1``): a real name ends in letters.
        return match.group(0)
    return f"[{host_class(host)}]"


def _bare_ip_class(match: re.Match[str]) -> str:
    import ipaddress

    from .net_log import host_class

    text = match.group("ip")
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return match.group(0)
    return f"[{host_class(text)}]"


def _for_log(value: Any) -> Any:
    """What a log line may hold: secrets redacted, and a URL only as its host class.

    The audit of 0.5.8: log lines and exception text still held full URLs, so
    a LAN or tailnet model server's address, or a token in a path, survived.
    """
    if isinstance(value, str):
        cleaned = _LOG_HOST_PORT.sub(
            _host_port_class, _LOG_URL.sub(_url_class, redact_secrets(value))
        )
        return _LOG_BARE_IP.sub(_bare_ip_class, cleaned)
    if isinstance(value, dict):
        return {
            _for_log(k): (
                _address_class(v) if k in _ADDRESS_FIELDS and isinstance(v, str) else _for_log(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_for_log(item) for item in value]
    return value


def redact_structure(value: Any) -> Any:
    """Recursively redact secrets in every string of a JSON-able structure.

    Keys are scrubbed as well as values — a credential used as a mapping
    key is unusual but must not reach disk either.  Shared by the audit
    store and the event-log chokepoint (TD-1405).
    """
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, Mapping):
        return {redact_structure(k): redact_structure(v) for k, v in value.items()}
    if isinstance(value, Sequence):
        return [redact_structure(item) for item in value]
    return value


class SecretsRedactionFilter(logging.Filter):
    """Redact known credential patterns from log records.

    Operates on the formatted message text so it catches secrets in any
    log field regardless of how the record was constructed.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg:
            record.msg = redact_secrets(record.msg)
        # Also redact args that are strings
        if record.args:
            args = list(record.args)
            for i, arg in enumerate(args):
                if isinstance(arg, str):
                    args[i] = redact_secrets(arg)
            record.args = tuple(args)
        return True


class JSONFormatter(logging.Formatter):
    """Format log records as JSON lines."""

    def format(self, record: logging.LogRecord) -> str:
        obj: dict[str, Any] = {
            "ts": f"{record.created:.3f}",
            "level": record.levelname,
            "logger": record.name,
            # The filter scrubs msg and string args; an arg whose str() holds
            # a secret only shows up once the message is built (TD-5110).
            "message": _for_log(record.getMessage()),
        }
        if record.exc_info and record.exc_info[0]:
            # Tracebacks can carry secrets in exception messages and local
            # variable reprs; the filter runs on msg/args before formatting,
            # so the last mile scrubs here (TD-4802).
            obj["exception"] = _for_log(self.formatException(record.exc_info))
        # Merge extra fields passed via extra={} — scrubbed for the same
        # reason: the filter never sees these values.
        for key, value in getattr(record, "extra_fields", {}).items():
            # LIVE2-01: a field naming where something was sent: its class only.
            if key in _ADDRESS_FIELDS and isinstance(value, str):
                obj[key] = _address_class(value)
            else:
                obj[key] = _for_log(value)
        return json.dumps(obj, default=str, ensure_ascii=False)


def setup_logging(
    *,
    level: str | int = "INFO",
    log_dir: Path | None = None,
    log_to_stdout: bool = True,
    max_bytes: int = 10 * 1024 * 1024,  # 10 MB
    backup_count: int = 5,
) -> logging.Logger:
    """Configure the root logger with JSON output and secrets redaction.

    Args:
        level: Log level (name or int).
        log_dir: Directory for rotating log files. Defaults to
            ``<user data dir>/logs``. The daemon passes ``<data-dir>/logs``
            so ``--data-dir`` does not leave lines in the real data dir.
        log_to_stdout: Also emit JSON lines to stdout.
        max_bytes: Max size per log file before rotation.
        backup_count: Number of rotated log files to keep.

    Returns:
        The root logger, already configured.
    """
    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)

    # TD-1102: websockets logs raw frame contents at DEBUG, and frames can
    # carry credentials (set_api_key payloads) and chat content. Redaction
    # is pattern-based, so an unusually-shaped key would survive it — cap
    # the frame logger at INFO no matter what --log-level was requested.
    logging.getLogger("websockets").setLevel(max(level, logging.INFO))
    # LIVE2-01: httpx logs every request's full URL at INFO, so the log held
    # every web search's words, every fetched address and the user's model
    # servers. Their own lines stay out; tstd.http logs host and path only.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(max(level, logging.WARNING))

    log_dir = log_dir or log_directory(user_data_dir())
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILE_NAME

    root = logging.getLogger()
    root.setLevel(level)

    # Remove any pre-existing handlers (idempotent), closing their files.
    for old in root.handlers:
        with contextlib.suppress(Exception):
            old.close()
    root.handlers.clear()

    # Rotating file handler
    file_handler = _OwnerOnlyFileHandler(
        log_file,
        maxBytes=max_bytes,
        backupCount=backup_count,
    )
    file_handler.setFormatter(JSONFormatter())
    file_handler.addFilter(SecretsRedactionFilter())
    root.addHandler(file_handler)

    # Optional stdout handler
    if log_to_stdout:
        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setFormatter(JSONFormatter())
        stdout_handler.addFilter(SecretsRedactionFilter())
        root.addHandler(stdout_handler)

    return root


# Log fields that name where something was sent: a host class only (LIVE2-01).
_ADDRESS_FIELDS = (
    "base_url",
    "endpoint",
    "host",
    "from_host",
    "to_host",
    "peer",
    "address",
    "remote",
)


_HOST_CLASSES = frozenset({"local", "lan", "tailnet", "internet"})
# A socket peer as str() wrote it: ``('100.64.1.2', 51234)``.
_PEER_TUPLE = re.compile(r"^\('(?P<host>[^']*)',\s*\d+")


def _address_class(value: str) -> str:
    from .net_log import host_class, named_host_labels

    text = value.strip()
    # Already a class, or a configured key's name: a line cleaned twice
    # (live, then at start) keeps it (review of TD-5397).
    if text in _HOST_CLASSES or text in named_host_labels():
        return text
    peer = _PEER_TUPLE.match(text)
    if peer is not None:
        return host_class(peer.group("host"))
    if "://" in text:
        return host_class(urlsplit(text).hostname or "")
    host = text.rsplit("@", 1)[-1]
    if host.startswith("["):
        host = host[1 : host.find("]")] if "]" in host else host
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host_class(host)


# Bumped when what a log line may hold gets stricter, so old files are cleaned again.
_SCRUB_VERSION = "4"
_SCRUB_MARKER = ".scrubbed"


def scrub_old_logs(log_dir: Path) -> None:
    """Make every log file owner-only, and clean what an older build wrote.

    The audit of 0.5.8: rotated files still held full request URLs and
    were not owner-only. Call it once this daemon holds the data folder's
    lock, after ``setup_logging``: the live file is rolled over (the open
    handler keeps writing to a fresh one) and every rotated file is cleaned
    in a background thread under the handler's own lock, so a rollover
    never races it. The marker is written only once every file is clean.
    """
    files = sorted(log_dir.glob(f"{LOG_FILE_NAME}*")) + sorted(log_dir.glob(f"{STDERR_LOG_NAME}*"))
    for path in files:
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    marker = log_dir / _SCRUB_MARKER
    try:
        state = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        state = ""
    if state == _SCRUB_VERSION:
        return
    rolled = state == f"rolled-{_SCRUB_VERSION}"
    live = log_dir / LOG_FILE_NAME
    # Only the handler writing this folder's live file (a test may hold another).
    handler = next(
        (
            h
            for h in logging.getLogger().handlers
            if isinstance(h, _OwnerOnlyFileHandler)
            and Path(h.baseFilename).resolve() == live.resolve()
        ),
        None,
    )
    # Once per version: a file that can never be cleaned must not make every
    # start roll over again and drop the oldest copy (TD-5382 review).
    if handler is not None and not rolled:
        with handler.lock or contextlib.nullcontext(), contextlib.suppress(OSError):
            if live.exists() and live.stat().st_size > 0:
                handler.doRollover()
            marker.write_text(f"rolled-{_SCRUB_VERSION}", encoding="utf-8")
            os.chmod(marker, 0o600)

    def targets() -> list[Path]:
        # The host writes tstd.stderr.log itself: only its rotated copies.
        found = [
            p
            for p in sorted(log_dir.glob(f"{LOG_FILE_NAME}.*"))
            + sorted(log_dir.glob(f"{STDERR_LOG_NAME}.*"))
            if p.suffix.lstrip(".").isdigit()
        ]
        if handler is None and live.exists():
            found.insert(0, live)
        return found

    def finish() -> None:
        clean = True
        done: set[Path] = set()
        # Listed again after each pass: a rollover meanwhile can move a
        # file to a number the first list did not have.
        for _ in range(3):
            todo = [p for p in targets() if p not in done]
            if not todo:
                break
            for path in todo:
                done.add(path)
                try:
                    with (
                        handler.lock
                        if handler is not None and handler.lock
                        else contextlib.nullcontext()
                    ):
                        _scrub_file(path)
                except (OSError, UnicodeDecodeError, ValueError):
                    # One file that cannot be cleaned never stops the rest.
                    clean = False
        if clean:
            with contextlib.suppress(OSError):
                marker.write_text(_SCRUB_VERSION, encoding="utf-8")
                os.chmod(marker, 0o600)

    threading.Thread(target=finish, name="log-scrub", daemon=True).start()


def _scrub_file(path: Path) -> None:
    from .net_log import host_class

    kept: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            kept.append(_for_log(line))
            continue
        if not isinstance(entry, dict):
            kept.append(_for_log(line))
            continue
        if entry.get("logger") in ("httpx", "httpcore"):
            continue
        if entry.get("logger") == "tstd.http" and isinstance(entry.get("url"), str):
            entry["to"] = host_class(urlsplit(entry.pop("url")).hostname or "")
        for key in _ADDRESS_FIELDS:
            if isinstance(entry.get(key), str):
                entry[key] = _address_class(entry[key])
        kept.append(json.dumps(_for_log(entry), ensure_ascii=False))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(kept) + ("\n" if kept else ""))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class _OwnerOnlyFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating log the owner alone can read (LIVE-08: it was 0664)."""

    def _open(self) -> Any:
        stream = super()._open()
        with contextlib.suppress(OSError):
            os.chmod(self.baseFilename, 0o600)
        return stream


def get_logger(name: str) -> logging.Logger:
    """Get a logger with the given name, child of the root."""
    return logging.getLogger(name)
