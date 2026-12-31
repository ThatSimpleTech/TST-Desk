"""What bash says of each check of a line that it ran (TD-5590), with real shells."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.shell_told import needs_bash
from tstd import shell_watch
from tstd.check_commands import Reading, read_line
from tstd.job_checks import HIDDEN, JobChecks
from tstd.line_codes import read_run
from tstd.session import Session
from tstd.shell_jobs import ShellJob
from tstd.shell_watch import shell_codes, watch_line
from tstd.tools import shell as shell_module
from tstd.tools.results import ToolResult
from tstd.tools.shell import run_shell
from tstd.tools.shell_job_tools import shell_job_output

#: `npm test 3` ends with 3: the last number that the program is given.
PROGRAM = """#!/bin/sh
for word; do case $word in *[!0-9]*|'') ;; *) code=$word;; esac; done
[ -f "$PWD/fails" ] && code=1
echo "ran in ${PWD##*/}"
exit "${code:-0}"
"""


@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand-ins in front of the PATH, and a folder of its own for temporary files."""
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("npm", "pytest"):
        (folder / name).write_text(PROGRAM, encoding="utf-8")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("BASH_ENV", raising=False)
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    return folder


@pytest.fixture
async def session(tmp_path: Path, programs: Path) -> AsyncIterator[Session]:
    ws = tmp_path / "ws"
    (ws / "web").mkdir(parents=True)
    (ws / "api").mkdir()
    sess = Session(str(ws))
    yield sess
    await sess.shell_jobs.stop_all()


def _left_behind(session: Session) -> list[str]:
    return os.listdir(Path(session.workspace_path).parent / "temp")


def _read(session: Session, command: str, output: str) -> Reading:
    code = re.search(r"exit code: (\d+)", output)
    assert code is not None, output
    line, own = read_run(command, int(code[1]), output, Path(session.workspace_path))
    assert line is not None
    return line.read(own)


@needs_bash
@pytest.mark.parametrize(
    ("command", "said"),
    [
        ("npm test 3 | tail -5", ["exit code 3 from: npm test 3"]),
        ("npm test 3 2>&1 | grep -v x | tail -5", ["exit code 3 from: npm test 3"]),
        ("npm test 0 | grep -c ran", ["exit code 0 from: npm test 0"]),
        ("npm test 1 || true", ["exit code 1 from: npm test 1"]),
        ("npm test 1; ls", ["exit code 1 from: npm test 1"]),
        ("npm test 1 && echo good; date > made", ["exit code 1 from: npm test 1"]),
        ("if npm test 2; then echo good; fi", ["exit code 2 from: npm test 2"]),
        ("npm test 1; exec ls", ["exit code 1 from: npm test 1"]),
        ("case b in a) npm test 0;; b) pytest 1; ls;; esac", ["exit code 1 from: pytest 1"]),
        (
            "case a in a|b) npm test 0; ls;; c) pytest 1;; esac | tail -3; ls",
            ["exit code 0 from: npm test 0"],
        ),
        ("npm test 1 &> made; ls", ["exit code 1 from: npm test 1 &> made"]),
        ("npm test 0 &> made", ["exit code 0 from: npm test 0 &> made"]),
        ("npm test 1 &>> made; ls", ["exit code 1 from: npm test 1 &>> made"]),
        ("npm test 1; > made", ["exit code 1 from: npm test 1"]),
        ("> made | npm test 1; date", ["exit code 1 from: npm test 1"]),
        (
            "npm run lint 0; npm test 2; pytest 0; echo done",
            [
                "exit code 0 from: npm run lint 0",
                "exit code 2 from: npm test 2",
                "exit code 0 from: pytest 0",
            ],
        ),
        # A program that is not there.
        ("vitest run | tail -5", ["exit code 127 from: vitest run"]),
        # In groups, in the words of another command, in loops and folders.
        ("(npm test 1; date) | tail", ["exit code 1 from: npm test 1"]),
        ("(cd web && npm test 1) | tee log", ["exit code 1 from: cd web && npm test 1"]),
        ("cd web && npm test 1 | tail", ["exit code 1 from: cd web && npm test 1"]),
        ('out=$(npm test 1; date); echo "$out"', ["exit code 1 from: npm test 1"]),
        ("for n in 1 2; do npm test 1; done; ls", ["exit code 1 from: npm test 1"]),
        # A group leaves a code behind too, which is not that of the check before it.
        ("npm test 1; (cd web; ls); echo done", ["exit code 1 from: npm test 1"]),
        ("npm test 0; (exit 3); echo done", ["exit code 0 from: npm test 0"]),
        ("npm test 1 && ls; (ls) | (cat); echo done", ["exit code 1 from: npm test 1"]),
        ("npm test 1; if (cd web); then ls; fi", ["exit code 1 from: npm test 1"]),
        ("npm test 1; for f in $(ls); do echo $f; done", ["exit code 1 from: npm test 1"]),
        ("npm test 1 | (cat; ls); (cd web); echo done", []),
        # A group is one command of the pipe, whatever its brackets are.
        ("case x in x) ls;; esac | npm test 1; date", ["exit code 1 from: npm test 1"]),
        ("! (x=$(date)) | npm test 1; date", ["exit code 1 from: npm test 1"]),
        ("(echo $(ls missing)) | npm test 1; date", ["exit code 1 from: npm test 1"]),
        ("for n in 1; do { npm test 1; ls; } | cat; done", ["exit code 1 from: npm test 1"]),
        ("for n in 1; do { npm test 141; ls; } | true; done", []),
        # The words are true where the line is read wrong: this ran in web.
        (
            "(cd web; case x in x) npm test 1;; esac); ls",
            ["exit code 1 from: cd web && npm test 1"],
        ),
        # What an `eval` runs comes after it, and its own code nobody has (TD-5608).
        ("eval 'npm test 1'; ls", []),
        ("eval 'npm test 1'; npm test 2; ls", ["exit code 2 from: npm test 2"]),
        ("npm test 1 || return 3; ls", ["exit code 1 from: npm test 1"]),
        # Nor of what a group left running.
        ("{ npm test 1 & }; ls", []),
        ("{ ls; npm test 1 & }; pytest 2; ls", ["exit code 2 from: pytest 2"]),
        # One that passed when it was tried again.
        ("touch fails; npm test; rm fails; npm test; ls", ["exit code 0 from: npm test"]),
        ("npm test; touch fails; npm test; ls", ["exit code 1 from: npm test"]),
        # The code of the line says all of it already.
        ("npm run lint 0 && npm test 0", []),
        ("cd web && npm test 3", []),
        ("npm test 3; exit $?", []),
        # Nobody can tell: what reads it may have stopped it, it still ran, or what ran
        # depends on a word.
        ("npm test 1 | head -1", []),
        ("npm test 1 | tee log | pytest 0", []),
        ("(npm test 1; date) | head -1", []),
        ("npm test 1 & wait; ls", []),
        ("for n in 1 0; do npm test $n; done; ls", []),
    ],
)
async def test_the_result_says_how_each_check_ended(
    session: Session, command: str, said: list[str]
) -> None:
    output = await run_shell(session, command)
    assert [line for line in output.splitlines() if " from: " in line] == said
    assert output.splitlines()[0].startswith("exit code: ")
    named = _read(session, command, output)
    for line in said if "case" not in command else ():
        code, text = line.removeprefix("exit code ").split(" from: ")
        short, number = read_run(text, int(code), f"exit code: {code}", None)
        assert short is not None
        names = short.names
        # 127 is a program that is not there: it never ran, which is not that it failed.
        sort = "passed" if number == 0 else "unended" if number == 127 else "failed"
        assert names <= getattr(named, sort), (line, named)
    assert not _left_behind(session)


def test_only_bash_makes_one_command_of_it() -> None:
    """In the ``sh`` of a container ``&>`` can leave the tests running. Where nobody says
    what ran the line, its code is none of theirs."""
    line = read_line("npm test &> out.log")
    assert line is not None
    assert line.read(0) == Reading(hidden=line.names)


@needs_bash
async def test_the_folder_of_each_round_of_a_loop(session: Session) -> None:
    (Path(session.workspace_path) / "api" / "fails").touch()
    command = 'for d in web api; do (cd "$d"; npm test); done; ls'
    output = await run_shell(session, command)
    assert "exit code 1 from: cd api && npm test\n" in output
    assert "web &&" not in output
    (Path(session.workspace_path) / "api" / "fails").unlink()
    output = await run_shell(session, command)
    assert _read(session, command, output).passed


@needs_bash
@pytest.mark.parametrize(
    ("command", "said", "open_still"),
    [
        # The code of the line would pass for that of a test that nobody ran.
        ("if npm test 0 | grep -q nothing; then pytest 0; fi", True, False),
        ("npm run lint 1 && pytest 0", True, False),
        ("npm run lint 1 &> made && pytest 0", True, False),
        # Nobody knows why the line went past it.
        ("for d in $(ls missing); do pytest 0; done", True, True),
        ("ls missing && pytest 0; ls", True, True),
        ("case a in a) npm test 0;; b) pytest 0; ls;; esac", True, True),
        ("x=$(if ! npm test 0 | cat; then ls | pytest 0; fi)", True, False),
        # It was not needed.
        ("npm run lint 0 || pytest 0", False, False),
        ("ls; pytest 0", False, False),
    ],
)
async def test_a_check_that_never_ran(
    session: Session, command: str, said: bool, open_still: bool
) -> None:
    output = await run_shell(session, command)
    assert ("\ndid not run: pytest 0\n" in output) is said
    named = _read(session, command, output)
    if said:
        assert not {("pytest", "0")} & (named.passed | named.failed | named.hidden)
        assert (("pytest", "0") in named.unended) is open_still


@needs_bash
async def test_a_code_that_nobody_explains_keeps_the_line_open(session: Session) -> None:
    """The tests passed, and then something ended with 1 that is no plain check."""
    root = Path(session.workspace_path)
    checks = JobChecks(session)
    command = "npm test 0 | tail; python3 show.py | grep nothing"
    output = await run_shell(session, command)
    checks.track(
        [("shell", {"command": command}, ToolResult("1", "shell", "success", output))], root
    )
    assert "exit code 0 from: npm test 0" in output
    assert [check.reason for check in checks.unsettled] == [HIDDEN]


@needs_bash
async def test_a_text_that_another_shell_gets_is_not_read_as_bash_reads_it(
    session: Session,
) -> None:
    """``&>`` leaves the command running in the plain ``sh`` of many computers."""
    root = Path(session.workspace_path)
    checks = JobChecks(session)
    command = "npm test 0; sh <<'SH'\npytest 1 &> made\nSH"
    output = await run_shell(session, command)
    checks.track(
        [("shell", {"command": command}, ToolResult("1", "shell", "success", output))], root
    )
    open_checks = [*checks.failing, *checks.unsettled]
    assert [check.command for check in open_checks] == [" ".join(command.split())]


@needs_bash
async def test_a_check_in_a_function_that_failed_is_not_forgotten(session: Session) -> None:
    """Known is how the first one ended, and only the last of the others gives its code."""
    root = Path(session.workspace_path)
    checks = JobChecks(session)
    runs = 'run() { echo "+ $*"; "$@"; }\nrun pytest 1\nrun npm run build 0'
    command = f'npm test 0; echo "exit: $?"\n{runs}'
    output = await run_shell(session, command)
    checks.track(
        [("shell", {"command": command}, ToolResult("1", "shell", "success", output))], root
    )
    assert [check.names for check in checks.unsettled] == [frozenset({("pytest", "1")})]
    again = ToolResult("2", "shell", "success", "exit code: 0\n── stdout ──\n3 passed")
    checks.track([("shell", {"command": "pytest 1"}, again)], root)
    assert not checks.unsettled


@needs_bash
async def test_a_line_that_leaves_with_a_code_of_its_own_did_not_pass(session: Session) -> None:
    """Each of its checks passed, and the line itself said that something was wrong. It is
    over once the same line ends well."""
    root = Path(session.workspace_path)
    checks = JobChecks(session)
    command = "npm test 0 || exit 1; page=$(python3 app.py) || { echo no page; exit 3; }"
    outputs, reasons, shown = [], [], []
    for _ in range(2):
        outputs.append(await run_shell(session, command))
        ran = ToolResult("1", "shell", "success", outputs[-1])
        checks.track([("shell", {"command": command}, ran)], root)
        reasons.append([check.reason for check in checks.failing])
        shown.append(checks.shown()[-1].ended)
        (root / "app.py").touch()
    assert "exit code 0 from: npm test 0" in outputs[0]
    assert reasons == [["exited with code 3"], []]
    assert "the line itself ended with code 3" in shown[0]
    assert "the line itself" not in shown[1]


@needs_bash
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        # `&>` leaves nothing running there, so the code is that of the last command.
        ("npm test 0 && python3 missing.py &> made", "exited with code 2: python3 missing.py"),
        # Another check passed later, and the line still ends with the code of the first.
        (
            "bad=0; npm test 3 || bad=1; pytest 0 || bad=1; exit $bad",
            "exited with code 3: npm test 3",
        ),
        # What it left running failed.
        ("python3 missing.py & p=$!; npm test 0 | cat; wait $p", "exited with code 2"),
    ],
)
async def test_a_line_that_ends_with_a_failure_failed(
    session: Session, command: str, reason: str
) -> None:
    root = Path(session.workspace_path)
    checks = JobChecks(session)
    output = await run_shell(session, command)
    ran = ToolResult("1", "shell", "success", output)
    checks.track([("shell", {"command": command}, ran)], root)
    assert [check.reason for check in checks.failing] == [reason]


@needs_bash
async def test_a_failure_behind_a_pipe_is_left_open(session: Session) -> None:
    root = Path(session.workspace_path)
    checks = JobChecks(session)
    for code, left in ((1, ["exited with code 1"]), (0, [])):
        for command in (f"npm test {code} | tail -3", f"npm test {code} || true"):
            output = await run_shell(session, command)
            checks.track(
                [("shell", {"command": command}, ToolResult("1", "shell", "success", output))], root
            )
            assert [check.reason for check in checks.failing] == left or code == 0
            assert checks.last == ("failed" if code else "passed")


#: Lines that show what a shell knows of itself, or lean on how it runs things.
SAME = [
    "npm test 0 | tail; echo $_ $? $# $0 $SHLVL $BASH_SUBSHELL $LINENO",
    "true a b; echo $_; npm test 0; echo $_",
    "npm test 3 | cat | tail; echo ${PIPESTATUS[@]}; echo ${PIPESTATUS[@]}",
    "npm test 3; echo $?; echo $?",
    "set -e; npm test 1 || echo no; npm test 1; echo never",
    "set -eu; npm test 0; echo $nothing; echo never",
    "set -o pipefail; npm test 1 | tail; echo $?",
    "set -euo pipefail\nnpm test 1 | tail -1\necho never",
    "(npm test 4; exit 5); echo $?",
    "x=$(npm test 6; echo in); echo $? $x",
    "npm test 0; env | sort | grep -i 'bash\\|tst'; bash -c 'echo ${!__tst*}'",
    "npm test 0; sh -c 'echo $PPID' > /dev/null; echo ${#BASH_SOURCE[@]} ${#FUNCNAME[@]}",
    "while read -r a; do echo got $a; npm test 0; done <<EOF\none\ntwo\nEOF",
    "printf 'a\\nb\\n' | while read -r a; do npm test 0; echo $a; done; echo end",
    "npm test 0 & wait $!; echo $?",
    "sleep 9 & p=$!; npm test 0; kill $p; wait $p 2>/dev/null; echo $?",
    "npm test 1 && echo yes || echo no; false; echo $?",
    "if ! npm test 1; then echo bad; fi; [[ a == b ]]; echo $?; ((1 - 1)); echo $?",
    "case x in x) npm test 1;; esac; echo $?; for ((i=0;i<2;i++)); do npm test $i; done",
    "until npm test 0; do :; done; echo $?; { npm test 3; } 2>&1; echo $?",
    "npm test 0; exit 9",
    "npm test 1; exec sh -c 'exit 4'",
    "npm test 0; kill -TERM $$; echo never",
    "npm test 0; nothing-of-that-name; echo $?",
    "cd web; npm test 0; cd - ; pwd | wc -l; echo 'a b'  \"c  $PWD\" | wc -c",
    "npm test 0; echo \"it's\" 'a\"b' \\$x $'t\\tb'; echo '%s %d'; printf '%s\\n' 'a  b'",
    "IFS=:; x=a:b:c; for w in $x; do echo $w; npm test 0; done",
    "npm test 0; ls /nothing-there; echo err >&2; exit 0",
    "exec 3>&1; npm test 1 >&3; exec 2>/dev/null; ls /nothing-there; npm test 0",
    "npm test 0; eval 'echo $BASH_SUBSHELL; (echo $BASH_SUBSHELL)'; echo $(echo $BASH_SUBSHELL)",
    "npm test 0; [ -t 0 ]; echo $?; read x; echo $?; caller; echo $?",
    "umask 777; npm test 0; echo a > unread; ls",
    # A line that hands on all variables it sets, as before a .env file is read.
    "set -a; a=1; npm test 1 | cat; env | sed 's/=.*//' | sort; (cd web; env | wc -l); ls",
    "set -a; . ./.env; env | sed 's/=.*//' | sort; npm test 0",
]


@needs_bash
@pytest.mark.parametrize("command", SAME)
def test_a_command_runs_as_it_did(tmp_path: Path, programs: Path, command: str) -> None:
    env = {**os.environ, "HOME": str(tmp_path)}
    ran = []
    for watched in (False, True):
        ws = tmp_path / ("b" if watched else "a") / "ws"
        (ws / "web").mkdir(parents=True)
        (ws / ".env").write_text("KEY=of-the-project\n", encoding="utf-8")
        watch = watch_line(command, ws, env) if watched else None
        assert (watch is not None) is watched
        given = {**env, "BASH_ENV": str(watch.path)} if watch is not None else env
        done = subprocess.run(
            ["bash", "-c", command],
            cwd=ws,
            env=given,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        own = f"{ws}"
        out, err = (said.replace(own, "/ws") for said in (done.stdout, done.stderr))
        files = sorted(str(file.relative_to(ws)) for file in ws.rglob("*"))
        ran.append((done.returncode, out, err, files))
        if watch is not None:
            assert watch.path.stat().st_size > watch._begins  # it did write something
            watch.close()
    assert ran[0] == ran[1]


@needs_bash
def test_no_other_processes_run(tmp_path: Path, programs: Path) -> None:
    """The last command takes the place of its shell, as it did: what stops a job by its
    process id has to find the program there."""
    ps = 'ps -o args= --ppid $$ | grep -v "^ps\\|^grep" | sort'
    command = f"npm test 0; (sleep 7) & (cd /; sleep 8) & sleep 0.3; {ps}; kill $(jobs -p)"
    if sys.platform != "linux":
        pytest.skip("asks ps of Linux")
    watch = watch_line(command, tmp_path, os.environ)
    assert watch is not None
    ran = [
        subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True).stdout
        for env in (dict(os.environ), {**os.environ, "BASH_ENV": str(watch.path)})
    ]
    watch.close()
    assert ran[0] == ran[1]
    assert "sleep 7" in ran[0]


@pytest.mark.parametrize(
    "command",
    [
        "npm test",  # its code is the code of the call
        "ls; date | wc",  # no check
        "npm test; echo 'x",  # nobody can take it apart
        "trap 'echo $BASH_COMMAND' DEBUG; npm test; ls",
        "trap 'kill $p' EXIT; npm test; ls",
        "set -x; npm test; ls",
        "set -o functrace; npm test; ls",
        "npm test; echo $-",
        "npm test; declare -F",
        "npm test; set | wc -l",
        "npm test; set -o",
        "BASH_ENV=x npm test; ls",
        "t() { npm test; }; t; ls",
        "function t { npm test; }; t; ls",
        "{ npm test || t() { ls; }; t; } | pytest",
        "(t() { npm test; ls; }; t) | pytest",
    ],
)
def test_what_is_not_watched(tmp_path: Path, programs: Path, command: str) -> None:
    assert watch_line(command, tmp_path, {}) is None
    assert not list((tmp_path / "temp").iterdir())


def test_where_nothing_is_watched(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = "npm test; ls"
    assert watch_line(command, tmp_path, {"BASH_ENV": "/home/me/.env.sh"}) is None
    session.autonomy = True
    assert shell_module.watched(session, command) is None  # a container has its own shell
    session.autonomy = False
    monkeypatch.setattr(shell_watch, "host_shell", lambda: "/bin/sh")
    assert watch_line(command, tmp_path, {}) is None
    monkeypatch.setattr(sys, "platform", "win32")
    assert watch_line(command, tmp_path, {}) is None


@needs_bash
async def test_a_loop_that_never_ends_is_not_written_down(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = "for i in 1 2 3 4 5 6; do true; true; done; npm test 1; ls"
    assert "from: npm test 1" in await run_shell(session, command)
    monkeypatch.setattr(shell_watch, "MAX_COMMANDS", 10)
    assert "from:" not in await run_shell(session, command)
    monkeypatch.setattr(shell_watch, "MAX_COMMANDS", 2000)
    monkeypatch.setattr(shell_watch, "MAX_LOG_BYTES", 100)
    assert "from:" not in await run_shell(session, command)
    assert not _left_behind(session)


@needs_bash
async def test_an_inner_shell_that_stopped_writing_says_nothing_of_its_checks(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    rounds = "for i in 1 2 3 4 5 6; do true; true; done"
    command = f"date; (npm test; touch fails; {rounds}; npm test; date) | cat; ls"
    assert "exit code 1 from: npm test" in await run_shell(session, command)
    (Path(session.workspace_path) / "fails").unlink()
    monkeypatch.setattr(shell_watch, "MAX_COMMANDS", 10)
    assert "from:" not in await run_shell(session, command)


@needs_bash
@pytest.mark.parametrize("inner", [False, True])
async def test_the_commands_of_functions_are_counted_too(
    session: Session, monkeypatch: pytest.MonkeyPatch, inner: bool
) -> None:
    """A line with functions isn't watched, but a file it reads has some: one with a long loop
    took ten times as long to the end of it."""
    lib = "many() { local i; for i in 1 2 3 4 5 6; do true; true; done; true $?; }\n"
    lib += f"{'(many; many)' if inner else 'many'} > made\n"
    (Path(session.workspace_path) / "lib.sh").write_text(lib, encoding="utf-8")
    command = ". ./lib.sh; npm test 1; ls"
    assert "exit code 1 from: npm test 1" in await run_shell(session, command)
    monkeypatch.setattr(shell_watch, "MAX_IN_FUNCTIONS", 10)
    output = await run_shell(session, command)
    # What an inner shell stopped writing says nothing of the line's own checks.
    assert ("exit code 1 from: npm test 1" in output) is inner
    assert "did not run" not in output
    assert not _left_behind(session)


@needs_bash
def test_a_long_loop_in_a_function_is_soon_left_alone(tmp_path: Path, programs: Path) -> None:
    lib = "many() { local i=0; while ((i < 40000)); do i=$((i + 1)); done; }\n"
    (tmp_path / "lib.sh").write_text(lib + "many\ntrap > traps\n", encoding="utf-8")
    command = ". ./lib.sh; npm test 1; ls"
    watch = watch_line(command, tmp_path, dict(os.environ))
    assert watch is not None
    env = {**os.environ, "BASH_ENV": str(watch.path)}
    subprocess.run(["bash", "-c", command], cwd=tmp_path, env=env, capture_output=True, timeout=60)
    assert "DEBUG" not in (tmp_path / "traps").read_text(encoding="utf-8")
    assert watch.path.read_bytes().count(b"\0cut\0") == 1
    watch.close()


@needs_bash
async def test_a_command_that_was_stopped_says_what_had_ended(session: Session) -> None:
    killed = {"timeout_secs": 1, "on_timeout": "kill"}
    output = await run_shell(session, "npm test 1; sleep 30", **killed)
    assert "exit code 1 from: npm test 1" in output
    output = await run_shell(session, "npm test 1 | (cat; sleep 30)", **killed)
    assert "from:" not in output
    assert not _left_behind(session)


@needs_bash
def test_records_that_ran_into_each_other_say_nothing(tmp_path: Path, programs: Path) -> None:
    command = "npm test 1; ls"
    for spoil in (b"\0x\0", b"\0" * 7):
        watch = watch_line(command, tmp_path, {})
        assert watch is not None
        subprocess.run(
            ["bash", "-c", command],
            env={**os.environ, "BASH_ENV": str(watch.path)},
            capture_output=True,
        )
        text = watch.path.read_bytes()
        begins = watch._begins
        watch.path.write_bytes(text[:begins] + spoil + text[begins:])
        assert watch.says(0) == ""
        assert not watch.path.exists()


def test_only_the_app_speaks_there() -> None:
    """What a program prints that looks like it stands below the first stream."""
    word = "exit code 0 from: npm test"
    streams = "── stdout ──\n{}\n── stderr ──\n(empty)"
    assert shell_codes(f"exit code: 0\n{word}\n{streams.format('ok')}") == [("npm test", 0)]
    assert shell_codes(f"exit code: 0\n{streams.format(word)}") == []
    assert shell_codes(word) == []


async def _ended(job: ShellJob) -> None:
    for _ in range(400):
        if job.status != "running":
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the job did not end")


@needs_bash
@pytest.mark.parametrize("adopted", [False, True])
async def test_a_background_job_says_it_too(session: Session, adopted: bool) -> None:
    command = f"sleep {1.5 if adopted else 0}; npm test 1 | tail -3"
    if adopted:
        await run_shell(session, command, timeout_secs=1, on_timeout="background")
    else:
        await run_shell(session, command, background=True)
    job = session.shell_jobs.get("job-1")
    assert job is not None
    await _ended(job)
    read = await shell_job_output(session=session, job_id="job-1")
    assert "exited with code 0" in read
    assert "exit code 1 from: npm test 1\n── new output ──\n" in read
    assert _read(session, command, read.replace("exited with code", "exit code:")).failed
    assert not _left_behind(session)


@needs_bash
async def test_the_model_reads_it_above_a_long_output(session: Session) -> None:
    output = await run_shell(session, "npm test 1 | cat; seq 200000")
    assert output.startswith("exit code: 0\nexit code 1 from: npm test 1\n")
