"""What a command line's exit code says about the work (TD-5520)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from tstd.check_commands import printed_code, read_line
from tstd.shell_edits import changes_files

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")


@pytest.mark.parametrize(
    "command",
    [
        "",
        "mkdir -p dist",
        "git add -A && git commit -m done",
        "rm -rf build && cp a b",
        "echo done",
        "cat page.html",
        "sleep 2",
        "npm install",
        "python3 -m pip install -r requirements.txt",
        "df -h",
        "node --version",
        "X=1",
        "node server.js &",
        "cat > page.py <<'EOF'\nprint(1)\nEOF",
    ],
)
def test_a_line_with_no_check(command: str) -> None:
    assert read_line(command) is None


def _said(command: str, code: int | None) -> dict[str, list[str]]:
    """What the code says, by the last word of each check's name."""
    line = read_line(command)
    assert line is not None
    found = line.read(code)
    said = {
        "passed": found.passed,
        "failed": found.failed,
        "hidden": found.hidden,
        "unended": found.unended,
    }
    return {word: sorted(name[-1] for name in names) for word, names in said.items() if names}


@pytest.mark.parametrize(
    ("command", "zero", "one"),
    [
        ("npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ("cd app && npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ("npm run lint && npm test", {"passed": ["lint", "test"]}, {"failed": ["lint", "test"]}),
        ("npm install && npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ("npm test > log.txt 2>&1", {"passed": ["test"]}, {"failed": ["test"]}),
        ("npm test || exit 1", {"passed": ["test"]}, {"failed": ["test"]}),
        ("npm test || { echo bad; exit 1; }", {"passed": ["test"]}, {"failed": ["test"]}),
        ("npm test || (echo bad && exit 1)", {"passed": ["test"]}, {"failed": ["test"]}),
        (
            "npm test || exit 1; npm run lint || exit 1",
            {"passed": ["lint", "test"]},
            {"failed": ["lint", "test"]},
        ),
        (
            "set -e; npm test; npm run lint",
            {"passed": ["lint", "test"]},
            {"failed": ["lint", "test"]},
        ),
        ("set -o pipefail; npm test | tail -5", {"passed": ["test"]}, {"failed": ["test"]}),
        ("node server.js & sleep 2; npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ("for f in a b; do npm test || exit 1; done", {"passed": ["test"]}, {"failed": ["test"]}),
        ("for f in a b; do echo $f; done; npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ("if ! npm test; then exit 1; fi", {"passed": ["test"]}, {"failed": ["test"]}),
        (
            "if [ -f x ]; then npm test; fi",
            {"passed": ["test"], "hidden": ["]"]},
            {"failed": ["test"], "passed": ["]"]},
        ),
        (
            "npm run lint && npm test || exit 1",
            {"passed": ["lint", "test"]},
            {"failed": ["lint", "test"]},
        ),
        ("npm test; exit 1", {"hidden": ["test"]}, {"hidden": ["test"]}),
        (
            "npm test || npm run lint",
            {"hidden": ["test"]},
            {"failed": ["lint"], "hidden": ["test"]},
        ),
        ("cat data | npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ('bash -c "npm test"', {"passed": ["test"]}, {"failed": ["test"]}),
        # The line saved the exit code and ends with it.
        ("npm test > log; rc=$?; tail log; exit $rc", {"passed": ["test"]}, {"failed": ["test"]}),
        ("npm test | tail; exit ${PIPESTATUS[0]}", {"passed": ["test"]}, {"failed": ["test"]}),
        # The exit code is another command's.
        ("npm test | tail -5", {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("npm test 2>&1 | grep -c FAILED", {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("(cd app && npm test) | tail", {"hidden": ["test"]}, {"hidden": ["test"]}),
        (
            "{ npm run lint && npm test; } | tail",
            {"hidden": ["lint", "test"]},
            {"hidden": ["lint", "test"]},
        ),
        ('bash -c "npm test | tail"', {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("npm test; echo done", {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("npm test > log; tail log", {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("npm test && echo PASS || echo FAIL", {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("if npm test; then echo ok; else echo no; fi", {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("npm test & sleep 1", {"hidden": ["test"]}, {"hidden": ["test"]}),
        # A failure is the check's own; a pass may be what followed it.
        ("npm test || true", {"hidden": ["test"]}, {"hidden": ["test"]}),
        ("for f in a b; do npm test; done", {"hidden": ["test"]}, {"failed": ["test"]}),
        # Each command by itself.
        (
            "npm test; npm run lint",
            {"passed": ["lint"], "hidden": ["test"]},
            {"failed": ["lint"], "hidden": ["test"]},
        ),
        (
            "npm run lint && npm test | tail",
            {"passed": ["lint"], "hidden": ["test"]},
            {"failed": ["lint"], "hidden": ["test"]},
        ),
        # The file was not there, so the tests ran: that is no failure.
        ("test -f x || npm test", {"hidden": ["x"]}, {"failed": ["test"], "hidden": ["x"]}),
    ],
)
def test_what_an_exit_code_says(
    command: str, zero: dict[str, list[str]], one: dict[str, list[str]]
) -> None:
    assert (_said(command, 0), _said(command, 1)) == (zero, one)


_SCRIPT = "def f(x):\n    return (x\n+ 1)\nassert f(1) == 2, ')'\nprint('done')"


@pytest.mark.parametrize(
    ("command", "zero", "one"),
    [
        (f"python3 - <<'PY'\n{_SCRIPT}\nPY", {"passed": ["PY"]}, {"failed": ["PY"]}),
        (f"python3 - <<PY\n{_SCRIPT}\nPY\n", {"passed": ["PY"]}, {"failed": ["PY"]}),
        (f"node - <<-'JS'\n{_SCRIPT}\n\tJS", {"passed": ["JS"]}, {"failed": ["JS"]}),
        (f"python3 /dev/stdin << 'PY'\n{_SCRIPT}\nPY", {"passed": ["PY"]}, {"failed": ["PY"]}),
        (f"(python3 - <<'PY'\n{_SCRIPT}\nPY\n)", {"passed": ["PY"]}, {"failed": ["PY"]}),
        # Two texts, one after the other and both on one line.
        (
            f"python3 - <<'A' && node - <<'B'\n{_SCRIPT}\nA\n{_SCRIPT}\nB",
            {"passed": ["A", "B"]},
            {"failed": ["A", "B"]},
        ),
        (
            f"python3 - <<'A'\n{_SCRIPT}\nA\nnode - <<'B'\n{_SCRIPT}\nB",
            {"passed": ["B"], "hidden": ["A"]},
            {"failed": ["B"], "hidden": ["A"]},
        ),
        # A command after the text: the exit code is its own.
        (
            f"python3 - <<'PY'\n{_SCRIPT}\nPY\nnpm test",
            {"passed": ["test"], "hidden": ["PY"]},
            {"failed": ["test"], "hidden": ["PY"]},
        ),
        (
            f"set -e\npython3 - <<'PY'\n{_SCRIPT}\nPY\nnpm test",
            {"passed": ["PY", "test"]},
            {"failed": ["PY", "test"]},
        ),
        # A text that begins with a sign of the shell's is still text.
        (
            "python3 - <<'PY' || exit 1\n&& print(1) | (\nPY\nnpm test",
            {"passed": ["PY", "test"]},
            {"failed": ["PY", "test"]},
        ),
        (f"cat > x.py <<'E'\n{_SCRIPT}\nE\nnpm test", {"passed": ["test"]}, {"failed": ["test"]}),
        # The pipe is there, on the first line.
        (f"python3 - <<'PY' | tail -3\n{_SCRIPT}\nPY", {"hidden": ["PY"]}, {"hidden": ["PY"]}),
    ],
)
def test_the_text_a_command_is_fed_is_no_part_of_the_line(
    command: str, zero: dict[str, list[str]], one: dict[str, list[str]]
) -> None:
    assert (_fed(command, 0), _fed(command, 1)) == (zero, one)


def _fed(command: str, code: int) -> dict[str, list[str]]:
    """What the code says, a fed script by the word that closes it."""
    return {
        word: sorted(name.split("\n")[-1].strip() for name in names)
        for word, names in _said(command, code).items()
    }


@pytest.mark.parametrize(
    ("command", "zero", "one"),
    [
        (
            'code=0; for p in a b; do [ -f "$p" ] || code=1; done; exit $code',
            {"passed": ["]"]},
            {"failed": ["]"]},
        ),
        (
            "fail=0; pytest || fail=1; npm test || fail=1; exit $fail",
            {"passed": ["pytest", "test"]},
            {"failed": ["pytest", "test"]},
        ),
        (
            'cd app && fail=0\npytest || fail=1\nnpm test || fail=2\nexit "${fail}"',
            {"passed": ["pytest", "test"]},
            {"failed": ["pytest", "test"]},
        ),
        (
            "rc=0; npm test || { echo bad; rc=1; }; tail log; exit $rc",
            {"passed": ["test"]},
            {"failed": ["test"]},
        ),
        (
            "rc=0; if ! npm test; then rc=1; fi; echo done; exit $rc",
            {"passed": ["test"]},
            {"failed": ["test"]},
        ),
        (
            "rc=0; if npm test; then echo ok; else rc=1; fi; exit $rc",
            {"passed": ["test"]},
            {"failed": ["test"]},
        ),
        (
            "rc=0; pytest || rc=$?; npm test || rc=$?; exit $rc",
            {"passed": ["pytest", "test"]},
            {"failed": ["pytest", "test"]},
        ),
        # What only fetches a value for it stands aside.
        (
            'rc=0; for p in a b; do s=$(curl -s x/$p); [ "$s" = 200 ] || rc=1; done; exit $rc',
            {"passed": ["]"]},
            {"failed": ["]"]},
        ),
        # A check whose result it does not take in.
        (
            "fail=0; npm run lint; npm test || fail=1; exit $fail",
            {"passed": ["test"], "hidden": ["lint"]},
            {"failed": ["test"], "hidden": ["lint"]},
        ),
        (
            "fail=0; npm test || fail=1; npm run lint; exit $fail",
            {"passed": ["test"], "hidden": ["lint"]},
            {"failed": ["test"], "hidden": ["lint"]},
        ),
        # `if` and `!` count wherever they stand on the line.
        (
            "for t in lint test; do if ! npm run $t; then echo bad; exit 1; fi; done",
            {"passed": ["$t"]},
            {"failed": ["$t"]},
        ),
        (
            "npm run build && { if ! npm test; then exit 1; fi; }",
            {"passed": ["build", "test"]},
            {"failed": ["build", "test"]},
        ),
        ("! npm test", {"hidden": ["test"]}, {"passed": ["test"]}),
        # In front of a group it turns the code of the whole group.
        ("! (cd web && npm test)", {"hidden": ["test"]}, {"passed": ["test"]}),
        ("! (npm test) || exit 1", {"hidden": ["test"]}, {"passed": ["test"]}),
        (
            "if ! (cd web && npm test); then echo bad; exit 1; fi",
            {"passed": ["test"]},
            {"failed": ["test"]},
        ),
        (
            "if ! ( (cd web; npm test) && npm run lint ); then exit 1; fi",
            {"passed": ["lint", "test"]},
            {"failed": ["lint", "test"]},
        ),
        # It does not say what the tests did.
        ("fail=0; npm test || fail=1; fail=0; exit $fail", *[{"hidden": ["test"]}] * 2),
        ("fail=1; npm test || fail=1; exit $fail", *[{"hidden": ["test"]}] * 2),
        ("fail=0; npm test || (echo bad; fail=1); exit $fail", *[{"hidden": ["test"]}] * 2),
        ("fail=0; npm test | tail || fail=1; exit $fail", *[{"hidden": ["test"]}] * 2),
        ("fail=0; npm test || fail=1; exit $other", *[{"hidden": ["test"]}] * 2),
        ("fail=0; npm test || fail=1; echo $fail", *[{"hidden": ["test"]}] * 2),
    ],
)
def test_a_line_that_collects_its_own_result(
    command: str, zero: dict[str, list[str]], one: dict[str, list[str]]
) -> None:
    assert (_said(command, 0), _said(command, 1)) == (zero, one)


QUESTIONS = {
    "[": "[ $rc -ne 0 ]",
    "[[": "[[ $rc -ne 0 ]]",
    "((": "((rc != 0))",
    "test": "test $rc -ne 0",
}


@pytest.mark.parametrize("question", QUESTIONS.values(), ids=QUESTIONS)
@pytest.mark.parametrize(
    ("line", "one"),
    [
        # Nothing else ran that can have failed: what was asked is what fell short.
        ("if {q}; then echo bad; exit 1; fi", {"failed": ["asked"]}),
        ("bad=0; for p in a b; do if {q}; then bad=1; fi; done; exit $bad", {"failed": ["asked"]}),
    ],
)
def test_a_question_that_came_true_is_no_pass_on_a_line_that_failed(
    question: str, line: str, one: dict[str, list[str]]
) -> None:
    command = line.format(q=question)
    asked = _said(question, 0)["passed"]
    assert _said(command, 1) == {k: asked if v == ["asked"] else v for k, v in one.items()}
    assert "passed" not in _said(command, 0)


@pytest.mark.parametrize(
    ("command", "zero", "one"),
    [
        ("[ -f a.txt ] && [ -s a.txt ]", "passed", "failed"),
        ("for p in a b; do [ -f $p ] || exit 1; done", "passed", "failed"),
        ("if ! [ -f a.txt ]; then exit 1; fi", "passed", "failed"),
        # Whether the file is gone, and whether the program turns a wrong value down.
        ("! test -e old.txt", "passed", "failed"),
        ("! python3 cli.py --size=-1", "passed", "failed"),
        ("! (cd web && test -e old.txt)", "passed", "failed"),
        ("if ! (cd web && test -e a.txt); then exit 1; fi", "passed", "failed"),
        ("[ -f a.txt ] && echo there", "passed", "failed"),
        ("[ -f a.txt ] || exit 1; cat a.txt", "passed", "failed"),
        ("for p in a b; do [ -f $p ]; done", "hidden", "failed"),
        ("cp a.txt b.txt && [ -f b.txt ]", "passed", "failed"),
        ("grep total a.txt; [ -f a.txt ]", "passed", "failed"),
        # The code may be that of the look behind it, and nobody knows which.
        ("for p in a b; do [ -f $p ] && grep total $p; done", "hidden", "hidden"),
        ("[ -f a.txt ] && grep total a.txt", "passed", "hidden"),
        ("[ -f a.txt ] && [ -s a.txt ] && grep total a.txt", "passed", "hidden"),
        ("if [ -f a.txt ]; then grep total a.txt; fi", "hidden", "hidden"),
        ("if [ -f a.txt ]; then grep total a.txt; else exit 1; fi", "passed", "failed"),
    ],
)
def test_the_code_of_a_line_that_is_a_question(command: str, zero: str, one: str) -> None:
    assert (list(_said(command, 0)), list(_said(command, 1))) == ([zero], [one])


@pytest.mark.parametrize(
    ("command", "zero", "one"),
    [
        # A sum runs nothing, and says nothing of what stands beside it.
        ('npm test 2>&1 | tail -5; echo "$((1+1))"', *[{"hidden": ["test"]}] * 2),
        ("echo $((1+2)); npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ("printf $'a\\nb'; npm test", {"passed": ["test"]}, {"failed": ["test"]}),
        ("for ((i=0; i<3; i++)); do npm test; done", {"hidden": ["test"]}, {"failed": ["test"]}),
        # A line that counts its failures has its own result only when it leaves with it.
        ("n=0; npm test || n=$((n+1)); exit $n", {"passed": ["test"]}, {"failed": ["test"]}),
        ("n=0; npm test || ((n++)); exit $((n))", {"passed": ["test"]}, {"failed": ["test"]}),
        ('n=0; npm test || ((n+=1)); echo "failed: $n"', *[{"hidden": ["test"]}] * 2),
        ("n=0; npm test; n=$((n * 2)); exit $n", *[{"hidden": ["test"]}] * 2),
        # `[[ … ]]` is `[ … ]`.
        ("npm test; [[ -f out ]] && cat out", {"hidden": ["test"], "passed": ["]"]}, None),
        ("[[ $a == x && ( $b || $c ) ]]; npm test", {"passed": ["test"], "hidden": ["]"]}, None),
    ],
)
def test_a_line_with_a_sum_or_a_double_bracket(
    command: str, zero: dict[str, list[str]], one: dict[str, list[str]] | None
) -> None:
    assert _said(command, 0) == zero
    assert one is None or _said(command, 1) == one


@pytest.mark.parametrize(
    "command",
    [
        "if [[ $(npm test 2>&1 | grep -c fail) -gt 0 ]]; then echo bad; fi",
        "((cd api && npm test) || true)",
        "x=$(( $(cat n) + 1 )); npm test",
        "bash -c 'if [[ $(npm test 2>&1 | grep -c fail) -gt 0 ]]; then echo bad; fi'",
    ],
)
def test_a_line_that_cannot_be_cut_never_passes(command: str) -> None:
    """Nobody knows whose code it is. Its checks are known, and can pass by themselves."""
    assert (_said(command, 0), _said(command, 1)) == ({"hidden": ["test"]}, {"failed": ["test"]})
    line = read_line(command)
    assert line is not None
    assert line.plain == {("npm", "test")}


@pytest.mark.parametrize(
    "line", ["x=$(( $(cat n) + 1 )); echo $x", "make x=$(( $(cat n) + 1 )) 'npm test passes'"]
)
def test_a_line_that_cannot_be_cut_and_names_no_check(line: str) -> None:
    assert (_said(line, 0), _said(line, 1)) == ({"hidden": [line]}, {"failed": [line]})


@pytest.mark.parametrize("question", QUESTIONS.values(), ids=QUESTIONS)
@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("npm test; rc=$?; if {q}; then exit $rc; fi", "test"),
        ("npm test; rc=$?; {q} && exit $rc; echo ok", "test"),
        ("for p in a b; do npm test; rc=$?; if {q}; then exit 1; fi; done", "test"),
        ("python3 convert.py; rc=$?; if {q}; then exit $rc; fi", "convert.py"),
    ],
)
def test_a_question_about_a_saved_code_tells_how_the_check_ended(
    question: str, line: str, name: str
) -> None:
    """The line leaves with 1 when the check failed, and only then (TD-5580)."""
    command = line.format(q=question)
    assert (_said(command, 0), _said(command, 1)) == ({"passed": [name]}, {"failed": [name]})


def test_a_long_line_of_double_brackets_is_read_at_once() -> None:
    began = time.monotonic()
    read_line("echo '" + "[[ 1, 2 ], " * 10_000 + "'")
    assert time.monotonic() - began < 5


@pytest.mark.parametrize("command", ["# nothing to run here", "()"])
def test_a_command_that_runs_nothing(command: str) -> None:
    assert read_line(command) is None
    assert not changes_files(command)


@pytest.mark.parametrize(
    ("command", "code", "said"),
    [
        ("timeout 2 node server.js", 124, {"unended": ["server.js"]}),
        ("timeout 9 bash -c 'npm test'", 124, {"unended": ["test"]}),
        (
            "npm run build && timeout 2 node server.js",
            124,
            {"passed": ["build"], "unended": ["server.js"]},
        ),
        ("npm test && timeout 2 tail -f log", 124, {"passed": ["test"]}),
        ("npm test; timeout 2 tail -f log", 124, {"hidden": ["test"]}),
        # Without `timeout`, 124 is a code like another.
        ("npm test", 124, {"failed": ["test"]}),
        ("cargo test", 127, {"unended": ["test"]}),
        # Stopped, by the tool's time limit say: a server is meant to be.
        ("npm test", -9, {"unended": ["test"]}),
        ("npm test", 143, {"unended": ["test"]}),
        ("node server.js", -15, {}),
        ("npm test", None, {"unended": ["test"]}),
        ("node server.js", None, {}),
        # A crash is a failure.
        ("node server.js", -11, {"failed": ["server.js"]}),
    ],
)
def test_a_run_that_never_ended_by_itself(
    command: str, code: int | None, said: dict[str, list[str]]
) -> None:
    assert _said(command, code) == said


@pytest.mark.parametrize(
    "command",
    [
        "go version",
        "java -version",
        "ffmpeg -version",
        "which go && go version",
        "kubectl version --client",
        "docker compose version",
        "pip -V",
        "python3.13 -V",
        "npx tsc --version",
    ],
)
def test_asking_for_a_version_checks_nothing(command: str) -> None:
    assert read_line(command) is None


def test_setting_a_version_is_no_question() -> None:
    assert read_line("npm version patch") is not None


@pytest.mark.parametrize(
    ("command", "changes"),
    [
        ("cp a.py b.py", True),
        ("sed -i s/a/b/ x.py", True),
        ("git checkout -- x.py", True),
        ("cat > x.py <<'EOF'\nx\nEOF", True),
        ("sed -n 1,5p x.py", False),
        ("git status", False),
        ("ls -la", False),
    ],
)
def test_a_command_that_changes_files(command: str, changes: bool) -> None:
    assert changes_files(command) is changes


@pytest.mark.parametrize(
    ("first", "again", "same"),
    [
        ("pytest", "cd . && uv run pytest -q 2>&1", True),
        ("npm run test", "npm test", True),
        ("python -m pytest tests", "timeout 60 python3 -m pytest -x tests", True),
        ("pytest | tail -5", "pytest", True),
        ("npm test", "npm run build", False),
        ("pytest", "pytest tests/test_page.py", False),
        ("curl -f localhost", "curl localhost", False),
        ("cd api && npm test", "cd web && npm test", False),
        ("cd api && npm test", "npm test", False),
        ("cd api && npm test", "(cd api; npm test) 2>&1 | tail", True),
        ("cd api && npm test", "cd web && ls && cd ../api && npm test", True),
        ("cd api && npm test", "cd /work/site/api && npm test", True),
        ("npm test", "(cd api && ls) && npm test", True),
        ("npm test", "cd /work/site && npm test", True),
        ("cd api && npm test", "pushd api && npm test && popd", True),
        ("python - <<'EOF'\nprint(1)\nEOF", "python - <<'EOF'\nprint(2)\nEOF", False),
    ],
)
def test_the_same_check_however_it_is_written(first: str, again: str, same: bool) -> None:
    root = Path("/work/site")
    one, two = read_line(first, root), read_line(again, root)
    assert one is not None and two is not None
    assert (one.names == two.names) is same


def test_the_pattern_of_a_case_ends_no_group() -> None:
    """Its ``)`` leaves the folder as it is, and the one of the group goes back."""
    line = "(cd web; case $1 in a) npm test;; b) pytest;; esac); ruff check ."
    found = read_line(line, Path("/work/site"))
    assert found is not None
    assert found.plain == {
        ("cd", "web", "npm", "test"),
        ("cd", "web", "pytest"),
        ("ruff", "check", "."),
    }


# ── An exit code the line prints itself ──────────────────────────────────


@pytest.mark.parametrize(
    ("command", "last", "read_as"),
    [
        ("npm test; echo $?", "1", ("npm test; exit $?", 1)),
        ('npm test 2>&1; echo "exit=$?"', "exit=0", ("npm test 2>&1; exit $?", 0)),
        ("npm test ; echo EXIT CODE $?  ", "EXIT CODE 2", ("npm test ; exit $?", 2)),
        ("npm test\necho 'exit: '$?", "exit: 1", ("npm test\nexit $?", 1)),
        ('npm test;\necho "== $? =="', "== 1 ==", ("npm test;\nexit $?", 1)),
        (
            'npm test | tail; echo "tests: ${PIPESTATUS[0]}"',
            "tests: 1",
            ("npm test | tail; exit ${PIPESTATUS[0]}", 1),
        ),
        # `tail`'s code, as the line itself is read: still hidden.
        ("npm test | tail; echo $?", "0", ("npm test | tail; exit $?", 0)),
        # Another form, or a last line that is not that text with a number.
        ("npm test; echo $?", "all passed", None),
        ('npm test; echo "exit=$?"', "exit=", None),
        ('npm test; echo "exit=$?"', "lastexit=1", None),
        ("npm test; echo 'exit=$?'", "exit=$?", None),
        ("npm test && echo $?", "0", None),
        ("npm test || echo $?", "1", None),
        ("npm test & echo $?", "0", None),
        ("npm test; echo $?; true", "1", None),
        ("npm test; echo $? | tee log", "1", None),
        ("npm test; echo $? > log", "1", None),
        ("npm test; echo $(date) $?", "1", None),
        ("npm test; echo $? $?", "1 1", None),
        ("npm test; echo done", "done", None),
        ("npm test; echo 0", "0", None),
        ("npm test; printf $?", "1", None),
        ("bash -c 'npm test; echo $?'", "1", None),
        ("echo $?", "0", None),
    ],
)
def test_an_exit_code_the_line_prints(
    command: str, last: str, read_as: tuple[str, int] | None
) -> None:
    for before in ("", "1\n", "2 failed\n\n"):
        assert printed_code(command, f"{before}{last}\n") == read_as
