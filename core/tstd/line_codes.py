"""How each check of a command line ended, one by one (TD-5590).

A line ends with one code, and ``npm test | tail`` ends with ``tail``'s. Two things tell
what that leaves open. The shell that ran the line keeps the code of every command, and
the result says it where the line's own does not (:mod:`tstd.shell_watch`). And the line
may have printed one: ``npm test; echo "t=$?"; ls``
(:func:`tstd.check_commands.printed_codes`), which is all there is where no bash ran it.

Each is a short line with a code of its own, and is read as one. What they say goes before
what the line's code says, and helps to read that: once it is known that the lint failed,
the code of ``npm run lint && npm test`` is not that of the tests.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from .check_commands import CheckLine, CheckName, Told, printed_codes, read_line
from .line_ends import into_a_pipe, may_run
from .shell_parts import as_bash
from .shell_watch import names_of, shell_codes
from .work_checks import own_code, printed_part


@dataclass(frozen=True)
class _End:
    """How one check ended."""

    code: int
    passed: bool = False
    #: It never ran to an end of its own.
    why: str = ""


def read_run(
    command: str, code: int | None, output: str, root: Path | None
) -> tuple[CheckLine | None, int | None]:
    """The checks of *command*, which ended with *code* and gave *output*, with what is
    known of each, and the line's own code: the one it printed last, when it did."""
    said = shell_codes(output)
    if said:  # so bash ran it
        command = as_bash(command)
    read_as, own = own_code(command, code, output)
    line = read_line(read_as, root)
    if line is None or code is None:
        return line, own
    ends, known = _printed(line, command, output, root)
    never: set[CheckName] = set()
    for text, number in said:
        if number is None:
            names = map(line.same, names_of(text, root))
            never |= {name for name in names if name is not None and name not in ends}
            continue
        for its, end in _ends(read_line(as_bash(text), root), number).items():
            name = line.same(its)
            if name is None:
                continue
            ends.pop(name, None)  # the last to end stands last
            ends[name] = end
            stands = [k for k, check in line.checks.items() if check == name]
            known = {k: ok for k, ok in known.items() if k not in stands}
            if len(stands) == 1:
                known[stands[0]] = end.passed
    if not ends and not never:
        return line, own
    told = _told(line, ends, frozenset(never - ends.keys()))
    return replace(line, known={**line.known, **known}, told=told), own


def failed_into_a_pipe(command: str, code: int, output: str, root: Path | None) -> bool:
    """Whether a check of *command* failed in front of a pipe, as far as is known of it: then
    the 0 of ``npm test | tail -5`` is ``tail``'s (TD-5608)."""
    line, _ = read_run(command, code, output, root)
    if line is None or line.told is None:
        return False
    return any(line.checks.get(k) in line.told.failed for k in into_a_pipe(line.found))


def _ends(line: CheckLine | None, code: int) -> dict[CheckName, _End]:
    """What *code* says of the checks of a short line."""
    if line is None or not line.found:
        return {}
    said = line.read(code)
    return {
        **dict.fromkeys(said.passed, _End(code, passed=True)),
        **dict.fromkeys(said.failed, _End(code)),
        **dict.fromkeys(said.unended, _End(code, why=said.why)),
    }


def _printed(
    line: CheckLine, command: str, output: str, root: Path | None
) -> tuple[dict[CheckName, _End], dict[int, bool]]:
    """What the codes that *command* printed say of its checks, by name, and by place
    whether each ended with 0."""
    known: dict[int, bool] = {}
    ends: dict[CheckName, tuple[int, _End]] = {}
    for part, number in printed_codes(command, printed_part(output)):
        before = read_line(part, root)
        said = _ends(before, number)
        failed = [name for name, end in said.items() if not end.passed]
        for name, end in said.items():
            at = max(k for k, check in before.checks.items() if check == name) if before else 0
            ends.pop(name, None)
            ends[name] = at, end
            if end.passed or failed == [name]:
                known[at] = end.passed
    # A later run of the same check hid its code, so the one before it says nothing.
    last = {check: k for k, check in sorted(line.checks.items())}
    return {name: end for name, (at, end) in ends.items() if last.get(name) == at}, known


def _instead_of(line: CheckLine, name: CheckName) -> frozenset[CheckName]:
    """The checks that *line* runs only when *name* has failed: the ``pytest`` of ``npm test
    || pytest``, which may be the right way to run the same tests."""
    passed = {k: True for k, check in line.checks.items() if check == name}
    ran = may_run(line.found, line.checks, {**line.known, **passed})
    return line.names - {line.checks[k] for k in ran}


def _told(line: CheckLine, ends: dict[CheckName, _End], never: frozenset[CheckName]) -> Told:
    """What *ends* say together, in the order the checks ended, and *never* of the others."""
    passed: set[CheckName] = set()
    failed: dict[CheckName, int] = {}
    unended: dict[CheckName, str] = {}
    passed_instead: set[CheckName] = set()
    for name, end in ends.items():
        if end.passed:
            passed.add(name)
            # In `npm test; npm run lint | tail` the lint says nothing of the tests (TD-5608).
            passed_instead |= {bad for bad in failed if name in _instead_of(line, bad)}
        elif end.why:
            unended[name] = end.why
        else:
            failed[name] = end.code
    return Told(frozenset(passed), failed, unended, frozenset(passed_instead), never)
