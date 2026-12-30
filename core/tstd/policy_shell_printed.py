"""What the commands of a line print, as far as it stands in the line (TD-5608).

``echo 'git push' | bash`` feeds bash what ``echo`` prints. To know that, this module walks
the commands of a line with its pipes and groups, and reads ``echo``, ``printf`` and ``cat
<<EOF``. What a file, the network, a variable or another program (``sed``, ``base64 -d``)
brings in can't be told from the line, so nothing is said of it. Nothing here runs a shell.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

from .policy_shell_call import FED
from .policy_shell_rough import lines_of
from .policy_shell_scan import QUOTED, Scanner, Seg
from .policy_shell_words import peel_all, program_name, unquote

_MAX_DEPTH = 4  # `bash <(echo "$(echo …)")`
_REDIRECT = re.compile(r"([0-9]*|&)(<<<|<<-?|[<>]{1,2}[&|]?)")
_GLUED = re.compile(rf"""((?:{QUOTED}|[^<>&$`"'\\])+)([<>][^(].*)""", re.S)
_OPENS = frozenset({"{", "if", "while", "until"})
_LISTS = frozenset({"for", "case", "select"})  # what follows them is no command
_CLOSES = frozenset({"}", "fi", "done", "esac"})
_GOES_ON = frozenset({"then", "else", "elif", "do", "!", "time", "coproc"})
_ESCAPE = re.compile(r"\\(?:0([0-7]{1,3})|x([0-9A-Fa-f]{1,2})|(.))", re.S)
_ESCAPED = dict(zip("abefnrtv", "\a\b\033\f\n\r\t\v", strict=True))
_SPEC = re.compile(r"%(?:%|[-+ #0]*[0-9*]*(?:\.[0-9*]*)?[A-Za-z])")


@dataclass(frozen=True)
class Command:
    """The program of one command and its words, without the redirects and wrappers."""

    name: str
    args: tuple[str, ...]
    #: The same words as they are written, quotes and all.
    raw: tuple[str, ...]
    #: What it can read, as far as it stands in the line.
    fed: tuple[str, ...]
    #: Nothing that it prints comes out of it.
    writes_a_file: bool = False


@dataclass
class _Group:
    """A list of commands that is being read: the line, a ``( … )`` or a ``{ …; }``."""

    fed: tuple[str, ...]
    is_paren: bool = False
    printed: list[str] = field(default_factory=list)
    last: list[str] = field(default_factory=list)
    #: What the last ``|`` hands on; None when none stands before the next command.
    piped: tuple[str, ...] | None = None
    after_pipe: bool = False

    def ends(self) -> list[str]:
        self.printed += self.last
        self.last, self.piped, self.after_pipe = [], None, False
        return self.printed

    def feeds(self) -> tuple[str, ...]:
        return self.fed if self.piped is None else self.piped


def walk(
    line: Iterable[Seg | str], fed: tuple[str, ...] = (), depth: int = 0
) -> tuple[list[Command], list[str]]:
    """The commands of *line*, as it stands in ``Scanner.lines``, each with what it is fed, and
    what the whole line prints. *fed*: what the line itself can read."""
    groups = [_Group(fed)]
    #: The same one that reads the same runs the same: `{ …; } | { bash; bash; bash; }`.
    commands: dict[tuple[str, tuple[str, ...], int], Command] = {}
    for item in line:
        if isinstance(item, str):
            _sign(item, groups)
        elif (command := _command_of(item, groups, depth)) is not None:
            commands[command.name, command.raw, id(command.fed)] = command
            groups[-1].last = [] if command.writes_a_file else _prints(command, depth)
    while len(groups) > 1:  # an unclosed one: the line is odd
        inner = groups.pop().ends()
        groups[-1].last = inner
    return list(commands.values()), groups[0].ends()


def _sign(sign: str, groups: list[_Group]) -> None:
    here = groups[-1]
    if sign == "(":
        groups.append(_Group(here.feeds(), is_paren=True))
    elif sign == ")":
        if here.is_paren:  # not the one of `case x in a)`
            groups.pop()
            groups[-1].last, groups[-1].after_pipe = here.ends(), False
    elif sign == "|" and not here.after_pipe:
        here.piped, here.last, here.after_pipe = tuple(here.last), [], True
    elif sign == "|":  # `||`: no pipe
        here.last = list(here.piped or ())
        here.ends()
    elif not (here.after_pipe and sign in "&\n"):  # `|&`, and a line that goes on behind `|`
        here.ends()


def _command_of(seg: Seg, groups: list[_Group], depth: int) -> Command | None:
    """The command of *seg*, once its keywords have opened and closed their groups."""
    groups[-1].after_pipe = False
    raw, fed, writes = _without_redirects(seg, depth)
    words = [unquote(word, True) for word in raw]
    at = 0
    while at < len(words):
        word = words[at]
        if word in _OPENS or word in _LISTS:
            groups.append(_Group(groups[-1].feeds()))
        elif word in _CLOSES and len(groups) > 1 and not groups[-1].is_paren:
            done = groups.pop().ends()
            groups[-1].last = [] if writes else done
        elif word not in _GOES_ON:
            break
        at += 1
        if word in _LISTS:
            return None
    if at >= len(words):
        if writes and at == 0:  # `( … ) > file`
            groups[-1].last = []
        return None
    k = at + peel_all(words[at:])
    if k >= len(words):
        return None
    if any(program_name(word) in ("xargs", "parallel") for word in words[at:k]):
        fed = []  # they take what comes in for themselves
    own = groups[-1].feeds() if fed is None else tuple(fed)
    return Command(program_name(words[k]), tuple(words[k + 1 :]), tuple(raw[k + 1 :]), own, writes)


def _without_redirects(seg: Seg, depth: int) -> tuple[list[str], list[str] | None, bool]:
    """The words of *seg*, what its redirects feed it (None: they feed it nothing), and
    whether they take away what it prints."""
    own: list[str] = []
    fed: list[str] | None = None
    bodies = iter(seg.bodies)
    writes = False
    words = iter([one for word in seg.raw_words() for one in _apart(word)])
    for word in words:
        sign = None if word.startswith(("<(", ">(")) else _REDIRECT.match(word)
        if sign is None:
            own.append(word)
            continue
        target = word[sign.end() :] or next(words, "")
        fd, operator = sign.groups()
        if operator == "<<<":
            fed = [*(fed or ()), unquote(target, True), *said_in(target, depth)]
        elif operator in ("<<", "<<-"):
            text, _, end = next(bodies, "").rpartition("\n")
            closed = end.lstrip("\t") == unquote(target, True)
            fed = [*(fed or ()), text if closed else f"{text}\n{end}"]
        elif operator == "<" and fd in ("", "0"):
            fed = [*(fed or ()), *said_in(target, depth)]
        elif operator[0] == ">" and fd in ("", "1", "&") and target != "1":
            writes = True
    return own, fed, writes


def _apart(word: str) -> tuple[str, ...]:
    """``x>f`` as ``x`` and ``>f``."""
    glued = _GLUED.fullmatch(word)
    return (word,) if glued is None or glued[1].isdigit() else (glued[1], glued[2])


def said_in(raw: str, depth: int = 0) -> list[str]:
    """What the ``$(…)``, backticks and ``<(…)`` in the word *raw* print."""
    if depth >= _MAX_DEPTH or not ("$(" in raw or "`" in raw or raw.startswith("<(")):
        return []
    word = Scanner(raw, "posix", 0)
    word.run()
    said: list[str] = []
    for _, _, text in word.inner:
        inner = Scanner(text, "posix", 0)
        inner.run()
        for line in (inner.lines[0],) if inner.complete else lines_of(inner):
            said += walk(line, (), depth + 1)[1]
    return said


# ── What a command prints ───────────────────────────────────────────────


def _prints(command: Command, depth: int) -> list[str]:
    name, args = command.name, list(command.args)
    if name == "echo":
        while args and re.fullmatch(r"-[neE]+", args[0]):
            del args[0]
        said = [" ".join(args)]
        # Whether it reads `\n` hangs on the shell.
        said += [_escapes(said[0])] if "\\" in said[0] else []
    elif name == "printf" and args[:1] != ["-v"]:
        said = [_printf(args[args[:1] == ["--"] :])]
    elif name == "cat":
        said, files = [], [word for word in args if word == "-" or word[:1] != "-"]
        said += command.fed if not files or FED.intersection(files) else ()
    elif name == "tee":
        return list(command.fed)
    else:
        return []
    return said + [text for word in command.raw for text in said_in(word, depth)]


def _escapes(text: str) -> str:
    def read(sign: re.Match[str]) -> str:
        if sign[3] is not None:
            return _ESCAPED.get(sign[3], sign[3] if sign[3] == "\\" else sign[0])
        return chr(int(sign[1], 8) if sign[1] else int(sign[2], 16))

    return _ESCAPE.sub(read, text)


def _printf(words: list[str]) -> str:
    """What ``printf FORMAT word …`` prints: the format again until the words are used up."""
    if not words:
        return ""
    form, left = _escapes(words[0]), deque(words[1:])

    def put(spec: re.Match[str]) -> str:
        if spec[0] == "%%":
            return "%"
        word = left.popleft() if left else ""
        return _escapes(word) if spec[0][-1] == "b" else word

    out: list[str] = []
    before = -1
    while before != len(left) and (left or not out):
        before = len(left)
        out.append(_SPEC.sub(put, form))
    return "".join(out)
