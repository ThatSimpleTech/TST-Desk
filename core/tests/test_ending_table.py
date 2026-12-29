"""Which ending a job gets from the commands that ran, row by row (TD-5521).

Every check has one last known result: passed, failed, or none. "Done and
checked" needs a pass and no check left without one. "Needs you" is for a check
that failed with nothing passed after its latest failure. Everything else is
"Done, not checked", with the command named.

Each row runs through the real agent loop and the real shell, twice: its
commands once in a chat that has no review, and again in the review round.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.shell_told import BOTH, told
from tests.test_todo_loop import _notes
from tests.test_turn_checks import _ended, _job, _run, _shell
from tests.test_turn_outcome import _call, _list, _say, _write
from tstd.config import LoopEnforcement
from tstd.hooks_config import HookEntry, HooksConfig
from tstd.job_checks import JobChecks
from tstd.mock import Script
from tstd.protocol import SessionState as SessionStateEvent
from tstd.protocol import TodoLoop, TurnComplete
from tstd.session import Session
from tstd.tools.results import ToolResult

__all__ = ["told"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

#: Stand-ins, first on the PATH: a script or a test file ends with the code its
#: ``.code`` file in the current folder holds.
PROGRAMS = {
    "npm": """
[ "$1" = run ] && shift
case "$*" in *--fix*) echo 0 > "$1.code" ;; esac
echo "$1: exit $(cat "$1.code")"
exit "$(cat "$1.code")"
""",
    "node": """
[ "$1" = server.js ] && exec sleep 20
echo "$2: exit $(cat "$2.code")"
exit "$(cat "$2.code")"
""",
    "python": "echo one; echo two\n",
    "curl": "echo '<html>'\n",
    "go": "echo 'go: not found' >&2; exit 127\n",
}
BUILD, TEST, PIPED = "npm run build", "npm test", "npm test 2>&1 | tail -20"
API, WEB = "cd api && npm test", "cd web && npm test"
SERVER = "timeout 1 node server.js"
ONE_FILE = "node --test cart.test.js"
LINT, LINT_FIX = "npm run lint", "npm run lint -- --fix"
LOOP = "for t in lint test; do if ! npm run $t; then echo bad; exit 1; fi; done"
SAVED = "npm test > t.log; rc=$?; if [ $rc -ne 0 ]; then tail t.log; exit $rc; fi"
COUNTED = "bad=0; for p in a b; do if [ ! -f $p ]; then bad=$((bad+1)); fi; done; exit $bad"
GROUP = "if ! (cd web && npm test); then echo bad; exit 1; fi"
LOOKS = {
    "if": "if [ -f notes.txt ]; then grep price notes.txt; fi",
    "and": "[ -f notes.txt ] && grep price notes.txt",
}
PAGE = "if [ ! -s index.html ]; then echo 'no page'; exit 1; fi; echo there"


def _line(command: str) -> str:
    """*command* as the ending names it."""
    return " ".join(command.split())


def _fix(path: str) -> Script:
    """The edit that makes the check of *path* pass."""
    return _write("0", path=f"{path}.code")


@dataclass(frozen=True)
class Row:
    """The commands of one row, and how the job must end."""

    number: str
    commands: list[str | Script]
    outcome: str
    #: The commands the ending names.
    named: list[str] = field(default_factory=list)
    #: What each check ends with at the start; the others pass.
    codes: dict[str, int] = field(default_factory=dict)
    #: What the review round runs, when not the same commands again.
    review: list[str | Script] | None = None
    #: The reason the list's second item is blocked, if it is.
    blocked: str | None = None
    #: How it ends, and what it names, where the shell says how each check ended (TD-5590).
    told: tuple[str, list[str]] | None = None

    def ending(self, told: bool | None) -> tuple[str, list[str]]:
        return self.told if self.told and told else (self.outcome, self.named)


FAILS = {"test": 1}
ROWS = [
    Row("1", [BUILD, PIPED], "unchecked", [PIPED], FAILS, told=("needs_you", [PIPED])),
    Row("2", [PIPED, BUILD], "unchecked", [PIPED], FAILS),
    *[
        Row(
            f"3 {name}, {order}",
            commands,
            "unchecked",
            [hidden],
            FAILS,
            told=("needs_you", [hidden]) if order == "last" else None,
        )
        for name, hidden in {
            "log": "npm test > t.log 2>&1; tail t.log",
            "or-true": "npm test || true",
            "pipe-echo": f"{PIPED}; echo $?",
        }.items()
        for order, commands in {"last": [BUILD, hidden], "first": [hidden, BUILD]}.items()
    ],
    # The exit code printed as the last line is the check's own.
    *[
        row
        for printed in (
            "npm test; echo $?",
            'npm test 2>&1; echo "exit=$?"',
            "npm test\necho exit code: $?",
        )
        for row in (
            Row(f"3 {printed!r} last", [BUILD, printed], "needs_you", [_line(printed)], FAILS),
            Row(f"3 {printed!r} first", [printed, BUILD], "unchecked", [_line(printed)], FAILS),
            Row(f"3 {printed!r} passes", [printed], "checked"),
        )
    ],
    Row("4", [BUILD, TEST], "needs_you", [TEST], FAILS),
    Row("5", [API, WEB], "unchecked", [API], {"api/test": 1}),
    Row("6", [WEB, API], "needs_you", [API], {"api/test": 1}),
    Row("7", [TEST, SERVER], "unchecked", [SERVER]),
    Row("9 script", [TEST, "python show.py | head -3"], "checked"),
    Row("9 page", [TEST, "curl -s localhost:3000/test | head"], "checked"),
    Row("10", [TEST, BUILD], "needs_you", ["Publish it", TEST], FAILS, blocked="No login"),
    Row(
        "11",
        [ONE_FILE, _fix("cart.test.js"), TEST],
        "unchecked",
        [ONE_FILE],
        {"cart.test.js": 1},
        review=[TEST],
    ),
    Row(
        "11 run again",
        [ONE_FILE, _fix("cart.test.js"), TEST, ONE_FILE],
        "checked",
        [],
        {"cart.test.js": 1},
        review=[TEST],
    ),
    Row("12", [TEST], "checked"),
    Row("13", [PIPED, TEST], "checked", review=[TEST]),
    Row("14", [LINT, LINT_FIX, LINT], "checked", [], {"lint": 1}, review=[LINT]),
    # A question that came true is no pass on a line that ended with another code than 0.
    Row("15 loop", [BUILD, LOOP], "needs_you", [LOOP], FAILS),
    Row("15 loop, mended", [LOOP, _fix("test"), LOOP], "checked", [], FAILS, review=[LOOP]),
    Row("15 group", [BUILD, GROUP], "needs_you", [GROUP], {"web/test": 1}),
    Row("15 group passes", [GROUP], "checked"),
    # A look that finds nothing is no check that failed.
    *[
        Row(f"15 look, {name}", [notes, TEST, look], "checked", review=[TEST, look])
        for notes in [_write("Hello", path="notes.txt")]
        for name, look in LOOKS.items()
    ],
    # The line leaves with the code it saved, so it says how the tests ended (TD-5580).
    Row("15 saved code", [BUILD, SAVED], "needs_you", [SAVED], FAILS),
    Row("15 counted", [BUILD, COUNTED], "needs_you", [COUNTED]),
    Row("15 page", [BUILD, PAGE], "needs_you", [PAGE]),
    # The same line ends with 0 once that is mended, and the build passed too.
    Row("15 counted, mended", [COUNTED, "touch a b", COUNTED, BUILD], "checked"),
    Row(
        "15 page, mended",
        [PAGE, _write("Hello", path="index.html"), PAGE, BUILD],
        "checked",
        review=[PAGE, BUILD],
    ),
]


def _both(rows: list[Row]) -> list[object]:
    """Each row once, and one that the shell's word on its checks changes with and without."""
    as_it_is = [pytest.param(None, id="")]
    return [
        pytest.param(row, *way.values, id=f"{row.number} {way.id}".strip(), marks=way.marks)
        for row in rows
        for way in (BOTH if row.told else as_it_is)
    ]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with two parts, whose checks pass, and the stand-ins on the PATH."""
    programs, root = tmp_path / "bin", tmp_path / "work"
    programs.mkdir()
    for name, body in PROGRAMS.items():
        (programs / name).write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
        (programs / name).chmod(0o755)
    for part in (root, root / "api", root / "web"):
        part.mkdir()
        for check in ("build", "test", "lint", "cart.test.js"):
            (part / f"{check}.code").write_text("0", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    return root


def _met(text: str, times: int) -> list[Script]:
    """Replies that say the goal is met, none of them a repeat of the one before."""
    return [_say(f"{text} Look {n}.\n\nGoal: met") for n in range(1, times + 1)]


def _calls(commands: list[str | Script]) -> list[Script]:
    return [_shell(c) if isinstance(c, str) else c for c in commands]


@pytest.mark.parametrize("review", [False, True], ids=["no-review", "review"])
@pytest.mark.parametrize(("row", "told"), _both(ROWS), indirect=["told"])
async def test_the_ending_of_a_row(
    project: Path, row: Row, review: bool, told: bool | None
) -> None:
    if any("timeout" in c for c in row.commands if isinstance(c, str)) and not _has_timeout():
        pytest.skip("this computer has no timeout command")
    for check, code in row.codes.items():
        (project / f"{check}.code").write_text(str(code), encoding="utf-8")
    left = [("Publish it", "blocked", row.blocked)] if row.blocked else []
    script = [
        _list(("Fix the cart", "in_progress", None), *left),
        _write(),
        *_calls(row.commands),
        _list(("Fix the cart", "done", None), *left),
        _say("I ran it."),
    ]
    if review:
        script += _calls(row.commands if row.review is None else row.review)
    session = await _job(
        project,
        [*script, *_met("I ran it.", 6)],
        mode="enforce" if review else "off",
    )
    kinds, ended = _ended(session)
    outcome, named = row.ending(told)
    assert (ended.outcome, [need.text for need in ended.needs]) == (outcome, named)
    if review:
        # The review's own line says the same as the ending.
        end = {"checked": "review_clean", "unchecked": "review_unchecked"}
        assert kinds[-1] == end.get(outcome, kinds[-1])
        assert (kinds[-1] == "review_clean") is (outcome == "checked")
        # The model is told once in the round, and of each command that is left.
        notes = [note for note in _notes(session) if "have not passed" in note]
        left = [need.text for need in ended.needs if need.kind != "blocked"]
        assert len(notes) == bool(left)
        assert all(f"`{command}`" in notes[0] for command in left)


async def test_a_question_takes_back_only_what_it_said(project: Path) -> None:
    """The script failed by itself. That a line whose question had failed as well ends
    with 0 later says nothing of the script, whose own code that line hides."""
    (project / "show.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    (project / "err.log").write_text("bad\n", encoding="utf-8")
    asked = "python3 show.py; if [ -s err.log ]; then exit 1; fi"
    done = _list(("Fix the cart", "done", None))
    runs = _calls(["python3 show.py", asked, "rm err.log", asked, BUILD])
    session = await _job(project, [_write(), *runs, done, *[_say("I ran it.")] * 6], mode="off")
    _, ended = _ended(session)
    assert (ended.outcome, [n.text for n in ended.needs]) == ("unchecked", ["python3 show.py"])


async def test_two_lines_that_ask_the_same_of_other_files(project: Path) -> None:
    """Each is settled by itself, although `$p` stands for both."""
    ask = "for p in {}; do if [ ! -f $p ]; then exit 1; fi; done"
    first, second = ask.format("a b"), ask.format("c d")
    done = _list(("Fix the cart", "done", None))
    for mended, left in ((["touch a b", first], [second]), (["touch c d", second], [])):
        runs = _calls([first, second, *mended, BUILD])
        session = await _job(project, [_write(), *runs, done, *[_say("I ran it.")] * 6], mode="off")
        _, ended = _ended(session)
        assert [need.text for need in ended.needs] == left


# ── The review rounds are used up ────────────────────────────────────────

#: What the last round allowed runs, and how the job must end after it.
LAST_ROUND = [
    # The one ending the limit changes: nobody will look again.
    Row("a different pass", [_write("y"), TEST, BUILD], "needs_you", [TEST], FAILS),
    Row("a different pass, no edit", [TEST, BUILD], "needs_you", [TEST], FAILS),
    Row(
        "no result after it",
        [TEST, _write("y"), PIPED],
        "needs_you",
        [TEST],
        FAILS,
        told=("needs_you", [PIPED]),
    ),
    Row("still fails", [_write("y"), BUILD, TEST], "needs_you", [TEST], FAILS),
    Row("blocked", [_write("y"), TEST], "needs_you", ["Publish it"], blocked="No login"),
    # Nothing is left, so the job is judged as in the table.
    Row("fixed", [TEST, _fix("test"), TEST, BUILD], "checked", [], FAILS),
    Row("fixed, not run again", [TEST, BUILD, _fix("test"), BUILD], "needs_you", [TEST], FAILS),
    Row(
        "never failed",
        [_write("y"), PIPED, BUILD],
        "unchecked",
        [PIPED],
        told=("checked", []),
    ),
]


async def _review(project: Path, row: Row, rounds: int) -> tuple[list[str], TurnComplete]:
    """The end of a job whose first review round runs the row's commands."""
    for check, code in row.codes.items():
        (project / f"{check}.code").write_text(str(code), encoding="utf-8")
    left = [("Publish it", "blocked", row.blocked)] if row.blocked else []
    done = _list(("Fix the cart", "done", None), *left)
    ran = _met("I ran it.", 6)
    script = [_write(), done, _say("Fixed."), *_calls(row.commands), *ran]
    return _ended(await _job(project, script, review_rounds=rounds))


@pytest.mark.parametrize(("row", "told"), _both(LAST_ROUND), indirect=["told"])
async def test_the_ending_after_the_last_round_allowed(
    project: Path, row: Row, told: bool | None
) -> None:
    kinds, ended = await _review(project, row, rounds=1)
    assert (ended.outcome, [need.text for need in ended.needs]) == row.ending(told)
    assert kinds.count("review_started") == 1


async def test_a_different_pass_before_the_last_round_is_not_checked(project: Path) -> None:
    """The limit is the one place where this ending needs the person."""
    row = Row("a different pass", [TEST, BUILD], "unchecked", [TEST], FAILS)
    _, ended = await _review(project, row, rounds=2)
    assert (ended.outcome, [need.text for need in ended.needs]) == (row.outcome, row.named)


@pytest.mark.parametrize(
    ("ran", "outcome"), [([], "unchecked"), ([BUILD], "checked")], ids=["nothing run", "a pass"]
)
async def test_an_edit_that_failed_in_the_last_round_is_no_check(
    project: Path, ran: list[str | Script], outcome: str
) -> None:
    """The build passed before the round. The round's own checks say how it ends."""
    script = [
        *_calls([_write(), BUILD]),
        _list(("Fix the cart", "done", None)),
        _say("Fixed."),
        *_calls([_write("y", path="../outside.txt"), *ran]),
        *_met("That is all.", 4),
    ]
    kinds, ended = _ended(await _job(project, script, review_rounds=1))
    assert kinds == ["review_started", "review_limit"]
    assert ended.outcome == outcome


async def test_a_last_round_a_hook_sent_on_is_judged_by_its_own_checks(project: Path) -> None:
    """The round first ended with nothing run; then the hook asked, and the check passed."""
    asked = project / "asked"
    block = json.dumps({"decision": "block", "reason": "Run the build."})
    command = f"test -e {asked} || {{ touch {asked}; echo '{block}'; }}"
    script = [
        _write(),
        _list(("Fix the cart", "done", None)),
        *_met("Nothing to add.", 3),
        *_calls([_write("y"), BUILD]),
        *_met("It builds.", 3),
    ]
    hooks = HooksConfig(stop=[HookEntry(command=command)])
    kinds, ended = _ended(await _job(project, script, review_rounds=1, hooks=hooks))
    assert kinds == ["review_started", "review_unchecked", "review_limit"]
    assert ended.outcome == "checked"


@pytest.mark.parametrize("scheduled", [False, True], ids=["chat", "scheduled"])
async def test_an_item_left_open_in_the_last_round_ends_the_job(
    project: Path, scheduled: bool
) -> None:
    """Before the limit the chat pauses and waits; after it nobody is asked to resume."""
    (project / "test.code").write_text("1", encoding="utf-8")
    script = [
        _write(),
        _list(("Fix the cart", "done", None)),
        _say("Fixed."),
        *_calls([TEST, BUILD]),
        _list(("Fix the cart", "done", None), ("Fix the total", "in_progress", None)),
        *[_say("The total is still wrong.")] * 4,
    ]
    session = await _job(project, script, review_rounds=1, scheduled=scheduled)
    kinds, ended = _ended(session)
    assert ended.outcome == "needs_you"
    assert [need.text for need in ended.needs] == ["Fix the total", TEST]
    assert kinds == ["review_started", "review_limit"]
    events = session.event_log.all_events
    loop = [e for e in events if isinstance(e, TodoLoop)]
    # Told once that the item is open, as in any round; then the job ends.
    assert [e.kind for e in loop][-3:] == ["review_started", "sent_back", "review_limit"]
    assert "paused" not in [e.kind for e in loop]
    assert (loop[-1].open_items, loop[-1].next_item) == (1, "Fix the total")
    assert not any(isinstance(e, SessionStateEvent) and e.state == "paused" for e in events)


async def test_row_8_a_program_that_is_not_there_does_not_need_you(project: Path) -> None:
    """ "Is Go installed?" The answer is no, and that is a right answer."""
    asked = _list(("Look for Go", "in_progress", None))
    done = _list(("Look for Go", "done", None))
    script = [
        asked,
        _shell("go version"),
        done,
        *_met("No, Go is not installed.", 6),
    ]
    _, ended = await _run(project, script)
    assert ended.outcome != "needs_you"
    assert ended.needs == []


# ── The same rule in other forms ─────────────────────────────────────────


async def _ends(
    project: Path, *commands: str | Script, mode: LoopEnforcement = "off"
) -> tuple[str | None, list[str]]:
    """The outcome of a job that ran *commands*, and what it names."""
    script = [_write(), *_calls(list(commands)), *_met("I ran it.", 6)]
    _, ended = await _run(project, script, mode=mode)
    return ended.outcome, [need.text for need in ended.needs]


@pytest.mark.parametrize("told", BOTH, indirect=True)
@pytest.mark.parametrize("mode", ["off", "remind", "enforce", "end_check"])
async def test_every_loop_mode_ends_the_same(
    project: Path, mode: LoopEnforcement, told: bool
) -> None:
    (project / "test.code").write_text("1", encoding="utf-8")
    outcome = "needs_you" if told else "unchecked"
    assert await _ends(project, BUILD, PIPED, mode=mode) == (outcome, [PIPED])


@pytest.mark.parametrize("told", BOTH, indirect=True)
@pytest.mark.parametrize(
    ("command", "needs_you"),
    [
        ("npm test; npm run build", True),
        ("npm test; npm run build | tail -3", True),
        ("npm test | tail -3; npm run build 2>&1 | tail -3", True),
        ("npm test 2>&1 | tail -3; npm run build && ls", True),
        # The second may be the right way to run what the first did.
        ("npm test || npm run build", False),
        ("npm test || npm run build | cat", False),
        ("if ! npm test; then npm run build | cat; fi", False),
    ],
)
async def test_a_check_that_passed_after_it_in_the_line_settles_nothing(
    project: Path, command: str, needs_you: bool, told: bool
) -> None:
    """TD-5608: a pipe behind the second check made another ending of the same failure."""
    (project / "test.code").write_text("1", encoding="utf-8")
    outcome = "needs_you" if needs_you and told else "unchecked"
    assert (await _ends(project, command))[0] == outcome


@pytest.mark.parametrize("mode", ["off", "remind", "enforce", "end_check"])
async def test_every_loop_mode_says_that_you_are_needed(
    project: Path, mode: LoopEnforcement
) -> None:
    (project / "test.code").write_text("1", encoding="utf-8")
    assert await _ends(project, BUILD, TEST, mode=mode) == ("needs_you", [TEST])


@pytest.mark.parametrize(
    "command",
    [
        "npm test && echo PASS || echo FAIL",
        "cd . && npm test | grep exit",
        "{ npm test; } 2>&1 | tail -3",
        "npm test; true",
    ],
)
async def test_other_ways_to_hide_how_the_tests_went(project: Path, command: str) -> None:
    (project / "test.code").write_text("1", encoding="utf-8")
    assert await _ends(project, command, BUILD) == ("unchecked", [command])


@pytest.mark.parametrize(
    ("command", "printed", "failing", "left"),
    [
        # Only bash knows PIPESTATUS, so these results are written out, not run.
        ('npm test | tail; echo "tests ended with ${PIPESTATUS[0]}."', "with 1.", True, True),
        ('npm test | tail; echo "tests ended with ${PIPESTATUS[0]}."', "with 0.", False, False),
        # `tail`'s own code.
        ('npm test | tail; echo "tests ended with $?."', "with 0.", False, True),
        ('npm test; echo "tests ended with $?."', "with 1.", True, True),
        # The command wrote the line that ends its output, so nobody knows the last one.
        ('npm test; echo "tests ended with $?."', "with 1.\n── stderr ──\nx", False, True),
    ],
)
def test_a_printed_exit_code_is_read_from_the_last_line(
    command: str, printed: str, failing: bool, left: bool
) -> None:
    output = f"exit code: 0\n── stdout ──\n1 test\ntests ended {printed}\n\n── stderr ──\n(empty)"
    ran = ToolResult(tool_call_id="1", name="shell", status="success", output=output)
    work = JobChecks(Session("/work"))
    work.track([("shell", {"command": command}, ran)], None)
    assert (bool(work.failing), bool(work.left)) == (failing, left)
    if failing:
        assert work.failing[0].reason == "exited with code 1"


@pytest.mark.parametrize(
    "started",
    [{"timeout_secs": 1}, {"background": True}],
    ids=["stopped-at-the-time-limit", "in-the-background-and-never-read"],
)
async def test_tests_that_never_ended_are_named(
    project: Path, started: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = "npm test -- slow"
    (project.parent / "bin" / "npm").write_text(
        '#!/bin/sh\ncase "$*" in *slow) exec sleep 20 ;; esac\n', encoding="utf-8"
    )
    run = _call("shell", command=slow, **started)
    assert await _ends(project, run, BUILD) == ("unchecked", [slow])


@pytest.mark.parametrize(
    ("api", "web"),
    [
        ("(cd api && npm test)", "(cd web && npm test)"),
        ('cd "$PWD/api" && npm test', 'cd "$PWD/web" && npm test'),
        ("cd api && npm run build", "cd web && npm run build"),
        ("cd {root}/api && npm test", "cd {root}/web && npm test"),
    ],
    ids=["group", "pwd", "build", "whole-path"],
)
async def test_a_check_belongs_to_its_folder(project: Path, api: str, web: str) -> None:
    api, web = (line.replace("{root}", str(project)) for line in (api, web))
    for check in ("test", "build"):
        (project / "api" / f"{check}.code").write_text("1", encoding="utf-8")
    assert await _ends(project, api, web) == ("unchecked", [api])


async def test_the_same_folder_however_it_is_written(project: Path) -> None:
    (project / "api" / "test.code").write_text("1", encoding="utf-8")
    again = f"cd {project}/api && npm test"
    assert await _ends(project, API, _fix("api/test"), again) == ("checked", [])


@pytest.mark.parametrize(
    "asks", ["go version", "which go && go version", "go --version", "go -V", "go -version"]
)
async def test_asking_for_a_version_changes_no_ending(project: Path, asks: str) -> None:
    assert await _ends(project, TEST, asks) == ("checked", [])


async def test_a_program_that_is_not_there_did_not_fail(project: Path) -> None:
    """127: nothing ran, so nothing is known, and it is named."""
    assert await _ends(project, TEST, "go test ./...") == ("unchecked", ["go test ./..."])


@pytest.mark.parametrize(
    "server",
    [
        f"{SERVER} | head -5",
        f"{SERVER} || true",
        "node server.js & P=$!; sleep 1; kill $P",
        _call("shell", command="node server.js", timeout_secs=1),
        _call("shell", command="node server.js", background=True),
    ],
    ids=["head", "or-true", "kill", "time-limit", "background"],
)
async def test_a_server_tried_after_the_tests_takes_nothing_back(
    project: Path, server: str | Script
) -> None:
    assert await _ends(project, TEST, server) == ("checked", [])


@pytest.mark.parametrize("edit", [_write("y"), "cp web/test.code api/x"], ids=["file", "command"])
@pytest.mark.parametrize("told", BOTH, indirect=True)
async def test_a_pass_stands_until_the_next_edit(
    project: Path, edit: str | Script, told: bool
) -> None:
    assert await _ends(project, TEST, PIPED) == ("checked", [])
    after = ("checked", []) if told else ("unchecked", [PIPED])
    assert await _ends(project, TEST, edit, PIPED) == after
    (project / "test.code").write_text("1", encoding="utf-8")
    outcome = "needs_you" if told else "unchecked"
    assert await _ends(project, BUILD, edit, PIPED) == (outcome, [PIPED])


def _has_timeout() -> bool:
    return shutil.which("timeout") is not None
