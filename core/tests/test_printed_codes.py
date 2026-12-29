"""Every exit code that a command line printed of itself, and what it says (TD-5590)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tstd.check_commands import printed_codes
from tstd.job_checks import JobChecks
from tstd.line_codes import read_run
from tstd.session import Session
from tstd.step_checks import StepChecks
from tstd.tools.results import ToolResult

NPM, LINT, PYTEST = ("npm", "test"), ("npm", "lint"), ("pytest",)


def _output(printed: str, code: int = 0) -> str:
    return f"exit code: {code}\n── stdout ──\n{printed}\n── stderr ──\n(empty)"


@pytest.mark.parametrize(
    ("command", "printed", "codes"),
    [
        # With something after it, and more than one of them.
        ("npm test; echo $?; ls", "ok\n1\na.js", [("npm test; exit $?", 1)]),
        (
            'npm test; echo "t=$?"; npm run lint; echo "l=$?"; ls',
            "t=1\nl=0\na.js",
            [("npm test; exit $?", 1), ('npm test; echo "t=$?"; npm run lint; exit $?', 0)],
        ),
        ("npm test\necho exit:$?\nmd5sum a.js", "exit:2\nffff a.js", [("npm test\nexit $?", 2)]),
        ("npm test && echo ok:$?; ls", "ok:0", [("npm test && exit $?", 0)]),
        ("npm test || echo bad:$?; ls", "bad:1", [("npm test || exit $?", 1)]),
        (
            "npm test | tail; echo ${PIPESTATUS[0]}; ls",
            "3\na.js",
            [("npm test | tail; exit ${PIPESTATUS[0]}", 3)],
        ),
        # In a group: the line up to there.
        ('(cd web; npm test; echo "t=$?"); ls', "t=1", [("(cd web; npm test; exit $?", 1)]),
        ('{ npm test; echo "t=$?"; } && ls', "t=1", [("{ npm test; exit $?", 1)]),
        (
            'if [ -f a.js ]; then npm test; echo "t=$?"; fi; ls',
            "t=1",
            [("if [ -f a.js ]; then npm test; exit $?", 1)],
        ),
        # The same words twice, and as many lines of them.
        (
            "npm test; echo $?; pytest; echo $?; ls",
            "0\n1\na.js",
            [("npm test; exit $?", 0), ("npm test; echo $?; pytest; exit $?", 1)],
        ),
        # The one it printed last is there too, whatever else looks like it.
        ("npm test; echo $?", "7\n1\n", [("npm test; exit $?", 1)]),
        # A number that fits more places than one, or none: not known.
        ("npm test; echo $?; ls", "0\n1\na.js", []),
        ("npm test; echo $?; pytest; echo $?; ls", "0\na.js", []),
        ("for i in 1 2; do npm test; echo t=$?; done; ls", "t=0\nt=1\na.js", []),
        ("npm test; echo t=$?; ls", "a.js", []),
        # Of one time round, where `set -e` or a `break` ended the loop.
        ("set -e; for i in 1 2; do npm test; echo t=$?; done", "t=0", []),
        ("while ls; do npm test; echo $?; done; ls", "0\na.js", []),
        (
            "for i in 1 2; do ls; done; npm test; echo t=$?; ls",
            "a.js\na.js\nt=1\na.js",
            [("for i in 1 2; do ls; done; npm test; exit $?", 1)],
        ),
        # What says nothing of the command before it.
        ("npm test; echo t=$? >> log; ls", "t=0", []),
        ("npm test; echo t=$? | tee log; ls", "t=0", []),
        ('npm test; echo "$f: $?"; ls', "a: 0", []),
        ("npm test; echo 't=$?'; ls", "t=$?", []),
        ("npm test; echo $? $?; ls", "0 0", []),
        ("npm test & echo t=$?; ls", "t=0", []),
        ("npm test; echo done; ls", "done", []),
        ("npm test; ls", "a.js", []),
    ],
)
def test_the_codes_a_line_prints(command: str, printed: str, codes: list[tuple[str, int]]) -> None:
    assert printed_codes(command, printed) == codes


def test_two_checks_in_one_line_are_known_by_their_own_codes(tmp_path: Path) -> None:
    command = 'npm test; echo "t=$?"; npm run lint; echo "l=$?"; ls'
    line, code = read_run(command, 0, _output("t=1\nl=0\na.js"), tmp_path)
    assert line is not None
    said = line.read(code)
    assert (said.passed, said.failed, said.hidden) == ({LINT}, {NPM}, frozenset())
    assert said.codes == {NPM: 1}
    assert said.failed_with(0) == 1
    assert said.passed_since == {NPM}


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ('(cd web; npm test; echo "t=$?"); ls', ("cd", "web", *NPM)),
        ('{ npm test; echo "t=$?"; } && ls', NPM),
        ('npm test | tail; echo "t=${PIPESTATUS[0]}"; ls', NPM),
        ('npm test || echo "t=$?"; ls', NPM),
        ('npm test && ls; echo "t=$?"; ls', NPM),
    ],
)
@pytest.mark.parametrize("code", [0, 1])
def test_it_is_the_code_of_the_check(
    tmp_path: Path, command: str, name: tuple[str, ...], code: int
) -> None:
    (tmp_path / "web").mkdir()
    line, own = read_run(command, 0, _output(f"t={code}\na.js"), tmp_path)
    assert line is not None
    said = line.read(own)
    if code:
        assert (said.failed, said.codes) == ({name}, {name: 1})
    elif " || " not in command:  # nothing is printed after `||` when it passed
        assert said.passed == {name}


def test_a_later_run_that_hides_its_code_takes_the_known_one_back(tmp_path: Path) -> None:
    command = 'npm test; echo "t=$?"; npm test | tail; ls'
    line, code = read_run(command, 0, _output("t=0\nok"), tmp_path)
    assert line is not None
    assert line.read(code).hidden == {NPM}


def test_a_known_code_helps_to_read_the_one_of_the_line(tmp_path: Path) -> None:
    """The lint passed, so the 1 of the line is that of the tests."""
    command = 'npm run lint; echo "l=$?"; npm run lint && npm test'
    line, code = read_run(command, 1, _output("l=0", 1), tmp_path)
    assert line is not None
    assert line.read(code).failed == {LINT, NPM}  # it ran again, so nobody knows
    command = 'npm run lint && echo "l=$?" && npm test'
    line, code = read_run(command, 1, _output("l=0", 1), tmp_path)
    assert line is not None
    said = line.read(code)
    assert (said.passed, said.failed) == ({LINT}, {NPM})


def _ran(checks: JobChecks | StepChecks, root: Path, command: str, output: str) -> None:
    done = ToolResult("1", "shell", "success", output)
    checks.track([("shell", {"command": command}, done)], root)


def test_a_check_that_failed_in_the_middle_of_a_line_is_left(tmp_path: Path) -> None:
    checks = JobChecks(Session(str(tmp_path)))
    _ran(checks, tmp_path, "npm test; echo exit:$?; md5sum a.js", _output("exit:1\nffff  a.js"))
    assert [(left.names, left.reason) for left in checks.failing] == [({NPM}, "exited with code 1")]
    assert checks.last == "failed"
    _ran(checks, tmp_path, "npm test; echo exit:$?; md5sum a.js", _output("exit:0\nffff  a.js"))
    assert not checks.left
    assert checks.last == "passed"


def test_one_that_passed_after_it_leaves_the_failure_open(tmp_path: Path) -> None:
    """As two calls would: nobody has run the tests since."""
    checks = JobChecks(Session(str(tmp_path)))
    command = 'npm test; echo "t=$?"; npm run lint; echo "l=$?"'
    _ran(checks, tmp_path, command, _output("t=1\nl=0"))
    assert not checks.failing
    assert [left.names for left in checks.unsettled] == [{NPM}]
    _ran(checks, tmp_path, command, _output("t=0\nl=1"))
    assert [left.names for left in checks.failing] == [{LINT}]


def test_a_write_after_the_check_in_the_same_line_makes_it_stale(tmp_path: Path) -> None:
    for write in ("echo 'x = 1' > app.py", "sed -i s/a/b/ app.py"):
        checks = JobChecks(Session(str(tmp_path)))
        (tmp_path / "app.py").write_text("a\n", encoding="utf-8")
        command = f'npm test; echo "t=$?"; {write}; npm run lint; echo "l=$?"'
        _ran(checks, tmp_path, command, _output("t=0\nl=0"))
        assert checks._passed == {LINT}


def test_a_step_is_not_checked_by_a_test_that_failed_above_a_look(tmp_path: Path) -> None:
    for code in (0, 1):
        checks = StepChecks(Session(str(tmp_path)))
        edit = ToolResult("0", "fs_write", "success", "ok")
        checks.track([("fs_write", {"path": "a.js", "content": "x"}, edit)], tmp_path)
        _ran(checks, tmp_path, "npm test; echo exit:$?; ls", _output(f"exit:{code}\na.js"))
        assert checks.unchecked is bool(code)
        assert checks.shortfall == (f"exited with code {code}" if code else None)
