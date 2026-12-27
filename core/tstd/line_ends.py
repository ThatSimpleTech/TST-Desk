"""Which commands of a shell line its exit code speaks for (TD-5521).

``npm run build && npm test`` ends with 0 only when both passed.
``npm test | tail`` ends with ``tail``'s code and ``npm test || echo failed``
with 0, whatever the tests did. Reading the last command is not enough: a group,
``|| exit 1``, ``set -e``, a saved ``$?`` or a result the line collects by itself
(``npm test || fail=1; exit $fail``) each change whose code it is. So the line is
walked as the shell walks it, and for every way it can end it is kept what each
command had done by then.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace

from .command_runners import bare
from .plain_checks import plainly_a_check
from .shell_parts import Part

#: What a command had done when the line ended.
_PASSED, _FAILED, _SKIPPED = "passed", "failed", "skipped"

_KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "while", "until", "do", "done"})
#: Programs that only ever end with 0.
_ALWAYS_PASS = frozenset({":", "echo", "printf", "true"})
#: ``exit $rc``, where the line saved ``rc=$?`` earlier.
_SAVED = re.compile(r"^\$\{?([A-Za-z_]\w*)\}?$")
_LAST_CODE = re.compile(r"^(\$\?|\$\{?PIPESTATUS\[0\]\}?)$")
#: A number that a variable takes to say that something failed.
_FAILS = re.compile(r"^[1-9][0-9]*$")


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

    @property
    def shut(self) -> _Ends:
        """As a subshell, which is all that an ``exit`` in it leaves."""
        return _Ends(_either(self.zero, self.left_zero), _either(self.fail, self.left_fail))


_NOTHING = _Ends(zero=_Way())
#: ``exit $?``: it leaves with the code of what ran before it.
_LEAVES = _Ends(left_zero=_Way(), left_fail=_Way())


def line_end(
    found: Sequence[Part], checks: Collection[int], code: int, *, sure: Collection[int] = ()
) -> LineEnd:
    """What *code* says of *checks*, places in *found*. Those in *sure* did not fail."""
    sets = [part.words[1:] for part in found if part.words[:1] == ("set",) and not part.depth]

    def walk(kept: Sequence[Part], whole_pipe: bool = False) -> _Ends:
        walked = _Walk(
            kept,
            checks,
            sure,
            strict=any(re.match(r"-[a-z]*e", word) for words in sets for word in words),
            whole_pipe=whole_pipe or any("pipefail" in words for words in sets),
        )
        return walked.line().shut

    every = frozenset(checks)
    collected = _with_the_collected_code(found)
    if collected is not None:
        ends = walk(collected)
        way = ends.zero if code == 0 else ends.fail
        # The line went on after the check that failed, and says no more of the rest.
        unread = every - way.did.keys() if way is not None and code else frozenset[int]()
    else:
        kept, whole_pipe = _with_the_saved_code(found)
        ends = walk(kept, whole_pipe)
        way = ends.zero if code == 0 else ends.fail
        unread = every - {k for k, part in enumerate(kept) if k in every and part is found[k]}
    if way is None:
        return LineEnd(frozenset(), frozenset(), every)
    did = {**way.did, **dict.fromkeys(unread, frozenset({_FAILED}))}
    failed = way.codes if code else frozenset[int]()
    return LineEnd(
        passed=frozenset(k for k, what in did.items() if what == {_PASSED}) - failed,
        failed=failed,
        hidden=frozenset(k for k, what in did.items() if _FAILED in what) - failed,
        unsure=frozenset(k for k in failed if way.other and _PASSED in did.get(k, ())),
    )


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
    for k, part in enumerate(found):
        value = next((w.partition("=")[2] for w in part.led if _sets(w, saved.group(1))), None)
        if any(_sets(word, saved.group(1)) for word in part.words):  # `export fail=1`
            return None
        if value is None or part.words or part.depth:
            continue
        if not started:
            if value != "0" or part.joint == "||" or _KEYWORDS & set(part.led):
                return None
            started = True
        elif _FAILS.match(value) or (value == "$?" and part.joint == "||"):
            led = tuple(word for word in part.led if word in _KEYWORDS)
            kept[k] = replace(part, words=("exit", "1"), led=led)
        else:
            return None
    kept[-1] = replace(found[-1], words=("exit", "0"))
    return kept if started else None


def _sets(word: str, name: str) -> bool:
    return word.partition("=")[0] == name and "=" in word


def _with_the_saved_code(found: Sequence[Part]) -> tuple[Sequence[Part], bool]:
    """``npm test > log; rc=$?; tail log; exit $rc`` as ``npm test > log; exit $?``.

    And whether the code is that of a pipe's first command, not of its last.
    """
    last = found[-1].words if found else ()
    if last[:1] != ("exit",) or len(last) != 2:
        return found, False
    saved = _SAVED.match(last[1])
    if saved is None:
        return found, "PIPESTATUS" in last[1]
    for k in range(len(found) - 2, 0, -1):
        for word in () if found[k].depth else found[k].led:
            name, _, value = word.partition("=")
            if name == saved.group(1) and _LAST_CODE.match(value):
                leave = Part(("exit", "$?"), ";")
                return [*found[:k], leave], "PIPESTATUS" in value
    return found, False


class _Walk:
    """Reads the parts of a line as the shell's own grammar puts them together.

    What it cannot place, a stray bracket say, it leaves out.
    """

    def __init__(
        self,
        found: Sequence[Part],
        checks: Collection[int],
        sure: Collection[int],
        *,
        strict: bool,
        whole_pipe: bool,
        span: range | None = None,
    ) -> None:
        self._found = found
        self._checks = checks
        self._sure = sure
        self._strict = strict
        self._whole_pipe = whole_pipe
        self._tokens = list(_tokens(found, range(len(found)) if span is None else span))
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
        ends = _NOTHING
        while (token := self._peek()) is not None and token not in until:
            step = self._chain()
            if self._peek() == "&":
                # Nobody waits for it, so nothing here says how it ended.
                both = _either(step.shut.zero, step.shut.fail)
                step = _Ends(zero=_Way(both.did if both else {}))
            ends = self._after(ends, step)
            if self._peek() in (";", "&"):
                self._at += 1
        return ends

    def _after(self, first: _Ends, then: _Ends) -> _Ends:
        """``first; then``."""
        if self._strict:
            return _both(first, then, stops=True)
        went_on = _follow(first.zero, first.fail, then)
        return _join(_Ends(None, None, first.left_zero, first.left_fail), went_on)

    def _chain(self) -> _Ends:
        """Commands joined with ``&&`` and ``||``."""
        ends = self._pipe()
        while (sign := self._peek()) in ("&&", "||"):
            self._at += 1
            then = self._pipe()
            ends = _both(ends, then) if sign == "&&" else _or(ends, then)
        return ends

    def _pipe(self) -> _Ends:
        ends = self._command()
        while self._peek() == "|":
            self._at += 1
            first, last = ends.shut, self._command().shut
            if self._whole_pipe:
                ends = _join(
                    _follow(first.zero, None, last), _follow(None, first.fail, _failed(last, first))
                )
            else:
                ends = _follow(first.zero, first.fail, last)
        return ends

    def _command(self) -> _Ends:
        token = self._take()
        if isinstance(token, int):
            return self._ran(token)
        if token == "(":
            inner = self.line(")")
            self._skip(")")
            return inner.shut
        if token == "{":
            inner = self.line("}")
            self._skip("}")
            return inner
        if token == "!":
            turned = self._command()
            return replace(turned, zero=turned.fail, fail=turned.zero)
        if token == "if":
            return self._if()
        if token in ("for", "while", "until"):
            asked = self.line("do")
            self._skip("do")
            body = self.line("done")
            self._skip("done")
            return _loop(self._after(asked, body))
        return _NOTHING

    def _if(self) -> _Ends:
        asked = self.line("then")
        self._skip("then")
        then = self.line("elif", "else", "fi")
        token = self._take()
        left = _Ends(None, None, asked.left_zero, asked.left_fail)
        ran = _join(left, _follow(asked.zero, None, then))
        if token == "elif":
            return _join(ran, _follow(None, asked.fail, self._if()))
        if token == "else":
            other = self.line("fi")
            self._skip("fi")
            return _join(ran, _follow(None, asked.fail, other))
        # `if [ -f package.json ]; then npm test; fi` is read as having run it.
        assumed = _Way({k: frozenset({_PASSED}) for k in then.zero.did} if then.zero else {})
        return _join(ran, _follow(None, asked.fail, _Ends(zero=assumed)))

    def _ran(self, k: int) -> _Ends:
        inner = _inner(self._found, k)
        if not inner:
            return self._own(k)
        # `$( … )` does not inherit `set -e`, but it does `pipefail`.
        walk = _Walk(
            self._found,
            self._checks,
            self._sure,
            strict=False,
            whole_pipe=self._whole_pipe,
            span=inner,
        )
        part, ends = self._found[k], walk.line().shut
        if part.words or not _assigns(part):
            return _follow(ends.zero, ends.fail, self._own(k))
        # `R=$(npm test)` ends with the code of the tests.
        return _Ends(ends.fail, ends.zero) if _turned(part) else ends

    def _own(self, k: int) -> _Ends:
        """How the command itself ends, whatever ran in its ``$( … )``."""
        part = self._found[k]
        if not part.words or part.words[0] == "for":
            return _NOTHING
        program, code = part.words[0], part.words[1:2]
        if program in ("exit", "return"):
            if not code or _LAST_CODE.match(code[0]):
                return _LEAVES
            ends = _Ends(left_zero=_Way(), left_fail=_Way())
            if code[0].isdigit():
                ends = _Ends(left_zero=_Way()) if int(code[0]) == 0 else _Ends(left_fail=_Way())
            return ends
        if program in _ALWAYS_PASS:
            return _NOTHING
        if program == "false":
            return _Ends(fail=_Way())
        if k not in self._checks:
            return _Ends(_Way(), _Way(other=True))
        passed = _Way({k: frozenset({_PASSED})})
        if k in self._sure:
            return _Ends(zero=passed)
        failed = _Way({k: frozenset({_FAILED})}, frozenset({k}))
        return _Ends(failed, passed) if _turned(part) else _Ends(passed, failed)


def _turned(part: Part) -> bool:
    """``if ! npm test; then exit 1; fi``, wherever it stands; ``! test -e old.txt`` asks
    whether that file is gone, so there the line's code is the answer."""
    return "!" in part.led and (part.condition or plainly_a_check(bare(part.words)))


def _turns_a_group(found: Sequence[Part], k: int) -> bool:
    """Whether *k* is the ``!`` in front of a group, as :func:`_turned` reads one in front
    of a command: ``if ! (cd web && npm test); then exit 1; fi``."""
    part = found[k]
    if "!" not in part.led or part.words or _assigns(part) or _inner(found, k):
        return False
    group = range(k + 1, _closed(found, k + 1))
    return part.condition or any(plainly_a_check(bare(found[n].words)) for n in group)


def _closed(found: Sequence[Part], k: int) -> int:
    """The place after the group that begins with command *k*."""
    open_now = 0
    for n in range(k, len(found)):
        open_now += len(found[n].opens) - len(found[n].closes)
        if open_now <= 0:
            return n + 1
    return len(found)


def _assigns(part: Part) -> bool:
    return any("=" in word for word in part.led)


def _inner(found: Sequence[Part], k: int) -> range:
    """The places of the commands in the ``$( … )`` of command *k*: right before it."""
    start = k
    while start and found[start - 1].depth > found[k].depth:
        start -= 1
    return range(start, k)


def _tokens(found: Sequence[Part], span: range) -> Iterator[str | int]:
    """The line as signs, brackets, keywords, and commands by their place.

    Of *span* only the commands as deep as its last: each reads its own inner ones.
    """
    if not span:
        return
    last = span[-1]
    places = [k for k in span if found[k].depth == found[last].depth]
    turned = False
    for k in places:
        part = found[k]
        if k != places[0] and not turned:
            yield part.joint or ";"
        turned = _turns_a_group(found, k)
        yield from part.opens
        yield from (word for word in part.led if word in _KEYWORDS)
        if turned:
            yield "!"
        elif part.words[:1] == ("for",):
            yield "for"
            if _inner(found, k):
                yield k
        elif part.words or _inner(found, k):
            yield k
        elif _assigns(part):
            yield ""  # `x=1` is a command that ends with 0
        yield from part.closes
    if found[last].background:
        yield "&"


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
    ways = [None if way is None else before.then(way) for way in (then.fail, then.left_fail)]
    bad, left_bad = (
        way if way is None or way.codes else _Way(way.did, told, way.other and not told)
        for way in ways
    )
    good, left_good = (
        None if way is None else before.then(way) for way in (then.zero, then.left_zero)
    )
    return _Ends(good, bad, left_good, left_bad)


def _both(first: _Ends, then: _Ends, *, stops: bool = False) -> _Ends:
    """``first && then``; with *stops* the line itself ends when *first* fails."""
    fail, left = first.fail, first.left_fail
    if stops:
        fail, left = None, _either(fail, left)
    return _join(_Ends(None, fail, first.left_zero, left), _follow(first.zero, None, then))


def _or(first: _Ends, then: _Ends) -> _Ends:
    kept = _Ends(first.zero, None, first.left_zero, first.left_fail)
    return _join(kept, _follow(None, first.fail, then))


def _failed(last: _Ends, first: _Ends) -> _Ends:
    """The end of a pipe under ``pipefail`` whose earlier command failed."""
    codes = first.fail.codes if first.fail is not None else frozenset()
    fine = None if last.zero is None else _Way(last.zero.did, codes)
    return _Ends(fail=_either(fine, last.fail))


def _loop(body: _Ends) -> _Ends:
    """The code is that of the last time round; the times before it are not told."""
    if body.fail is None or body.zero is None:
        return body
    each = _either(body.zero, body.fail)
    assert each is not None
    zero, fail = _Way(each.did), _Way(each.did, body.fail.codes, body.fail.other)
    return _Ends(zero, fail, body.left_zero, body.left_fail)
