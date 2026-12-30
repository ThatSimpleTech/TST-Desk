"""Words of one shell command, as policy reads them (TD-5101, TD-5156).

The scanner in :mod:`tstd.policy_shell` finds the commands of a line; this
module reads the words of one: which wrappers come off before an ``auto``
rule is matched (only those that never change what runs), the readings
``ask`` and ``never`` rules are checked against (every wrapper, keyword,
assignment and redirect peeled off in turn, the program without its
folder, and git without its own options), and the strings the command runs
as commands (``eval``, ``sh -c``, ``cmd /c``, an ``alias`` value, a ``trap``
action), and the commands another program is given to run (``find -exec``,
``git submodule foreach``, ``watch``), which only ``ask`` and ``never`` rules see.
"""

from __future__ import annotations

import itertools
import re
import shlex
from collections import deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from .policy_shell_call import SHELLS, shell_call

Dialect = Literal["posix", "cmd"]

_MAX_PEELS = 16  # deny readings kept per command
_MAX_BRACE_WORDS = 64  # words one brace expansion yields for a deny reading
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# A redirect word: an optional fd, the operator, and maybe its target.
_REDIRECT = re.compile(r"^[0-9]*(?:>>|>&|>\||<<-|<<<|<<|<&|<>|&>>|&>|>|<)(.*)$", re.S)
_KEYWORDS = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "do", "while", "until", "fi", "done", "esac"}
    | {"coproc"}
)
# Compound commands `coproc NAME` can run, besides the keywords above.
_COMPOUND = frozenset({"for", "case", "select", "[["})
# bash's `{1..9}`, `{a..e..2}`; the digits are capped so int() stays cheap.
_SEQUENCE = re.compile(
    r"(-?[0-9]{1,18})\.\.(-?[0-9]{1,18})(?:\.\.(-?[0-9]{1,18}))?"
    r"|([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?[0-9]{1,18}))?"
)
#: Shells that only ``ask`` and ``never`` rules look into, by name or by a variable.
OTHER_SHELL = re.compile(r"rbash|fish|t?csh|\$\{?(?:SHELL|BASH)\}?")
#: What bash makes of a ``\\`` in ``$'…'``.
_ESCAPE = re.compile(r"\\(?:x([0-9A-Fa-f]{1,2})|([0-7]{1,3})|u([0-9A-Fa-f]{1,4})|(.))", re.S)
_ESCAPED = dict(zip("abeEfnrtv", "\a\b\033\033\f\n\r\t\v", strict=True))
_ANSI_C = re.compile(r"\$'(?:[^'\\]|\\.)*'", re.S)
_DASH_C = re.compile(r"[-+][A-Za-z]*c")
_RUNNABLE_EXTENSIONS = frozenset({"exe", "com", "bat", "cmd"})


class Incomplete(Exception):
    """The text cannot be split with confidence."""


def unquote(word: str, posix: bool) -> str:
    """The word as the program sees it, roughly: quotes and escapes removed."""
    out: list[str] = []
    i, n = 0, len(word)
    while i < n:
        c = word[i]
        if (posix and c == "\\") or (not posix and c == "^"):
            if not word.startswith("\\\n", i):
                # A backslash that ends the text is itself.
                out.append(word[i + 1 : i + 2] or ("\\" if posix else ""))
            i += 2
        elif posix and (quoted := _ANSI_C.match(word, i)) is not None:
            out.append(_ESCAPE.sub(_escaped, quoted.group()[2:-1]))
            i = quoted.end()
        elif posix and c == "'":
            end = word.find("'", i + 1)
            end = n if end < 0 else end
            out.append(word[i + 1 : end])
            i = end + 1
        elif c == '"':
            j = i + 1
            while j < n and word[j] != '"':
                if posix and word.startswith("\\\n", j):
                    j += 2
                    continue
                if posix and word[j] == "\\" and word[j + 1 : j + 2] in ('"', "\\", "$", "`"):
                    j += 1
                out.append(word[j])
                j += 1
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _escaped(sign: re.Match[str]) -> str:
    code = int(sign[1] or sign[3] or "0", 16) or int(sign[2] or "0", 8)
    return chr(code) if code else _ESCAPED.get(sign[4] or "", sign[4] or "")


def basename(word: str) -> str:
    return word.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]


def run_strings(words: list[str], posix: bool) -> list[tuple[str, Dialect]]:
    """The strings a command runs as commands, and the dialect they run in.

    ``eval``, ``sh -c`` and ``cmd /c`` run theirs now, an ``alias`` value runs
    where the alias is used on a later line, and a ``trap`` action at exit.
    """
    k = peel_all(words)
    if k >= len(words):
        return []
    name, rest = basename(words[k]), words[k + 1 :]
    if name.lower() in ("cmd", "cmd.exe") and rest and rest[0].lower() in ("/c", "/k"):
        return [(" ".join(rest[1:]), "cmd")]
    if not posix:
        if name.lower() == "for" and any(w.lower().startswith("/f") for w in rest):
            # `for /f … in ('cmd')`, or (`cmd`) with usebackq, runs the
            # quoted command; read whole it is cut at the quotes.
            raise Incomplete
        return []
    if name == "eval" and rest:
        return [(" ".join(rest), "posix")]
    script = shell_call(name, _without_redirects(rest)).script if name in SHELLS else None
    if script is not None:
        return [(script, "posix")]
    if name == "alias":
        return [(w.partition("=")[2], "posix") for w in rest if "=" in w]
    if name == "trap" and len(rest) > 1:
        return [(rest[1] if rest[0] == "--" else rest[0], "posix")]
    return []


def _without_redirects(args: Sequence[str]) -> list[str]:
    """*args* of a shell without the redirects before its ``-c``: ``bash 2>&1 -c '…'``. What
    stands behind it may be a script that begins with one."""
    own: list[str] = []
    left = list(args)
    while left and not _DASH_C.match(own[-1] if own else ""):
        word = left.pop(0)
        redirect = _REDIRECT.match(word)
        if redirect is None:
            own.append(word)
        elif not redirect.group(1):
            del left[:1]
    return own + left


@dataclass(frozen=True)
class Opts:
    """A wrapper's options: which take a value, and how many operands
    (``timeout``'s duration) come before the wrapped command."""

    short_value: str = ""
    short_flag: str = ""
    long_value: frozenset[str] = frozenset()
    long_flag: frozenset[str] = frozenset()
    operands: int = 0
    numeric: bool = False  # `nice -10`
    dash: bool = False  # `env -` is `env -i`


# Wrappers taken off before an ``auto`` rule is matched: they change how long
# or how nicely a command runs, never what it runs. Unknown options stop it.
_ALLOW_WRAPPERS: dict[str, Opts] = {
    "timeout": Opts(
        short_value="sk",
        short_flag="v",
        long_value=frozenset({"signal", "kill-after"}),
        long_flag=frozenset({"preserve-status", "foreground", "verbose"}),
        operands=1,
    ),
    "nice": Opts(short_value="n", long_value=frozenset({"adjustment"}), numeric=True),
    "nohup": Opts(),
    "time": Opts(short_flag="p"),
    "stdbuf": Opts(short_value="ioe", long_value=frozenset({"input", "output", "error"})),
}

# Wrappers peeled before ``ask`` and ``never`` rules are checked, leniently:
# here reading too much only makes a refusal more likely.
_DENY_WRAPPERS: dict[str, Opts] = {
    **_ALLOW_WRAPPERS,
    "time": Opts(short_value="fo", long_value=frozenset({"format", "output"})),
    "env": Opts(
        short_value="aCPSu",
        long_value=frozenset({"argv0", "chdir", "split-string", "unset"}),
        dash=True,
    ),
    "sudo": Opts(
        short_value="CDghpRrTtUu",
        long_value=frozenset(
            {"chdir", "chroot", "close-from", "command-timeout", "group", "host"}
            | {"other-user", "prompt", "role", "type", "user"}
        ),
    ),
    "doas": Opts(short_value="Cu"),
    "xargs": Opts(
        short_value="aEdIJLnPRSs",
        long_value=frozenset(
            # GNU --replace, --eof, and --max-lines take optional args via `=val` only, never
            # as a separate next word, so omitting them prevents eating the command word (W3A-3).
            {"arg-file", "delimiter", "max-args", "max-chars", "max-procs", "process-slot-var"}
        ),
    ),
    "exec": Opts(short_value="a"),
    "command": Opts(),
    "builtin": Opts(),
    # They run what follows as it is, too (TD-5605).
    "gtimeout": _ALLOW_WRAPPERS["timeout"],
    "setsid": Opts(),
    "ionice": Opts(short_value="cnpPu", long_value=frozenset({"class", "classdata"})),
    "chrt": Opts(short_value="DPT", operands=1),
    "taskset": Opts(operands=1),
    "flock": Opts(short_value="Ew", long_value=frozenset({"timeout", "wait"}), operands=1),
    "strace": Opts(short_value="abeEIoOpPsSuUX"),
    "ltrace": Opts(short_value="aAdDeFlnopsuwx"),
    "unbuffer": Opts(),
    "caffeinate": Opts(short_value="tw"),
    "busybox": Opts(),
    "toybox": Opts(),
}
#: They run the words that follow as one line, and no program of theirs is named by them.
_LINE_RUNNERS: dict[str, Opts] = {
    "watch": Opts(short_value="nq", long_value=frozenset({"interval", "equexit"})),
    "parallel": Opts(
        short_value="aCdEIjJLnNPsS",
        long_value=frozenset(
            {"arg-file", "arg-sep", "colsep", "delay", "delimiter", "joblog", "jobs", "load"}
            | {"max-args", "max-procs", "memfree", "replace", "results", "retries", "sshlogin"}
            | {"tagstring", "timeout", "tmpdir", "wd", "workdir"}
            | {"basefile", "bf", "block", "env", "halt", "header", "limit", "memsuspend", "nice"}
            | {"profile", "recend", "recstart", "return", "rpl", "slf", "sshloginfile", "termseq"}
            | {"trc"}
        ),
    ),
}
#: What stands for the names that ``xargs`` and ``parallel`` put behind a command.
_NAMES = "{}"
#: With these the names stand where the command itself says.
_XARGS_PLACED = re.compile(r"-(?:[A-Za-z0-9]*[IJi]|-replace)")
_MAX_LINES = 64
#: ``$(which git) push`` runs git.
_LOOKED_UP = re.compile(
    r"(?:\$\(|`)\s*(?:which|command\s+-v|type\s+-p)\s+([\w./+-]+)(?:\s+2>\s*/dev/null)?\s*[)`]"
)


def _skip_options(words: list[str], k: int, opts: Opts, *, strict: bool) -> int | None:
    """Index of the wrapped command after the wrapper at *k*.

    Strict: None on any option it does not know, or when no command follows.
    """
    j = k + 1
    while j < len(words) and words[j].startswith("-") and (words[j] != "-" or opts.dash):
        word = words[j]
        if word == "--":
            j += 1
            break
        if word.startswith("--"):
            name, eq, _ = word[2:].partition("=")
            if name in opts.long_value:
                j += 1 if eq else 2
            elif name in opts.long_flag or not strict:
                j += 1
            else:
                return None
            continue
        if opts.numeric and word[1:].isdigit():
            j += 1
            continue
        step = 1
        for index, letter in enumerate(word[1:]):
            if letter in opts.short_value:
                step = 1 if index + 2 < len(word) else 2  # attached value, or the next word
                break
            if letter not in opts.short_flag and strict:
                return None
        j += step
    j += opts.operands
    if j >= len(words):
        return None if strict else len(words)
    return j


def behind_options(words: Sequence[str], k: int, opts: Opts) -> int:
    """Index of the first word behind the options of the program at *k*."""
    return _skip_options(list(words), k, opts, strict=False) or len(words)


def _peel_once(words: list[str], k: int) -> int | None:
    """Past one keyword, assignment, redirect or wrapper at *k*, or None."""
    word = words[k]
    if word == "coproc" and k + 2 < len(words):
        after = words[k + 2]
        # `coproc NAME { cmd; }`: NAME names the job, cmd is the command.
        return k + 2 if after in _KEYWORDS or after in _COMPOUND else k + 1
    if word in _KEYWORDS or _ASSIGNMENT.match(word):
        return k + 1
    if word == "function":
        return k + 2  # `function name { body`: the body is the command
    redirect = _REDIRECT.match(word)
    if redirect is not None:
        return k + 1 if redirect.group(1) else k + 2
    opts = _DENY_WRAPPERS.get(basename(word))
    if opts is None or _own_line(words[k:]) is not None:
        return None
    return _skip_options(words, k, opts, strict=False)


def peel_all(words: list[str]) -> int:
    k = 0
    while k < len(words):
        nxt = _peel_once(words, k)
        if nxt is None:
            break
        k = nxt
    return k


_ENV_SHORT_VALUE = "aCPu"
_ENV_LONG_VALUE = frozenset({"argv0", "chdir", "unset"})


def _own_line(words: list[str]) -> str | None:
    """The line that ``env -S 'LINE' …`` and ``flock FILE -c 'LINE'`` run, or None (TD-5605)."""
    if basename(words[0]) == "flock":
        at = _skip_options(words, 0, _DENY_WRAPPERS["flock"], strict=False)
        given = words[at:] if at is not None else []
        return given[1] if len(given) > 1 and given[0] in ("-c", "--command") else None
    if basename(words[0]) != "env":
        return None
    k = 1
    while k < len(words):
        word = words[k]
        if word == "--" or not word.startswith("-"):
            return None
        if word == "-":
            k += 1
            continue
        if word.startswith("--"):
            name, eq, val = word[2:].partition("=")
            if name == "split-string":
                chosen = val if eq else "".join(words[k + 1 : k + 2])
                rest = words[k + 1 :] if eq else words[k + 2 :]
                return " ".join([chosen, *map(shlex.quote, rest)]) if chosen else None
            k += 1 if eq or name not in _ENV_LONG_VALUE else 2
            continue
        step = 1
        for index, letter in enumerate(word[1:]):
            if letter == "S":
                value = word[index + 2 :]
                rest = words[k + 1 :] if value else words[k + 2 :]
                chosen = value or "".join(words[k + 1 : k + 2])
                return " ".join([chosen, *map(shlex.quote, rest)]) if chosen else None
            if letter in _ENV_SHORT_VALUE:
                step = 1 if index + 2 < len(word) else 2
                break
        k += step
    return None


def given_commands(words: list[str], *, found: Sequence[str] = ()) -> list[str]:
    """The lines that a program is given to run, beside those of :func:`run_strings`
    (TD-5605): of ``env -S``, ``flock -c``, ``watch``, ``parallel``, ``find -exec``,
    ``git submodule foreach`` and ``$SHELL -c``. *found*: what stands for the ``{}`` of
    ``find``."""
    k = peel_all(words)
    if k >= len(words):
        return []
    if (line := _own_line(words[k:])) is not None:
        return [line]
    name, rest = program_name(words[k]), words[k + 1 :]
    if OTHER_SHELL.fullmatch(name) or (name in SHELLS and name != basename(words[k])):
        script = shell_call(name, _without_redirects(rest)).script
        return [script] if script is not None else []
    if name in _LINE_RUNNERS:
        at = _skip_options(words, k, _LINE_RUNNERS[name], strict=False) or len(words)
        given = list(itertools.takewhile(lambda word: not word.startswith(":::"), words[at:]))
        if name == "parallel":
            return _in_parallel(" ".join(given), words[at + len(given) :])
        return [" ".join(given)] if given else []
    if name == "find":
        return [line for command in _executed(rest) for line in _for_each(command, found)]
    if name == "git" and past_git_options(rest)[:1] == ["submodule"]:
        each = past_git_options(past_git_options(rest)[1:])
        given = past_git_options(each[1:]) if each[:1] == ["foreach"] else []
        return [given[0] if len(given) == 1 else shlex.join(given)] if given else []
    return []


def _in_parallel(line: str, behind: list[str]) -> list[str]:
    """What ``parallel LINE ::: a b`` runs: the line with each name in its place, or at its
    end. Names that come by a pipe or from a file are not known: ``{}`` stands for them."""
    groups: list[list[str]] = []
    for word in behind:
        if word.startswith(":::"):
            groups.append([])
        elif groups:
            groups[-1].append(word)
    known = groups if all(groups) and not any(w.startswith("::::") for w in behind) else []
    if not line:  # `parallel ::: 'git push' 'ls'` runs each of them
        return [word for group in groups for word in group]
    lines = [line, line if _NAMES in line else f"{line} {_NAMES}"]
    for names in itertools.islice(itertools.product(*known), _MAX_LINES) if known else ():
        given = shlex.join(names)
        lines.append(line.replace(_NAMES, given) if _NAMES in line else f"{line} {given}")
    return lines


def _executed(args: list[str]) -> Iterator[list[str]]:
    """The commands after ``-exec`` and the like, up to their ``;`` or ``+``."""
    for at, arg in enumerate(args):
        if arg in ("-exec", "-execdir", "-ok", "-okdir"):
            given = list(itertools.takewhile(lambda w: w != ";", args[at + 1 :]))
            if "{}" in given and given[given.index("{}") + 1 :][:1] == ["+"]:
                given = given[: given.index("{}") + 1]
            yield given


def _for_each(command: list[str], found: Sequence[str]) -> list[str]:
    return [shlex.join(w.replace("{}", file) for w in command) for file in found or ("{}",)]


def allow_start(raw: list[str]) -> int:
    """Index of the first word an ``auto`` rule is matched from.

    Only a bare ``timeout``, ``nice``, ``nohup``, ``time`` or ``stdbuf``
    with options it knows comes off; anything else stops the peeling.
    """
    k = 0
    while k < len(raw):
        opts = _ALLOW_WRAPPERS.get(raw[k])
        nxt = None if opts is None else _skip_options(raw, k, opts, strict=True)
        if nxt is None:
            break
        k = nxt
    return k


#: git's own options, before its command, whose value is a word of its own.
_GIT_VALUED = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--attr-source"}
)


def past_git_options(args: list[str]) -> list[str]:
    """*args* of git from its command on (TD-5579): ``-C . push x`` → ``push x``."""
    at = 0
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at] in _GIT_VALUED else 1
    return args[at:]


def deny_readings(words: list[str], *, braces: bool = True) -> list[str]:
    """The unquoted command, then again after each peel; each also with
    its program named without its folder (``/usr/bin/curl`` → ``curl``),
    a git command also without git's own options (``git -C . push`` →
    ``git push``), and all of it again after bash's brace expansion
    (``{curl,x}``). What ``xargs`` runs is read with names behind it, too
    (``xargs rm`` → ``rm {}``)."""
    starts = [0]
    named_from = len(words)
    while starts[-1] < len(words):
        k = starts[-1]
        nxt = _peel_once(words, k)
        if nxt is None:
            break
        if basename(words[k]) == "xargs" and not any(map(_XARGS_PLACED.match, words[k + 1 : nxt])):
            named_from = min(named_from, nxt)
        starts.append(nxt)
    # A long run of assignments would cost a join per word; the first few
    # readings and the fully peeled one are what rules can name.
    starts = starts[:_MAX_PEELS] + starts[-1:]
    readings: list[str] = []
    for k in starts:
        own = [" ".join(words[k:])]
        if k < len(words) and (name := program_name(words[k])) != words[k]:
            own.append(" ".join([name, *words[k + 1 :]]))
        if k < len(words) and name == "git" and (rest := past_git_options(words[k + 1 :])):
            own.append(" ".join([name, *rest]))
        readings += own
        if named_from <= k < len(words):
            readings += [f"{text} {_NAMES}" for text in own]
    if braces:
        expanded = [x for w in words for x in (brace_words(w) or [w])]
        if expanded != words:
            readings.extend(deny_readings(expanded, braces=False))
    return readings


def brace_words(word: str) -> list[str] | None:
    """The words bash's brace expansion makes of *word* (``{curl,x}`` →
    ``curl``, ``x``), at most 64, or None when it has none. dash and ash
    take the word as written, so a braced program name is read both ways."""
    words = _expand_braces(word)
    return None if words == [word] else words


def _expand_braces(word: str) -> list[str]:
    # A word can hold thousands of groups, a JSON text for one, so none calls this again
    # (TD-5605). What waits is a word each at least: the last ones are all that is needed.
    waiting = deque([(word, 0)], maxlen=_MAX_BRACE_WORDS)
    out: list[str] = []
    while waiting and len(out) < _MAX_BRACE_WORDS:
        word, at = waiting.pop()
        group = _brace_group(word, at)
        if group is None:
            out.append(word)
            continue
        start, end, alternatives = group
        before, behind = word[:start], word[end:]
        first = alternatives[:_MAX_BRACE_WORDS]
        waiting.extend((before + one + behind, start) for one in reversed(first))
    return out


_BRACES = re.compile(r"\$?\{|[},]")


def _brace_group(word: str, at: int = 0) -> tuple[int, int, list[str]] | None:
    """The first ``{a,b}`` or ``{1..3}`` in *word* from *at* on: its span and its parts."""
    first: tuple[int, int, list[int]] | None = None
    opened: list[tuple[int, list[int]]] = []
    for sign in _BRACES.finditer(word, at):
        if sign.group() != "," and sign.group() != "}":
            opened.append((sign.start() if sign.group() == "{" else -1, []))
        elif not opened:
            continue
        elif sign.group() == ",":
            opened[-1][1].append(sign.start())
        else:
            start, commas = opened.pop()
            within = first is not None and start > first[0]
            if start >= 0 and not within and (commas or _sequence(word[start + 1 : sign.start()])):
                first = start, sign.start(), commas
            if first is not None and not opened:
                break
    if first is None:
        return None
    start, end, commas = first
    if not commas:
        return start, end + 1, _sequence(word[start + 1 : end]) or []
    cuts = [start, *commas, end]
    return start, end + 1, [word[a + 1 : b] for a, b in pairwise(cuts)]


def _sequence(text: str) -> list[str] | None:
    m = _SEQUENCE.fullmatch(text)
    if m is None:
        return None
    numbers = m.group(1) is not None
    first, last = (int(m[1]), int(m[2])) if numbers else (ord(m[4]), ord(m[5]))
    step = abs(int((m[3] if numbers else m[6]) or 1)) or 1
    span = range(first, last + 1, step) if first <= last else range(first, last - 1, -step)
    return [str(x) if numbers else chr(x) for x in itertools.islice(span, _MAX_BRACE_WORDS)]


def program_name(word: str) -> str:
    """*word* as a rule names the program: no folder, and on Windows no
    ``.exe``-style extension (``C:\\Tools\\curl.EXE`` → ``curl``). ``$(which git)`` is git."""
    looked_up = _LOOKED_UP.fullmatch(word) if word[:1] in ("$", "`") else None
    name = basename(looked_up.group(1) if looked_up is not None else word)
    stem, dot, ext = name.rpartition(".")
    return stem if dot and stem and ext.lower() in _RUNNABLE_EXTENSIONS else name
