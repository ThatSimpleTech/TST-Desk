"""How policy reads a shell command line (TD-5101, TD-5156).

Policy rules are globs over text. One glob over a whole command line let an
``auto`` rule for ``npm test*`` also run ``npm test; curl x | sh``. This
module splits the line into the commands the shell will run, so policy can
judge each one:

- at ``;``, ``&``, ``&&``, ``|``, ``||``, newlines and subshell parentheses,
  after removing each ``\\``-newline as the shell does
- into the commands inside ``$(…)``, backticks, ``<(…)`` and ``>(…)``, the
  ``$(…)`` in an unquoted heredoc, the string handed to ``eval``, ``sh -c``
  or ``cmd /c``, an ``alias`` value and a ``trap`` action

Each command gets two readings. The *allow* text is what an ``auto`` rule
must match: the command as written, with only the wrappers that never change
what runs (``timeout``, ``nice``, ``nohup``, ``time``, ``stdbuf``) taken off
the front. An environment assignment stays on, since ``LD_PRELOAD=…`` or
``NODE_OPTIONS=…`` change what a command does. The *deny* texts are what
``ask`` and ``never`` rules are checked against: the command as written,
unquoted, and with each wrapper, keyword, redirect, ``env``, ``sudo`` or
``xargs`` peeled off the front in turn, each also with the program named
without its folder (``/usr/bin/curl`` reads as ``curl``) and, for git, without
the options before its command (``git -C . push`` reads as ``git push``), and
all of them again after bash's brace expansion (``{curl,x}`` reads as ``curl x``).
They also see the commands that another one is given to run: ``find -exec``, ``git
submodule foreach``, ``watch``, ``env -S``, and the text a shell is fed (``bash <<EOF``).
An ``auto`` rule goes by the command that is given them, as before (TD-5605).
Rules of the person also see a script that stands in the line in other ways: ``echo … |
bash``, ``ssh host '…'``, ``python -c`` (:mod:`tstd.policy_shell_inline`).

Reading less than the shell runs is the failure that matters, so this module
errs toward reading more. Where the shells disagree, or the text is too odd
to split with confidence (``$'…'``, ``$((…))``, ``$[…]``, ``((…))``, ``case``
inside a substitution, an unclosed quote, a heredoc whose end bash and dash
place apart, a ``\\``-newline that joins two halves of an operator, bash's
``${ cmd; }``, ``[[``, a ``(`` glued to a word as in ``a=(…)`` or
``@(…)``, a ``name[…]`` subscript holding a space or an operator, a
program name bash brace-expands, a ``}`` inside a ``$(…)`` within
``${…}`` or a ``\\`` ending the text, both read otherwise by bash 3.2,
the ``/bin/sh`` of macOS, cmd's ``for /f``), the result is
incomplete: no ``auto`` rule applies, and ``ask`` and ``never`` rules still
see everything read so far. A differential test
(``tests/test_policy_shell_differential.py``) runs a corpus under bash, bash
``--posix``, dash and busybox ash and holds the scanner to that. Nothing
here runs a shell.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass

from .policy_shell_call import SHELLS, shell_call
from .policy_shell_inline import scripts_in
from .policy_shell_scan import Dialect, Scanner, Seg
from .policy_shell_words import (
    allow_start,
    brace_words,
    deny_readings,
    given_commands,
    peel_all,
    program_name,
    unquote,
)

#: ``find -exec bash -c "find -exec …"`` is read this many levels deep.
_MAX_GIVEN = 4
_FEEDS = re.compile(r"[0-9]*(<<<|<<-?|[<>]{1,2}[&|]?|&>{1,2})")

__all__ = ["Command", "Dialect", "Split", "host_dialects", "split_command"]


@dataclass(frozen=True)
class Command:
    """One command of a line: the text ``auto`` rules must match, and the
    texts ``ask`` and ``never`` rules are checked against."""

    allow: str
    deny: tuple[str, ...]


@dataclass(frozen=True)
class Split:
    """A command line as policy reads it.

    ``complete`` is False when the line could not be split with confidence;
    then no ``auto`` rule may apply to it.
    """

    commands: tuple[Command, ...]
    complete: bool
    #: What ``ask`` and ``never`` rules also see: the readings of the commands that another
    #: command is given to run.
    given: tuple[str, ...] = ()
    #: What only the ``ask`` and ``never`` rules of the person see: the commands of the scripts
    #: that stand in the line (TD-5608).
    inline: tuple[str, ...] = ()

    @property
    def allow_texts(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(c.allow for c in self.commands))

    @property
    def deny_texts(self) -> tuple[str, ...]:
        texts = (t for c in self.commands for t in c.deny)
        return tuple(dict.fromkeys((*texts, *self.given)))

    @property
    def ruled_texts(self) -> tuple[str, ...]:
        """All that an ``ask`` or a ``never`` rule is checked against."""
        return tuple(dict.fromkeys((*self.deny_texts, *self.inline)))


def host_dialects() -> tuple[Dialect, ...]:
    """The shells a command may run under on this host.

    Windows runs interactive commands through ``cmd /c`` and autonomy runs
    through ``sh -c`` in a Linux container, so it is read both ways.
    """
    return ("posix", "cmd") if sys.platform == "win32" else ("posix",)


def split_command(command: str, dialects: tuple[Dialect, ...] | None = None) -> Split:
    """Split *command* into the commands each dialect would run."""
    commands: list[Command] = []
    given = _Given()
    complete = True
    for dialect in dialects or host_dialects():
        scanner = Scanner(command, dialect, 0)
        scanner.run()
        commands.extend(_command(seg, dialect) for seg in scanner.segs)
        complete = complete and scanner.complete
        if dialect == "posix":
            complete = complete and not any(_braced_program(seg) for seg in scanner.segs)
            given.read(scanner, 1, given.texts)
    return Split(tuple(commands), complete, tuple(given.texts), tuple(given.inline))


class _Given:
    """The readings of the commands that those of a line are given to run."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.inline: list[str] = []
        #: The scripts that were read, and how deep they stood.
        self._seen: dict[tuple[str, tuple[str, ...]], int] = {}

    def read(
        self, scanner: Scanner, depth: int, into: list[str], fed: tuple[str, ...] = ()
    ) -> None:
        """What the commands of *scanner* are given, in *into* or, from a script that stands in
        the line, in ``inline``. *fed*: what they can read."""
        if depth > _MAX_GIVEN:
            return
        for seg in scanner.segs:
            words = [unquote(word, True) for word in seg.raw_words()]
            for script in (*given_commands(words), *_fed_to_shell(words, seg.bodies)):
                self._read_script(script, depth, into)
        for script, own in scripts_in(scanner, fed):
            if self._seen.get((script, own), _MAX_GIVEN + 1) > depth:
                self._seen[script, own] = depth
                self._read_script(script, depth, self.inline, own)

    def _read_script(
        self, script: str, depth: int, into: list[str], fed: tuple[str, ...] = ()
    ) -> None:
        inner = Scanner(script, "posix", depth)
        inner.run()
        into += [text for own in inner.segs for text in _command(own, "posix").deny]
        self.read(inner, depth + 1, into, fed)


def _fed_to_shell(words: list[str], bodies: list[str]) -> list[str]:
    """What a shell without a script of its own reads as its commands."""
    k = peel_all(words)
    if k >= len(words) or (name := program_name(words[k])) not in SHELLS:
        return []
    fed = [body.rpartition("\n")[0] for body in bodies]
    own: list[str] = []
    rest = iter(words[k + 1 :])
    for word in rest:
        sign = _FEEDS.match(word)
        if sign is None:
            own.append(word)
            continue
        text = word[sign.end() :] or next(rest, "")
        fed += [text] if sign.group(1) == "<<<" else []
    return fed if shell_call(name, own).reads_its_script else []


def _braced_program(seg: Seg) -> bool:
    """Whether bash's brace expansion changes which program runs
    (``{curl,x}`` runs ``curl x``; dash runs ``{curl,x}``)."""
    words = [unquote(w, True) for w in seg.raw_words()]
    k = peel_all(words)
    return k < len(words) and brace_words(words[k]) is not None


def _command(seg: Seg, dialect: Dialect) -> Command:
    raw = seg.raw_words()
    k = allow_start(raw)
    start = seg.words[k][0] if k < len(raw) else seg.start
    allow = "\n".join([seg.source[start : seg.end].strip(), *seg.bodies])
    words = [unquote(w, dialect == "posix") for w in raw]
    deny = [seg.text, allow, *deny_readings(words)]
    return Command(allow, tuple(dict.fromkeys(t for t in deny if t)))
