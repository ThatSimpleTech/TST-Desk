"""Which commands of a shell line its exit code speaks for (TD-5521).

``npm run build && npm test`` ends with 0 only when both passed.
``npm test | tail`` ends with ``tail``'s code and ``npm test || echo failed``
with 0, whatever the tests did. Reading the last command is not enough: a group,
``|| exit 1``, ``set -e``, a saved ``$?`` or a result the line collects by itself
(``npm test || fail=1; exit $fail``) each change whose code it is. So the line is
walked as the shell walks it, and for every way it can end it is kept what each
command had done by then. Where the line asks for a code, ``if [ $? -ne 0 ]``, the
rest of it is walked twice: once for the command that passed, once for the one that
did not (TD-5580).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace

from .command_runners import bare
from .plain_checks import plainly_a_check
from .shell_parts import Part

#: What a command had done when the line ended.
_PASSED, _FAILED, _SKIPPED = "passed", "failed", "skipped"

KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "esac"})
#: What begins a group and is read as a command.
_LOOPS = (("for",), ("case",))
#: What begins a group, and what ends one. ``[`` stands before a script's own shell.
OPENS = frozenset({"(", "[", "{", "if", "while", "until", "for", "case"})
CLOSES = frozenset({")", "}", "fi", "done", "esac"})
_BRACKETS = frozenset({"(", "[", "{"})
#: Programs that only ever end with 0.
_ALWAYS_PASS = frozenset({":", "break", "continue", "echo", "printf", "true"})
#: ``exit $rc``, where the line saved ``rc=$?`` earlier.
_SAVED = re.compile(r"^\$\{?([A-Za-z_]\w*)\}?$")
_LAST_CODE = re.compile(r"^(\$\?|\$\{?PIPESTATUS\[0\]\}?)$")
#: A number that a variable takes to say that something failed.
_FAILS = re.compile(r"^[1-9][0-9]*$")
#: ``[ $rc -ne 0 ]``, and whether that asks for a failure.
_COMPARES = {"-ne": True, "!=": True, "-gt": True, "-eq": False, "=": False, "==": False}
_SETS_NAMES = frozenset({"declare", "export", "let", "local", "read", "readonly", "typeset"})
#: The line is walked twice for each code it asks for, so 2 to the power of this at most.
_ASKED_AT_ONCE = 6


@dataclass(frozen=True)
class LineEnd:
    """What an exit code says about the checks of the line, each known by its place."""

    passed: frozenset[int]
    #: The code is the one of one of these.
    failed: frozenset[int]
    #: They may have failed, and the code does not say.
    hidden: frozenset[int]
    #: Those of *failed* that may have passed: then the code is that of a later command,
    #: which is no check.
    unsure: frozenset[int] = frozenset()
    #: Those of *hidden* that failed for sure: ``! npm test`` that ended with 0.
    surely: frozenset[int] = frozenset()


@dataclass(frozen=True)
class _Way:
    """One way a line can end: what each check did, and whose exit code it is."""

    did: Mapping[int, frozenset[str]] = field(default_factory=dict)
    codes: frozenset[int] = frozenset()
    #: It may be the code of a command that is no check: ``grep`` found nothing.
    other: bool = False

    def then(self, after: _Way) -> _Way:
        return _Way({**self.did, **after.did}, after.codes, after.other)


@dataclass(frozen=True)
class _Ends:
    """The ways a piece of a line can end, or None for one it cannot."""

    zero: _Way | None = None
    fail: _Way | None = None
    #: The same, with the rest of the line left out: ``exit``, or ``set -e``.
    left_zero: _Way | None = None
    left_fail: _Way | None = None
    #: A failure that ``set -e`` lets pass: of ``npm test`` in ``npm test && echo ok``.
    soft: _Way | None = None

    @property
    def failed(self) -> _Way | None:
        return _either(self.fail, self.soft)

    @property
    def shut(self) -> _Ends:
        """As a subshell, which is all that an ``exit`` in it leaves."""
        return _Ends(_either(self.zero, self.left_zero), _either(self.failed, self.left_fail))


@dataclass(frozen=True)
class _Code:
    """An exit code the line asks for: whether it was 0, and whose it is."""

    zero: bool
    codes: frozenset[int] = frozenset()


_NOTHING = _Ends(zero=_Way())
#: ``exit $?``: it leaves with the code of what ran before it.
_LEAVES = _Ends(left_zero=_Way(), left_fail=_Way())


def line_end(
    found: Sequence[Part],
    checks: Collection[int],
    code: int,
    *,
    sure: Collection[int] = (),
    known: Mapping[int, bool] | None = None,
) -> LineEnd:
    """What *code* says of *checks*, places in *found*. Those in *sure* did not fail, and
    *known* says of others whether they ended with 0."""

    def walk(kept: Sequence[Part], whole_pipe: bool = False) -> _Ends:
        return _Walk(kept, checks, sure, known or {}, whole_pipe=whole_pipe).line().shut

    every = frozenset(checks)
    collected = _with_the_collected_code(found)
    if collected is not None:
        ends = walk(collected)
        way = ends.zero if code == 0 else ends.fail
        # The line went on after the check that failed, and says no more of the rest.
        unread = every - way.did.keys() if way is not None and code else frozenset[int]()
    else:
        kept, whole_pipe = _with_the_saved_code(found, every)
        ends = walk(kept, whole_pipe)
        way = ends.zero if code == 0 else ends.fail
        unread = every - {k for k, part in enumerate(kept) if k in every and part is found[k]}
    if way is None:
        return LineEnd(frozenset(), frozenset(), every)
    did = {**way.did, **dict.fromkeys(unread, frozenset({_PASSED, _FAILED}))}
    failed = way.codes if code else frozenset[int]()
    return LineEnd(
        passed=frozenset(k for k, what in did.items() if what == {_PASSED}) - failed,
        failed=failed,
        hidden=frozenset(k for k, what in did.items() if _FAILED in what) - failed,
        unsure=frozenset(k for k in failed if way.other and _PASSED in did.get(k, ())),
        surely=frozenset(k for k, what in did.items() if what == {_FAILED}) - failed,
    )


def may_run(
    found: Sequence[Part], checks: Collection[int], known: Mapping[int, bool]
) -> frozenset[int]:
    """Those of *checks* that the line can have come to, with what is *known* of others."""
    ends = _Walk(found, checks, (), known, whole_pipe=False).line().shut
    ways = [way for way in (ends.zero, ends.fail) if way is not None]
    return frozenset(k for way in ways for k, did in way.did.items() if did != {_SKIPPED})


def _with_the_collected_code(found: Sequence[Part]) -> list[Part] | None:
    """``fail=0; npm test || fail=1; exit $fail`` as ``npm test || exit 1; exit 0``.

    None for a line that does not end that way: its variable has to start at 0, be
    set to nothing but another fixed number, and be what the line leaves with.
    """
    last = found[-1].words if found else ()
    saved = _SAVED.match(last[1]) if last[:1] == ("exit",) and len(last) == 2 else None
    if saved is None:
        return None
    kept, started = list(found), False
    shells = _shells(found)
    for k, part in enumerate(found):
        value = next((w.partition("=")[2] for w in part.led if _sets(w, saved.group(1))), None)
        if any(_sets(word, saved.group(1)) for word in part.words):  # `export fail=1`
            return None
        if value is None or part.words or part.depth or not _reaches(shells[k], shells[-1]):
            continue
        if not started:
            if value != "0" or part.joint == "||" or KEYWORDS & set(part.led):
                return None
            started = True
        elif _FAILS.match(value) or (value == "$?" and part.joint == "||"):
            led = tuple(word for word in part.led if word in KEYWORDS)
            kept[k] = replace(part, words=("exit", "1"), led=led)
        else:
            return None
    kept[-1] = replace(found[-1], words=("exit", "0"))
    return kept if started else None


def _sets(word: str, name: str) -> bool:
    return word.partition("=")[0] == name and "=" in word


def _with_the_saved_code(
    found: Sequence[Part], checks: Collection[int]
) -> tuple[Sequence[Part], bool]:
    """``npm test > log; rc=$?; tail log; exit $rc`` as ``npm test > log; exit $?``.

    And whether the code is that of a pipe's first command, not of its last. Where a code
    is kept only now and then, ``if [ $rc -eq 0 ]; then pytest; rc=$?; fi``, the line
    leaves with it there, and else with the one it kept before.
    """
    last = found[-1].words if found else ()
    if last[:1] != ("exit",) or len(last) != 2:
        return found, False
    saved = _SAVED.match(last[1])
    if saved is None:
        return found, "PIPESTATUS" in last[1]
    shells, arms, kept = _shells(found), _arms(found), list(found)
    left: list[int] = []
    for k in range(len(found) - 2, 0, -1):
        own = found[k].depth or not _reaches(shells[k], shells[-1])
        for word in () if own else found[k].led:
            name, _, value = word.partition("=")
            if name != saved.group(1):
                continue
            if not _LAST_CODE.match(value):  # `rc=$?; rc=0` leaves with another code
                return kept, False
            inside = {n: arm for n, arm in arms[k].items() if n not in arms[-1]}
            if None in inside.values() and (
                found[k].joint == "&&"
                or any(arms[m].get(n, arm) != arm for n, arm in inside.items() for m in checks)
            ):
                return found, False  # the last time round may have kept nothing (TD-5608)
            always = not any(inside.values()) and found[k].joint not in ("&&", "||")
            if None in inside.values() or always:
                if left:
                    return kept, False
                return [*found[:k], Part(("exit", "$?"), ";")], "PIPESTATUS" in value
            after = [
                m
                for m in range(k + 1, len(found) - 1)
                if all(arms[m].get(n, arm) == arm for n, arm in inside.items())
            ]
            if set(left) & set(after):  # a later one may take its place
                return kept, False
            led = tuple(word for word in found[k].led if word in KEYWORDS)
            kept[k] = replace(found[k], words=("exit", value), led=led)
            left.append(k)
            for m in after:  # it ran after that, and nobody says how
                kept[m] = replace(kept[m])
    return kept, False


def _arms(found: Sequence[Part]) -> list[dict[int, int | None]]:
    """The branch that each command stands in of every ``if`` and ``case`` around it, by its
    number: 0 for its question. None for a loop."""
    open_now: list[tuple[str, int, int | None]] = []
    around: list[dict[int, int | None]] = []
    count = 0
    for part in found:
        before, closes = _signs(part)
        for word in before:
            sign, number, arm = open_now[-1] if open_now else ("", 0, None)
            if word in OPENS:
                open_now.append((word, count, 0 if word in ("if", "case") else None))
                count += 1
            elif word in CLOSES:
                del open_now[-1:]
            elif arm is not None and (word in ("elif", "else") or (word == "then" and arm == 0)):
                open_now[-1] = (sign, number, arm + 1)
        around.append({n: arm for sign, n, arm in open_now if sign not in _BRACKETS})
        for _ in closes:
            sign, number, arm = open_now.pop() if open_now else ("", 0, None)
            if sign == "case" and arm is not None:  # the `)` behind a pattern: its clause begins
                open_now.append((sign, number, arm + 1))
    return around


def _shells(found: Sequence[Part]) -> list[tuple[tuple[int, str], ...]]:
    """The shells that each command runs in, from the outside in, each by its number and the
    bracket it opened with: a script's, that of ``( … )``, of a part of a pipe, and of what
    was left running. What is set in one is not known outside (TD-5605)."""
    opened: list[list[str]] = []  # the sign of each group and loop, or what makes it a shell
    open_now: list[int] = []
    around: list[list[int]] = []
    ended: list[int] = []  # those that ended with the command before
    for part in found:
        begun, gone = len(opened), list[int]()
        before, closes = _signs(part)
        for word in before:
            if word in OPENS:
                open_now.append(len(opened))
                opened.append([word])
            elif word in CLOSES and open_now:
                gone.append(open_now.pop())
        if part.joint == "|":
            for group in [*ended[:1], *range(begun, len(opened))[:1]]:
                opened[group].append("|")
        around.append(list(open_now))
        for _ in closes:
            # (The `)` behind the pattern of a `case` ends nothing.)
            if open_now and opened[open_now[-1]][0] != "case":
                gone.append(open_now.pop())
        ended = gone[::-1]
        if part.background and ended:
            opened[ended[0]].append("&")
    return [
        tuple((n, opened[n][0]) for n in groups if {"(", "[", "|", "&"} & set(opened[n]))
        for groups in around
    ]


def _signs(part: Part) -> tuple[list[str], str]:
    """The words and signs in front of a command, and the brackets behind it."""
    loop = part.words[:1] if part.words[:1] in _LOOPS else ()
    return [*part.opens, *_led(part), *loop], part.closes


def _reaches(setter: Sequence[tuple[int, str]], reader: Sequence[tuple[int, str]]) -> bool:
    """Whether what one command sets is known to another, by the :func:`_shells` of each."""
    if tuple(reader[: len(setter)]) != tuple(setter):
        return False
    return all(sign != "[" for _, sign in reader[len(setter) :])


def into_a_pipe(found: Sequence[Part]) -> frozenset[int]:
    """The commands that stand in front of a ``|``, by themselves or in a group that does:
    the line has no code of theirs (TD-5608)."""
    into: set[int] = set()
    open_now: list[tuple[str, int]] = []
    #: Where that began which ended with the command before, for each depth.
    began: dict[int, int] = {}
    for k, part in enumerate(found):
        if part.joint == "|" and part.depth in began:
            into.update(range(began[part.depth], inner_of(found, k).start))
        start = k
        for sign in signs_of(part):
            if sign in OPENS:
                open_now.append((sign, k))
            elif open_now and not (sign == ")" and open_now[-1][0] == "case"):
                start = min(start, open_now.pop()[1])
        began[part.depth] = start
    return frozenset(into)


class _Walk:
    """Reads the parts of a line as the shell's own grammar puts them together.

    What it cannot place, a stray bracket say, it leaves out.
    """

    def __init__(
        self,
        found: Sequence[Part],
        checks: Collection[int],
        sure: Collection[int],
        known: Mapping[int, bool],
        *,
        whole_pipe: bool,
        span: range | None = None,
    ) -> None:
        self._found = found
        self._checks = checks
        self._sure = sure
        self._known = known
        self._strict = False
        self._whole_pipe = whole_pipe
        #: The code of a pipe is that of its first command, for the one who asks for it.
        self._by_first = False
        #: What `$?` is for the next command, and what the line keeps in a name.
        self._last: _Code | None = None
        self._names: dict[str, _Code] = {}
        self._named: set[str] = set()
        self._asked = 0
        self._tokens = list(line_tokens(found, range(len(found)) if span is None else span))
        self._at = 0

    def _peek(self) -> str | int | None:
        return self._tokens[self._at] if self._at < len(self._tokens) else None

    def _take(self) -> str | int | None:
        token = self._peek()
        self._at += 1
        return token

    def _skip(self, token: str) -> None:
        if self._peek() == token:
            self._at += 1

    def line(self, *until: str) -> _Ends:
        """Commands one after another, up to one of *until* or the end."""
        ends, before, at, stops = _NOTHING, None, self._at, False
        while (token := self._peek()) is not None and token not in until:
            if before is not None and (asks := self._asks()) and self._asked < _ASKED_AT_ONCE:
                if asks == "pipe":
                    behind, self._at, self._by_first = self._at, at, True
                    first = self._chain()
                    if not self._whole_pipe:  # the code that `set -e` sees is the last one's
                        first = replace(first, fail=None, soft=first.failed)
                    ends = self._after(*before, first)
                    self._at, self._by_first = behind, False
                return self._knowing(ends, stops, until)
            before, at = (ends, stops), self._at
            shell = self._shell()
            step = self._chain()
            if self._peek() == "&":
                self._back_to(shell)
                # Nobody waits for it, so nothing here says how it ended.
                both = _either(step.shut.zero, step.shut.fail)
                step = _Ends(zero=_Way(both.did if both else {}))
            ends, stops = self._after(ends, stops, step), self._strict
            if self._peek() in (";", "&"):
                self._at += 1
        if stops and "done" in until:  # a failure ends the line, not only this time round
            return replace(ends, fail=None, left_fail=_either(ends.left_fail, ends.fail))
        return ends

    def _after(self, first: _Ends, stops: bool, then: _Ends) -> _Ends:
        """``first; then``. With *stops* the line itself ends when *first* fails."""
        left, went_on = first.left_fail, first.failed
        if stops:
            left, went_on = _either(left, first.fail), first.soft
        return _join(_Ends(None, None, first.left_zero, left), _follow(first.zero, went_on, then))

    def _asks(self) -> str:
        """Whether the next command asks how the one before it ended, ``rc=$?`` or ``if [
        $? -ne 0 ]``, or how the first of a pipe did: "pipe"."""
        at = self._at + (self._peek() == "if")
        token = self._tokens[at] if at < len(self._tokens) else None
        if not isinstance(token, int) or self._last is not None:
            return ""
        part = self._found[token if token >= 0 else ~token]
        asked = [w.partition("=")[2] for w in part.led if "=" in w] if token < 0 else []
        said = _compared(part) if token >= 0 else None
        if part.words[:1] == ("exit",) and "PIPESTATUS" in "".join(part.words[1:2]):
            return "pipe"
        for word in [said[0]] if said is not None else asked:
            if _LAST_CODE.match(word):
                return "pipe" if "PIPESTATUS" in word else "last"
        return ""

    def _knowing(self, ends: _Ends, stops: bool, until: Sequence[str]) -> _Ends:
        """The rest of the line after each way *ends* can end, for a line that asks."""
        at, names = self._at, self._names
        fail = ends.soft if stops else ends.failed
        every = _Ends(
            None, None, ends.left_zero, _either(ends.left_fail, ends.fail if stops else None)
        )
        self._asked += 1
        named, self._named = self._named, set()
        for zero, way in ((True, ends.zero), (False, fail)):
            if way is not None:
                self._at, self._names = at, dict(names)
                self._last = _Code(zero, way.codes)
                rest = self.line(*until)
                every = _join(every, _follow(_Way(way.did), None, rest))
        self._asked -= 1
        self._names = {name: code for name, code in names.items() if name not in self._named}
        self._named |= named
        return every

    def _chain(self) -> _Ends:
        """Commands joined with ``&&`` and ``||``."""
        ends = self._joined()
        while (sign := self._peek()) in ("&&", "||"):
            self._at += 1
            then = self._joined()
            ends = _both(ends, then) if sign == "&&" else _or(ends, then)
        return ends

    def _joined(self) -> _Ends:
        """A pipe of :meth:`_chain`. Where a sign follows, ``set -e`` stops nothing in it."""
        at, names, last = self._at, self._names, self._last
        ends = self._pipe()
        if self._strict and self._peek() in ("&&", "||"):
            self._at, self._names, self._last = at, names, last
            ends = self._lenient(self._pipe)
        return ends

    def _lenient(self, walk: Callable[[], _Ends]) -> _Ends:
        """What *walk* reads, where ``set -e`` stops nothing."""
        strict, self._strict = self._strict, False
        ends = walk()
        self._strict = strict
        return ends

    def _shell(self) -> tuple[bool, bool, dict[str, _Code]]:
        """What the shell has set."""
        return self._strict, self._whole_pipe, dict(self._names)

    def _back_to(self, shell: tuple[bool, bool, dict[str, _Code]]) -> None:
        """What ran since had a shell of its own."""
        self._strict, self._whole_pipe, self._names = shell[0], shell[1], dict(shell[2])

    def _pipe(self) -> _Ends:
        if self._peek() == "!":
            self._at += 1
            of_the_pipe = not self._by_first  # `PIPESTATUS` has the codes as they were
            ends = self._lenient(self._pipe)
            # `set -e` lets `! npm test` pass.
            turned = replace(ends, zero=ends.failed, fail=None, soft=ends.zero)
            return turned if of_the_pipe else ends
        by_first, self._by_first = self._by_first, False
        shell = self._shell()
        ends = self._command()
        while self._peek() == "|":
            self._at += 1
            self._back_to(shell)
            first, last = ends.shut, self._command().shut
            self._back_to(shell)
            if by_first and (ran := _either(last.zero, last.fail)) is not None:
                ends = _Ends(_beside(first.zero, ran), _beside(first.fail, ran))
            elif self._whole_pipe:
                ends = _join(
                    _follow(first.zero, None, last), _follow(None, first.fail, _failed(last, first))
                )
            else:
                ends = _follow(first.zero, first.fail, last)
        self._by_first = by_first
        return ends

    def _command(self) -> _Ends:
        token = self._take()
        if isinstance(token, int):
            return self._ran(token) if token >= 0 else self._assigned(~token)
        if token in ("(", "["):
            shell = self._shell()
            if token == "[":  # `set -e; bash -c "…"`: that one goes on after a failure
                self._back_to((False, False, {}))
            inner = self.line(")")
            self._skip(")")
            self._back_to(shell)
            return inner.shut
        if token == "{":
            inner = self.line("}")
            self._skip("}")
            return inner
        if token == "if":
            return self._if()
        if token in ("for", "while", "until"):
            asked, at = self._question("do"), self._at
            body = self.line("done")
            broken = any(self._runs(k, "break") for k in self._tokens[at : self._at])
            self._skip("done")
            if token != "until" or broken or asked.zero is None:
                return _loop(self._after(asked, False, body))
            again = self._after(replace(asked, zero=None), False, body)
            return _until(_loop(again), asked.zero)
        if token == "case":
            return self._case()
        return _NOTHING

    def _question(self, until: str) -> _Ends:
        """What stands between ``if`` and ``then``, where ``set -e`` stops nothing."""
        asked = self._lenient(lambda: self.line(until))
        self._skip(until)
        return asked

    def _runs(self, token: str | int, program: str) -> bool:
        words = self._found[token].words if isinstance(token, int) and token >= 0 else ()
        return words[:1] == (program,)

    def _if(self) -> _Ends:
        asked = self._question("then")
        then = self._branch(True, asked, "elif", "else", "fi")
        token = self._take()
        left = _Ends(None, None, asked.left_zero, asked.left_fail)
        ran = _join(left, _follow(asked.zero, None, then))
        if token == "elif":
            return _join(ran, _follow(None, asked.failed, self._if()))
        if token == "else":
            other = self._branch(False, asked, "fi")
            self._skip("fi")
            return _join(ran, _follow(None, asked.failed, other))
        # `if [ -f package.json ]; then npm test; fi` is read as having run it, unless it
        # is known that the question came false, or it is a check itself (TD-5608).
        asks = _either(asked.zero, asked.failed) or _Way()  # `if ! npm test`: its 0 has the code
        checks = any(plainly_a_check(bare(self._found[k].words)) for k in asks.codes)
        may = then.zero.did if then.zero and asked.zero and not checks else ()
        assumed = _Way({k: frozenset({_PASSED}) for k in may})
        return _join(ran, _follow(None, asked.failed, _Ends(zero=assumed)))

    def _branch(self, zero: bool, asked: _Ends, *until: str) -> _Ends:
        """What runs after the question came true or not: its first ``$?`` is the question's."""
        codes = asked.failed.codes if asked.failed is not None else frozenset[int]()
        self._last = _Code(zero, frozenset() if zero else codes)
        ends = self.line(*until)
        self._last = None
        return ends

    def _case(self) -> _Ends:
        """``case $1 in a) npm test ;; b) pytest ;; esac``: one of them has run. A single one
        is read as having run, as the ``then`` of an ``if`` is. None may have run, and the line
        goes on after one that leaves it."""
        asked, ways, clauses = self._command(), _Ends(), 0
        self._skip(";;")
        while True:
            ways, clauses = _join(ways, self.line(";;", "esac")), clauses + 1
            if self._take() != ";;":
                may = ways.zero.did if ways.zero and clauses == 1 else ()
                none = _Way({k: frozenset({_PASSED}) for k in may})
                return self._after(asked, False, _join(ways, _Ends(zero=none)))

    def _assigned(self, k: int) -> _Ends:
        """``rc=$?`` keeps a code; any other value is not known."""
        last, self._last = self._last, None
        for name, _, value in (word.partition("=") for word in self._found[k].led):
            self._named.add(name)
            self._names.pop(name, None)
            sure = self._found[k].joint not in ("&&", "||")
            if last is not None and sure and _LAST_CODE.match(value):
                self._names[name] = last
        return _NOTHING

    def _ran(self, k: int) -> _Ends:
        inner = inner_of(self._found, k)
        if not inner:
            return self._own(k)
        # `$( … )` does not inherit `set -e`, but it does `pipefail`.
        walk = _Walk(
            self._found,
            self._checks,
            self._sure,
            self._known,
            whole_pipe=self._whole_pipe,
            span=inner,
        )
        part, ends = self._found[k], walk.line().shut
        if part.words or not _assigns(part):
            return _follow(ends.zero, ends.fail, self._own(k))
        self._assigned(k)
        # `R=$(npm test)` ends with the code of the tests.
        return ends

    def _own(self, k: int) -> _Ends:
        """How the command itself ends, whatever ran in its ``$( … )``."""
        part = self._found[k]
        last, self._last = self._last, None
        if not part.words or part.words[:1] in _LOOPS:
            return _NOTHING
        program, code = part.words[0], part.words[1:2]
        if program in ("exit", "return"):
            asks = not code or _LAST_CODE.match(code[0])
            if asks and last is None:
                return _LEAVES
            kept = self._names.get((_SAVED.match(code[0]) or [""] * 2)[1]) if code else None
            if (saved := last if asks else kept) is not None:
                ended = _Way(codes=saved.codes)
                return _Ends(left_zero=ended) if saved.zero else _Ends(left_fail=ended)
            ends = _Ends(left_zero=_Way(), left_fail=_Way())
            if code[0].isdigit():
                ends = _Ends(left_zero=_Way()) if int(code[0]) == 0 else _Ends(left_fail=_Way())
            return ends
        if program in _ALWAYS_PASS:
            return _NOTHING
        if program == "false":
            return _Ends(fail=_Way())
        if program == "set":
            self._set(part.words[1:])
            return _NOTHING
        if program in _SETS_NAMES:
            gone = {word.partition("=")[0] for word in part.words[1:]}
            self._named |= gone
            self._names = {name: kept for name, kept in self._names.items() if name not in gone}
        if (said := _compared(part)) is not None:
            word, asks_failure = said
            kept = self._names.get((_SAVED.match(word) or [""] * 2)[1])
            told = last if _LAST_CODE.match(word) else kept
            if told is not None:
                yes = _Way(codes=told.codes)
                return _Ends(fail=yes) if told.zero == asks_failure else _Ends(zero=yes)
        if self._known.get(k) and program == "cd":
            return _NOTHING
        if k not in self._checks:
            return _Ends(_Way(), _Way(other=True))
        passed = _Way({k: frozenset({_PASSED})})
        if k in self._sure:
            return _Ends(zero=passed)
        failed = _Way({k: frozenset({_FAILED})}, frozenset({k}))
        known = self._known.get(k)
        return _Ends(None if known is False else passed, None if known else failed)

    def _set(self, options: Sequence[str]) -> None:
        """``set -euo pipefail``, ``set +e``."""
        for word, after in zip(options, [*options[1:], ""], strict=True):
            on = word.startswith("-")
            if not re.match(r"[-+][a-zA-Z]", word):
                continue
            if "e" in word or ("o" in word and after == "errexit"):
                self._strict = on
            if "o" in word and after == "pipefail":
                self._whole_pipe = on


def _compared(part: Part) -> tuple[str, bool] | None:
    """What ``[ $rc -ne 0 ]`` compares with 0, and whether it asks for a failure."""
    words = part.words[1:-1] if part.words[-1:] == ("]",) else part.words[1:]
    if part.words[:1] not in (("[",), ("test",)) or len(words) != 3 or words[2] != "0":
        return None
    if words[1] not in _COMPARES:
        return None
    return words[0], _COMPARES[words[1]] != ("!" in part.led)


def _turned(found: Sequence[Part], k: int) -> tuple[bool, bool]:
    """Whether the ``!`` in front of the group that starts at *k*, and the one in front of
    the command itself, turn a code round: ``if ! npm test | tail; then exit 1; fi``.

    ``! test -e old.txt`` asks whether that file is gone, so there the line's code is the
    answer."""
    part, alone = found[k], _alone(found, k)
    braces = [n + 1 for n, word in enumerate(part.led) if word == "{"]
    own = 0 if alone else max(braces, default=0)
    signs = [n for n, word in enumerate(part.led) if word == "!"]

    def turns(places: range) -> bool:
        return part.condition or any(plainly_a_check(bare(found[n].words)) for n in places)

    group = alone or any(n < own for n in signs)
    return (
        bool(signs) and group and turns(_piped(found, k, group=True)),
        not alone and any(n >= own for n in signs) and turns(_piped(found, k)),
    )


def _piped(found: Sequence[Part], k: int, *, group: bool = False) -> range:
    """The places of the pipe that command *k* begins, with what stands in its words. *k* may
    begin a loop, or be the ``!`` in front of a *group*."""
    end, left = k + 1, bool(found[k].closes)
    if group:
        at = found[k].led.index("!")
        if "{" in found[k].led[at:]:
            before = replace(found[k], led=found[k].led[:at], words=(), closes="")
            end, left = closed(found, k, len(list(signs_of(before))))
        else:
            end, left = closed(found, k + _alone(found, k))
    elif found[k].words[:1] in _LOOPS:
        end, left = closed(found, k, len(found[k].opens))
    for n in range(k + 1, len(found)):
        if n < end or found[n].depth > found[k].depth:
            continue  # in a group of the pipe, or in the words of the next command
        if left or found[n].joint != "|" or found[n].depth < found[k].depth:
            break
        end, left = closed(found, n)
    return range(inner_of(found, k).start, end)


def _alone(found: Sequence[Part], k: int) -> bool:
    """Whether *k* has no command: ``!`` or ``do`` in front of a ``(``."""
    return not (found[k].words or _assigns(found[k]) or inner_of(found, k))


def closed(
    found: Sequence[Part], k: int, outer: int = 0, *, whole: bool = False
) -> tuple[int, bool]:
    """The place after the group that begins with command *k*, inside of the first *outer*
    brackets there, or after the *whole* line, and whether a group ends there that began
    before."""
    open_now: list[str] = []
    left = False
    for n in range(k, len(found)):
        for sign in list(signs_of(found[n]))[outer if n == k else 0 :]:
            if sign in OPENS:
                open_now.append(sign)
            elif open_now and not (sign == ")" and open_now[-1] == "case"):
                open_now.pop()
            else:
                left = left or not open_now
        if not (open_now or whole):
            return n + 1, left
    return len(found), left


def signs_of(part: Part) -> Iterator[str]:
    """What *part* begins and ends, as it stands there: ``(``, ``if``, ``done``. The ``)``
    behind a pattern of a ``case`` is among it."""
    yield from part.opens
    yield from (word for word in _led(part) if word in OPENS or word in CLOSES)
    if part.words[:1] in _LOOPS:
        yield part.words[0]
    yield from part.closes


def _led(part: Part) -> tuple[str, ...]:
    """The words in front of it, without a ``{`` that is among what it opens. In
    ``do { npm test; }`` it is not, and in a script that ``docker`` runs, the word for that
    place stands before it."""
    if not part.opens.endswith("{") or "{" not in part.led:
        return part.led
    at = part.led.index("{")
    return (*part.led[:at], *part.led[at + 1 :])


def _assigns(part: Part) -> bool:
    """Whether it is ``x=1`` or ``> log``, a command without a program."""
    empties = bool(part.targets) and not {"fi", "done"} & set(part.led)
    return not part.words and (empties or any("=" in word for word in part.led))


def inner_of(found: Sequence[Part], k: int) -> range:
    """The places of the commands in the ``$( … )`` of command *k*: right before it."""
    start = k
    while start and found[start - 1].depth > found[k].depth:
        start -= 1
    return range(start, k)


def line_tokens(found: Sequence[Part], span: range) -> list[str | int]:
    """The line as signs, brackets, keywords, and commands by their place. Each clause of a
    ``case`` begins with ``;;``, and its pattern is left out.

    Of *span* only the commands as deep as its last: each reads its own inner ones.
    """
    if not span:
        return []
    last = span[-1]
    places = [k for k in span if found[k].depth == found[last].depth]
    tokens: list[str | int] = []
    #: What is open, and how many tokens stood there then.
    open_now: list[tuple[str, int]] = []
    held = False
    for k in places:
        part = found[k]
        if k != places[0] and not held:
            tokens.append(part.joint or ";")
        of_group, own = _turned(found, k)
        held = of_group and _alone(found, k)
        tokens += part.opens
        led = _led(part)
        for n, word in enumerate(led):
            turns = word == "!" and (of_group if held or "{" in led[n:] else own)
            if word in KEYWORDS or word == "{" or turns:
                tokens.append(word)
        if part.words[:1] in _LOOPS and not held:
            tokens.append(part.words[0])
        if inner_of(found, k) or (part.words and part.words[0] != "for"):
            tokens.append(k)
        elif not held and _assigns(part):
            tokens.append(~k)  # `x=1` is a command that ends with 0
        for sign in signs_of(part):
            if sign in OPENS:
                open_now.append((sign, len(tokens)))
                continue
            of_case, begun = open_now[-1] if open_now else ("", 0)
            if sign == ")" and of_case == "case":
                # `;; b | c)`: the pattern is no command.
                while len(tokens) > begun and tokens.pop() != ";":
                    pass
                tokens.append(";;")
                continue
            del open_now[-1:]
            if sign in (")", "}"):
                tokens.append(sign)
    if found[last].background:
        tokens.append("&")
    return tokens


def _either(*ways: _Way | None) -> _Way | None:
    real = [way for way in ways if way is not None]
    if not real:
        return None
    places = {k for way in real for k in way.did}
    skipped = frozenset({_SKIPPED})
    return _Way(
        {k: frozenset[str]().union(*(way.did.get(k, skipped) for way in real)) for k in places},
        frozenset[int]().union(*(way.codes for way in real)),
        any(way.other for way in real),
    )


def _join(one: _Ends, two: _Ends) -> _Ends:
    return _Ends(
        _either(one.zero, two.zero),
        _either(one.fail, two.fail),
        _either(one.left_zero, two.left_zero),
        _either(one.left_fail, two.left_fail),
        _either(one.soft, two.soft),
    )


def _follow(zero: _Way | None, fail: _Way | None, then: _Ends) -> _Ends:
    """*then*, once what ran before it had ended with *zero* or *fail*."""
    if then is _LEAVES:
        return _Ends(left_zero=zero, left_fail=fail)
    before = _either(zero, fail)
    if before is None:
        return _Ends()
    # `npm test || exit 1`: the code is the script's own, and says that the tests failed.
    told = before.codes if zero is None or fail is None else frozenset[int]()
    fails = (then.fail, then.left_fail, then.soft)
    ways = [None if way is None else before.then(way) for way in fails]
    bad, left_bad, soft = (
        way if way is None or way.codes else _Way(way.did, told, way.other and not told)
        for way in ways
    )
    good, left_good = (
        None if way is None else before.then(way) for way in (then.zero, then.left_zero)
    )
    return _Ends(good, bad, left_good, left_bad, soft)


def _both(first: _Ends, then: _Ends) -> _Ends:
    """``first && then``. ``set -e`` does not mind that *first* fails."""
    kept = _Ends(None, None, first.left_zero, first.left_fail, first.failed)
    return _join(kept, _follow(first.zero, None, then))


def _or(first: _Ends, then: _Ends) -> _Ends:
    kept = _Ends(first.zero, None, first.left_zero, first.left_fail)
    return _join(kept, _follow(None, first.failed, then))


def _beside(way: _Way | None, ran: _Way) -> _Way | None:
    """*way*, with what *ran* beside it and has no say in the code."""
    return None if way is None else _Way({**way.did, **ran.did}, way.codes, way.other)


def _failed(last: _Ends, first: _Ends) -> _Ends:
    """The end of a pipe under ``pipefail`` whose earlier command failed."""
    codes = first.fail.codes if first.fail is not None else frozenset()
    fine = None if last.zero is None else _Way(last.zero.did, codes)
    return _Ends(fail=_either(fine, last.fail))


def _until(loop: _Ends, met: _Way) -> _Ends:
    """``until npm test; do sleep 1; done`` goes on until it passes. A loop that is left
    with ``break`` is none of these."""

    def then(way: _Way | None) -> _Way | None:
        return None if way is None else _Way({**way.did, **met.did}, way.codes, way.other)

    return _Ends(
        then(loop.zero) or met, then(loop.fail), loop.left_zero, loop.left_fail, then(loop.soft)
    )


def _loop(body: _Ends) -> _Ends:
    """The code is that of the last time round; the times before it are not told."""
    if body.failed is None or body.zero is None:
        return body
    each = _either(body.zero, body.failed)
    assert each is not None

    def last(way: _Way | None) -> _Way | None:
        return None if way is None else _Way(each.did, way.codes, way.other)

    left = (body.left_zero, body.left_fail)
    return _Ends(_Way(each.did), last(body.fail), *left, last(body.soft))
