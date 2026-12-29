"""What a line's code says of its checks, held against what bash did with it (TD-5580)."""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tstd.check_commands import Told, read_line
from tstd.checks_gone import checks_gone
from tstd.job_checks import JobChecks
from tstd.line_ends import _arms, _shells
from tstd.look_only import looks_only
from tstd.session import Session
from tstd.shell_parts import parts
from tstd.tools.results import ToolResult

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

#: Two stand-ins for checks: each writes its name and ends with the code it is given.
CHECKS = {"pytest": ("pytest",), "npm test": ("npm", "test")}

#: Lines whose code tells of both checks, or of the one they run, whatever each ended with.
TOLD = [
    # A script that the shell reads from the text below it.
    "bash <<'EOF'\nnpm test\nEOF",
    "bash -s <<'EOF'\nset -e\nnpm test\necho ok\nEOF",
    "bash -e <<EOF\nnpm test\necho ok\nEOF",
    "bash -euo pipefail <<EOF\nnpm test | cat\necho ok\nEOF",
    "set -e; bash -ec 'npm test; ls'",
    "bash -o pipefail -c 'npm test | cat'",
    # A function of the line's own runs what its body says.
    'run() { "$@"; }; run npm test && run pytest',
    'set -e; run() { echo "+ $*"; "$@"; }; run npm test; run pytest',
    "check() { npm test || exit 1; }; check; ls",
    "check() { npm test || return 1; pytest; }; check",
    'function run { "$@"; }; if ! run npm test; then exit 1; fi',
    'step() { echo "== $1"; shift; "$@"; }; step tests npm test && step more pytest',
    'bad=0; run() { "$@" || bad=1; }; run npm test; run pytest; exit $bad',
    'npm() { command npm "$@"; }\nnpm test',
    'fail() { echo "$1"; exit 1; }; npm test || fail bad; ls',
    'run() { x=$("$@") || exit 1; echo "$x"; }; run npm test; run pytest',
    "bash <<'EOF'\nnpm test\nexit $?\nEOF",
    "bash <<EOF && pytest\nnpm test\nEOF",
    "sh <<-EOF\n\tnpm test\n\tEOF",
    # A code that is asked for, at once or from the name it was kept in.
    "npm test; if [ $? -ne 0 ]; then exit 1; fi",
    "npm test\nif [ $? -ne 0 ]; then echo bad; exit 1; fi\npytest",
    "npm test; if [ $? -eq 0 ]; then echo good; else exit 1; fi",
    "npm test; [ $? -eq 0 ] || exit 1",
    "npm test; rc=$?; echo done; [ $rc -eq 0 ]",
    "npm test; a=$?; pytest; b=$?; [ $a -eq 0 ] && [ $b -eq 0 ]",
    "npm test | cat; [ ${PIPESTATUS[0]} -eq 0 ]",
    "npm test; rc=$?; if ((rc != 0)); then exit $rc; fi; pytest",
    # The code was kept once more, in a branch that may not have run (TD-5605).
    "npm test; rc=$?; if [ $rc -eq 0 ]; then pytest; rc=$?; fi; exit $rc",
    "npm test; rc=$?\nif [ $rc -eq 0 ]; then\n  pytest || rc=$?\nfi\necho done\nexit $rc",
    "npm test; rc=$?; pytest || rc=$?; exit $rc",
    "npm test; rc=$?; if [ $rc -eq 0 ]; then pytest | cat; rc=${PIPESTATUS[0]}; fi; exit $rc",
    "npm test | cat; rc=${PIPESTATUS[0]}; if [ $rc -eq 0 ]; then pytest; rc=$?; fi; exit $rc",
    "npm test | cat; exit ${PIPESTATUS[0]}",
    "npm test; rc=$?; [ $rc -eq 0 ] && pytest || rc=$?; echo done; exit $rc",
    "if npm test; then rc=0; else rc=$?; fi; exit $rc",
    "if npm test; then pytest; rc=$?; else rc=$?; fi; exit $rc",
    "for i in 1 2; do npm test; rc=$?; [ $rc -eq 0 ] && break; done; exit $rc",
    "if ! npm test; then exit 1; fi; pytest",
    # `set -e` ends the line, but not for what stands before `&&`.
    "set -e; npm test; pytest",
    "set -e\nfor d in a b; do npm test; done",
    "until npm test; do exit 1; done",
    "files=(a b); npm test ${files[@]}",
    # What stays in the shell that set it (TD-5605).
    "(npm test; rc=$?; exit $rc)",
    "{ npm test; rc=$?; }; exit $rc",
    "npm test; rc=$?; (rc=0); exit $rc",
    "npm test; rc=$?; { rc=0; } | cat; exit $rc",
    "bash -c 'fail=0; npm test || fail=1; exit $fail'",
    "fail=0; for t in a b; do npm test || fail=1; done; exit $fail",
    "set -e; bash -c 'npm test'; echo ok",
    "set -e; (npm test; echo ok)",
    "set -o pipefail; (npm test | cat)",
    # The same in a clause, a function, a group behind a word of the shell's (TD-5571).
    "fail=0; case x in x) npm test || fail=1;; esac; exit $fail",
    "fail=0; f() { npm test || fail=1; }; f; exit $fail",
    "fail=0; for i in 1 2; do { npm test || fail=1; }; done; exit $fail",
    "bash -euo pipefail -c 'npm test; rc=$?; exit $rc'",
]
#: Lines whose code says of no check that it passed: they have an ``eval``, a ``return``
#: outside a function, or a function whose end can't be told (TD-5608).
UNCLEAR = [
    "npm test || return 1; pytest",
    "npm test || return 1",
    "npm test; return 0",
    "npm test || { ls; return 1; }; pytest; ls",
    "set -e; (npm test || return 0; pytest); ls",
    "bash -c 'npm test || return 1; ls'",
    "bash <<'SH'\nnpm test || return 1\npytest\nSH",
    "if ! npm test; then return 1; fi; pytest",
    "eval 'npm test'",
    "eval npm test && pytest",
    "eval 'npm test'; pytest",
    "eval 'npm test &'; pytest",
    "eval 'npm test || return 1'; pytest",
    "eval 'set -e'; npm test; echo ok",
    "fail=0; eval 'npm test || fail=1'; exit $fail",
    'c="npm test"; eval "$c"; pytest',
    'eval "$(echo x=1)"; npm test',
    "bash -c 'eval \"npm test\"'",
    'run() { eval "$1"; }; run "npm test"',
    # What leaves the function and what leaves the line, in one.
    "check() { npm test || return 1; exit 0; }; check; pytest",
    "check() { npm test && return 0; exit 1; }; check",
    "check() { ls gone || exit 0; npm test; return $?; }; check",
    # Which of the two runs, and whether it is there at all.
    "check() { ls; }; check() { npm test; }; check",
    "ls gone || check() { npm test; }; check",
    "if ls gone; then check() { npm test; }; fi; check; true",
    # A trap has the last word.
    "trap 'exit 0' EXIT; npm test",
    "trap 'ls; exit 0' EXIT; set -e; npm test; pytest",
    "bye() { ls; exit 0; }; trap bye EXIT; npm test",
]
#: Lines that hide something: what is said must be true, whatever each check ended with.
HIDING = [
    "bash <<'EOF'\nnpm test\nexit 0\nEOF",
    "bash <<'EOF'\npytest\nnpm test\nEOF",
    "bash <<EOF\nnpm test\nexit $?\nEOF",
    "bash -c 'npm test; exit 0' && pytest",
    "npm test; if [ $? -ne 0 ]; then echo bad; fi",
    "npm test; pytest; if [ $? -ne 0 ]; then exit 1; fi",
    "npm test; echo done; if [ $? -ne 0 ]; then exit 1; fi",
    "npm test; rc=$?; rc=0; exit $rc",
    "set -e; npm test && pytest; echo ok",
    "set -e; { npm test; pytest; } && echo ok",
    "set -e; (npm test; pytest) || exit 1",
    "set -e; for d in a b; do npm test; pytest; done && echo ok",
    "(set -e; npm test; pytest); echo ok",
    "(set -e; true); npm test; pytest",
    "set -e; for i in 1 2; do npm test && break; done",
    "set -e; ! npm test; pytest",
    "! npm test",
    "npm test; ! npm test",
    "npm test | cat; [ $? -eq 0 ]",
    "n=0; until npm test; do n=1; break; done",
    # The question is a check, and no reason to take the branch for run (TD-5608).
    "set -e; if npm test; then npm test; fi; exit $?",
    "if npm test; then pytest; fi",
    "npm run lint; pytest; if ! npm test; then pytest; fi; ls",
    # `set -e` sees the 0 of `tail`, and the line goes on after a kept failure.
    "set -e; npm test | tail; rc=${PIPESTATUS[0]}; pytest; rc=$?; exit $rc",
    "set -e; npm test | tail; rc=${PIPESTATUS[0]}; pytest && rc=$?; exit $rc",
    "for i in 1 2; do if ls .; then pytest; rc=$?; npm test; elif npm test; then rc=$?; fi; done;"
    " exit $rc",
    # The last time round kept nothing.
    "rc=0; for i in 1 2; do rc=0; npm test && rc=$?; done; exit $rc",
    # A name that was set in a shell of its own is not known outside (TD-5605).
    "bash <<'EOF'\nnpm test; rc=$?\nEOF\nexit $rc",
    "(npm test; rc=$?); exit $rc",
    "{ npm test; rc=$?; } | cat; exit $rc",
    "{ npm test; rc=$?; } & wait; exit $rc",
    "npm test; rc=$?; bash -c 'exit $rc'",
    "fail=0; (npm test || fail=1); exit $fail",
    "fail=0; bash -c 'npm test || fail=1'; exit $fail",
    "fail=0; echo a | while read f; do npm test || fail=1; done; exit $fail",
    "fail=0; for t in a b; do { npm test || fail=1; } & done; wait; exit $fail",
    # What kept the last code may not have run.
    "npm test && rc=$?; echo done; exit $rc",
    "npm test || rc=$?; pytest || rc=$?; if [ -d . ]; then ! pytest; rc=$?; fi; exit $rc",
    "if [ -d . ]; then npm test; rc=$?; fi; if [ -d . ]; then pytest; rc=$?; fi; exit $rc",
    "npm test; rc=$?; if [ -f gone ]; then pytest; rc=$?; fi; exit $rc",
    "npm test; rc=$?; if [ -d . ]; then pytest; rc=$?; fi; exit $rc",
    "if npm test; then true; rc=$?; elif [ -d . ]; then pytest; rc=$?; fi; exit $rc",
    "true; rc=$?; if [ -d . ]; then npm test; rc=$?; fi; pytest; exit $rc",
    "true; rc=$?; if [ -d . ]; then npm test; rc=$?; pytest; fi; exit $rc",
    "for i in 1 2; do if npm test; then rc=0; break; else rc=$?; fi; done; exit $rc",
    # Nor does a shell that the line starts have its `set -e` and `pipefail`.
    "set -o pipefail; timeout 60 bash -c 'npm test 2>&1 | cat'",
    "set -e; bash -c 'npm test; echo done'",
    "set -e; bash <<'EOF'\nnpm test\necho done\nEOF",
    "set -euo pipefail\nbash <<'EOF'\nnpm test | cat\nEOF\npytest",
    "bash -c 'set -e; true'; npm test; pytest",
    # `!` turns the code of the whole pipe, or group, that it stands in front of.
    "! npm test | pytest",
    "if ! npm test | pytest; then exit 1; fi",
    "set -o pipefail; ! npm test | pytest",
    "set -eo pipefail; if ! npm test | pytest; then false; fi && npm test; ls",
    "! (npm test; ls) | pytest",
    "! { npm test; pytest; }",
    "! { ! npm test; pytest; }",
    "if ! { npm test && pytest; }; then exit 1; fi",
    "! x=$(npm test); pytest",
    "set -e; ! x=$(npm test)",
    "(! npm test) | pytest",
    "! for i in 1 2; do npm test; done; pytest",
    "set -e; case x in x) npm test; ls;; esac || true",
    "set -e; ! case x in x) npm test; ls;; esac; ls",
    "set -e; case x in x) ! case x in x) npm test; ls;; esac;; esac; ls",
    "case a in a) npm test;; b) pytest;; esac",
    # A script has none of the options of the line it stands in.
    "set -e; bash -c 'npm test; pytest'",
    "set -e; bash -c 'npm test && pytest'",
    "set -o pipefail; bash -s <<'SH'\nnpm test | cat\nSH",
    "set -e; eval 'npm test; pytest'",
    "timeout 60 bash -c 'npm test || { ls; exit 1; }'; ls",
    "bash -euo pipefail -c 'npm test || true'",
    "bash -euo pipefail <<'SH'\nnpm test || true\nSH",
    "bash -eo pipefail -c 'npm test | cat; pytest && ls; ls'",
    "bash -o pipefail -c 'npm test; pytest | cat'",
    "set -o pipefail; ! { ls; } | npm test | cat",
    "set -o pipefail; ! (cd . && ls) | cat | npm test",
    "set -o pipefail; ! { (ls) | cat; ls; } | npm test",
    'run() { echo "+ $*"; "$@"; }; run npm test; run pytest',
    "check() { npm test || { ls; exit 1; }; }; check | cat",
    'run() { "$@" > log 2>&1; echo "$1: $?"; }; run npm test',
    "check() { npm test || return 1; }; check; ls",
    'function run { x=$("$@"); echo "$x"; }; run npm test; run pytest',
    'run() { "$@" | cat; }\nrun npm test && ls',
    "inner() { npm test; ls; }; outer() { inner && pytest; }; outer",
    "check() { npm test; }; ls",
    # What a clause of a `case` or a function keeps, and in which shell (TD-5571).
    "fail=0; (case x in x) npm test || fail=1;; esac); exit $fail",
    "(case b in a) ls;; b) npm test; rc=$?;; esac); exit $rc",
    "fail=0; case x in x) (npm test || fail=1);; esac; exit $fail",
    "fail=0; case x in x) npm test || fail=1;; esac | cat; exit $fail",
    "case a in a) npm test; rc=$?;; b) pytest; rc=$?;; esac; exit $rc",
    "case b in a) npm test; rc=$?;; b) pytest; rc=$?;; esac; exit $rc",
    "npm test; rc=$?; case x in y) pytest; rc=$?;; esac; exit $rc",
    "npm test; rc=$?; case x in x) pytest; rc=$?;; esac; exit $rc",
    "npm test; rc=$?; case $rc in 0) pytest; rc=$?;; *) ls;; esac; exit $rc",
    "case x in y) exit 0;; esac; npm test; ls",
    "case x in x) exit 0;; esac; npm test",
    "npm test; case $? in 0) ls;; *) exit 1;; esac",
    "set -e; case x in x) bash -c 'npm test; ls';; esac",
    "fail=0; (f() { npm test || fail=1; }; f); exit $fail",
    "fail=0; f() { npm test || fail=1; }; f | cat; exit $fail",
    "fail=0; f() { npm test || fail=1; }; f & wait; exit $fail",
    "f() { npm test; rc=$?; return 0; }; f; exit $rc",
    'bad=0; run() { "$@" || { bad=1; return 0; }; }; run npm test; exit $bad',
    'bad=0; run() { "$@" || bad=1; }; (run npm test); run pytest; exit $bad',
    'run() { "$@"; rc=$?; }; run npm test; run pytest; exit $rc',
    "fail=0; bash -euo pipefail -c 'npm test || fail=1'; exit $fail",
    "fail=0; bash -c 'f() { npm test || fail=1; }; f'; exit $fail",
    "! bash -c 'npm test; ls'",
    "! { npm test; rc=$?; }; exit $rc",
    "if ! { npm test; rc=$?; }; then ls; fi; exit $rc",
    "! npm test; rc=$?; exit $rc",
    "! npm test | cat; exit ${PIPESTATUS[0]}",
    "npm test | cat; if [ ${PIPESTATUS[0]} -ne 0 ]; then ! pytest; fi",
    "if ! npm test | cat; then rc=1; fi; pytest; exit ${rc:-0}",
    "eval 'npm test; rc=$?'; pytest; exit $rc",
    "fail=0; for i in 1 2; do { npm test || fail=1; } | cat; done; exit $fail",
    # Without the file there is no such function, and the line goes on.
    "ls gone && fail() { exit 1; }; npm test || fail; pytest || fail; ls",
    'if ls gone; then run() { "$@" || exit 1; }; fi; run npm test; ls',
    "bash -c 'run() { \"$@\"; }; run npm test; run pytest'",
    'run() { eval "$1"; }; run "npm test | cat"',
    'each() { for i in 1 2; do "$@"; ls; done; }; each npm test',
    "case b in a) npm test;; b) pytest; ls;; esac && ls",
    "case c in a|b) npm test;; c|d) (pytest; ls) | cat;; esac",
    "! case b in a) ls;; b) npm test;; esac",
    "case z in a) npm test;; b) pytest;; esac",
    "! while npm test; do pytest; break; done | cat; ls",
    "! npm test | cat; [ ${PIPESTATUS[0]} -eq 0 ]",
    # Groups after a word of the shell's.
    "for i in 1 2; do { npm test; ls; }; done | pytest",
    "if true; then { npm test; ls; } fi; pytest",
    "while true; do { npm test; break; }; done && pytest",
    # A file that is only made is a command, which ends with 0.
    "npm test; > made",
    "(npm test) || > made; pytest",
    "(npm test)\n> made",
    "(npm test; pytest) > made",
    "npm test &> out.log; pytest",
    "(npm test; pytest) &> out.log",
]


@pytest.fixture(scope="module")
def bash(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder of programs in front of the PATH."""
    programs = tmp_path_factory.mktemp("bin")
    for name in ("npm", "pytest"):
        file = programs / name
        file.write_text(f'#!/bin/sh\necho {name} >> "$RAN"\nexit "${name}"\n', encoding="utf-8")
        file.chmod(0o755)
    return programs


def _ends(bash: Path, folder: Path, line: str) -> list[tuple[int, dict[str, bool]]]:
    """Each way *line* can end: its code, and whether each check that ran passed."""
    ways = []
    for npm, pytest_ in itertools.product(("0", "1"), repeat=2):
        ran = folder / "ran"
        ran.write_text("", encoding="utf-8")
        env = {**os.environ, "npm": npm, "pytest": pytest_, "RAN": str(ran)}
        env["PATH"] = f"{bash}{os.pathsep}{env['PATH']}"
        done = subprocess.run(["bash", "-c", line], cwd=folder, env=env, capture_output=True)
        names = set(ran.read_text(encoding="utf-8").split())
        ended = {"npm test": npm == "0", "pytest": pytest_ == "0"}
        ways.append((done.returncode, {k: v for k, v in ended.items() if k.split()[0] in names}))
    return ways


def _read(line: str, code: int) -> dict[str, set[str]]:
    found = read_line(line)
    assert found is not None
    said = found.read(code)
    ids = {word: name for name, word in CHECKS.items()}
    return {
        kind: {ids[name[:2]] for name in names if name[:2] in ids}
        for kind, names in (("passed", said.passed), ("failed", said.failed))
    }


@pytest.mark.parametrize("line", [*TOLD, *HIDING, *UNCLEAR])
def test_nothing_is_said_of_a_check_that_bash_did_not_do(
    bash: Path, tmp_path: Path, line: str
) -> None:
    for code, did in _ends(bash, tmp_path, line):
        said = _read(line, code)
        assert all(did.get(name, False) for name in said["passed"]), (code, did, said)
        # The code is that of one of these.
        assert not said["failed"] or any(not did.get(name, True) for name in said["failed"])


@pytest.mark.parametrize("line", TOLD)
def test_a_code_that_tells_is_read(bash: Path, tmp_path: Path, line: str) -> None:
    for code, did in _ends(bash, tmp_path, line):
        if code == 0:
            assert _read(line, 0)["passed"] == set(did)
        else:
            assert _read(line, code)["failed"] & {
                name for name, passed in did.items() if not passed
            }


@pytest.mark.parametrize("line", UNCLEAR)
def test_a_line_that_nobody_can_follow_says_of_no_check_that_it_passed(line: str) -> None:
    found = read_line(line)
    assert found is not None
    for code in (0, 1):
        said = found.read(code)
        assert not said.passed
        assert said.hidden or said.failed
    # What the shell that ran the line says of a check goes before that.
    told = Told(passed=found.names)
    assert replace(found, told=told).read(0).passed == found.names


@pytest.mark.parametrize(
    "line",
    [
        "check() { npm test || return 1; pytest; }; check",
        "fail() { ls; exit 1; }; npm test || fail; pytest",
        "case x in x) npm test;; esac",
        "check() { case x in x) npm test;; esac; }; check && pytest",
        "trap 'rm -f log' EXIT; npm test",
        "trap 'rc=$?; kill 0; exit $rc' EXIT; npm test",
        "grep -rn eval . | head -3; npm test",
        "echo return 0; npm test",
    ],
)
def test_a_line_that_can_be_followed_still_tells(line: str) -> None:
    found = read_line(line)
    assert found is not None
    assert ("npm", "test") in found.read(0).passed


@pytest.mark.parametrize(
    "line", ["{ npm test & }; ls", "{ ls; npm test & }; wait; ls", "f() { npm test & }; f; ls"]
)
def test_what_a_group_left_running_is_not_known(line: str) -> None:
    found = read_line(line)
    assert found is not None
    assert not found.read(0).passed


def test_the_pattern_of_a_case_ends_no_shell() -> None:
    """Its ``)`` begins a clause; the subshell around the ``case`` goes on (TD-5571)."""
    found = parts("(case b in a) ls;; b) npm test;; esac); pytest")
    assert found is not None
    inside = {part.words[:1]: shells for part, shells in zip(found, _shells(found), strict=True)}
    assert inside[("ls",)] == inside[("npm",)] == ((0, "("),)
    assert not inside[("pytest",)]
    clause = {part.words[:1]: arms for part, arms in zip(found, _arms(found), strict=True)}
    assert clause[("ls",)] != clause[("npm",)]


def test_a_function_is_known_by_what_it_runs() -> None:
    """So a run of the same tests without the function speaks for them too."""
    found = read_line('run() { echo "+ $*"; "$@"; }; run timeout 60 npm test -- --run')
    alone = read_line("npm test -- --run")
    assert found is not None and alone is not None
    assert found.names == found.plain == alone.names
    helper = read_line('log() { echo "$1"; }; npm test; log done')
    assert helper is not None and ("npm", "test") in helper.read(0).hidden


def test_functions_that_call_each_other_are_read_at_once() -> None:
    twice = "; ".join(f"f{n}() {{ f{n - 1}; f{n - 1}; }}" for n in range(1, 40))
    found = read_line(f"f0() {{ npm test; }}; {twice}; f39")
    assert found is not None and not found.read(0).passed & {("npm", "test")}
    itself = read_line("again() { npm test; again; }; again")
    assert itself is not None and ("npm", "test") in itself.read(0).hidden


def test_a_file_that_is_not_there_was_not_asked_for_nothing(tmp_path: Path) -> None:
    """``if [ -f package.json ]; then npm test; fi`` ran no tests where there is none."""
    line = "if [ -f package.json ]; then npm test; fi"
    there = read_line(line, tmp_path)
    assert there is not None
    assert not there.read(0).passed
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    there = read_line(line, tmp_path)
    assert there is not None
    assert there.read(0).passed == {("npm", "test")}


def test_a_file_the_line_makes_itself_may_have_been_there(tmp_path: Path) -> None:
    line = "touch lock; if [ -f lock ]; then npm test; fi; rm lock"
    found = read_line(line, tmp_path)
    assert found is not None
    assert not found.known


def test_the_folder_of_a_question_is_there(tmp_path: Path) -> None:
    """The ``cd`` of ``if cd web && ! npm test`` could have failed too, unless web is there."""
    line = "if cd web && ! npm test; then exit 1; fi"
    (tmp_path / "web").mkdir()
    found = read_line(line, tmp_path)
    assert found is not None
    assert found.read(0).passed == {("cd", "web", "npm", "test")}


@pytest.mark.parametrize("command", ["git commit -m 'Don't cut'", "echo it's done"])
def test_a_wrong_quote_does_not_make_a_check(command: str) -> None:
    assert read_line(command) is None


def test_a_script_named_ci_is_no_install() -> None:
    found = read_line("yarn ci")
    assert found is not None
    assert found.read(1).failed == {("yarn", "ci")}
    assert read_line("npm ci") is None
    assert read_line("yarn install --immutable") is None


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("python3 -munittest", ("unittest",)),
        ("python3 -um unittest shop.tests", ("unittest", "shop.tests")),
        ("python3 < check.py", ("python", "check.py")),
        ("python3 -mpytest tests", ("pytest", "tests")),
    ],
)
def test_other_spellings_of_a_check(command: str, name: tuple[str, ...]) -> None:
    found = read_line(command)
    assert found is not None
    assert found.names == {name}


def test_names_that_only_the_program_reads_are_no_lost_files(tmp_path: Path) -> None:
    """A module is no file that somebody took away. ``{a,b}`` names the two files that
    bash makes of it (TD-5579): gone only when one of them is."""
    assert not checks_gone("python3 -m unittest shop.tests", "exit code 1", "", tmp_path)
    assert checks_gone("pytest tests/test_gone.py", "exit code 1", "", tmp_path)
    (tests := tmp_path / "tests").mkdir()
    for name in "ab":
        (tests / f"test_{name}.py").touch()
    assert not checks_gone("pytest tests/test_{a,b}.py", "exit code 1", "", tmp_path)
    (tests / "test_b.py").unlink()
    assert checks_gone("pytest tests/test_{a,b}.py", "exit code 1", "", tmp_path)


def _job(root: Path, *lines: tuple[str, int]) -> JobChecks:
    work = JobChecks(Session(str(root)))
    write = {"path": "page.py", "content": "x"}
    work.track([("fs_write", write, ToolResult("0", "fs_write", "success", "ok"))], root)
    for command, code in lines:
        result = ToolResult("1", "shell", "success", f"exit code: {code}")
        work.track([("shell", {"command": command}, result)], root)
    return work


def test_a_check_that_fails_behind_a_bang_takes_its_pass_back(tmp_path: Path) -> None:
    """``! npm test`` that ends with 0 says that the tests failed, which passed before."""
    assert _job(tmp_path, ("npm test", 0)).last == "passed"
    work = _job(tmp_path, ("npm test", 0), ("! npm test", 0))
    assert [check.command for check in work.unsettled] == ["! npm test"]


@pytest.mark.parametrize(
    "command",
    [
        "awk -F, '$3 > 5 {print $1}' a.csv",
        "sed -n '/foo/,/bar/p' a.txt",
        "sed 's/a/b/g' a.txt | head",
        "sed 's/a/b/' a.txt -n",
        "sed -e 's/a/b/' -- a.txt",
        "awk '{print $1 \";\" $2}' a.csv",
        "awk '/\"/ {print $1; n++} $2 > 3' a.csv",
        "awk '{print $1 / 2} # > the half' a.csv",
        # What follows the program is a file to awk: it says that there is no "-i".
        "gawk '{print $1}' -i inplace a.csv",
        "uniq -c a.txt",
        "top -bn1 | head -20",
        "ip -br addr show",
        "ip route get 1.1.1.1",
        "dmesg -T | tail",
    ],
)
def test_a_command_that_only_shows_is_a_look(command: str) -> None:
    assert looks_only(command)


@pytest.mark.parametrize(
    "command",
    [
        "awk '{print > \"x\"}' a.csv",
        "awk 'BEGIN{system(\"rm x\")}'",
        "gawk -i inplace '{print}' a",
        "sed -i s/a/b/ a.txt",
        "sed 's/a/b/' -i a.txt",
        "sed s/a/b/ a.txt --in-place",
        "sed s/a/b/ a.txt -ni.bak",
        "sed -n p a.txt -e 'w out'",
        'awk \'{print $1 ";" > "x"}\' a.csv',
        'awk \'/"/ {print $1 "}" >> "x"}\' a.csv',
        "awk '{print $1,\n $2 > \"x\"}' a.csv",
        'awk \'{print ";" | "sort -o x"}\' a.csv',
        "sed 's/a/b/w out' a",
        "sed -n 'w out' a",
        "sed 's/a/b/e' a",
        "sed -f x.sed a",
        "uniq a.txt b.txt",
        "ip addr add 10.0.0.1/8 dev lo",
        "ip netns exec x rm y",
        "ip -b file",
        "dmesg -C",
    ],
)
def test_the_same_programs_can_do_more_than_show(command: str) -> None:
    assert not looks_only(command)
