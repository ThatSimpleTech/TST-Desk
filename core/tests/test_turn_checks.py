"""A failed check stands, and only its own exit code settles it (TD-5520, TD-5521).

"Found nothing to fix" and "Done and checked" followed tests that failed when
any other command ran after them, or when their output went through ``tail``. A
check that failed needs its own pass; when only something else passed after it,
the job is "Done, not checked" and names it.
Each loop test runs the real agent loop and reads the review and the turn's end.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.shell_told import BOTH, told
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import _python, make_shell_dispatcher
from tests.test_turn_outcome import _call, _exits, _list, _say, _write
from tstd.config import DEFAULT_REVIEW_ROUNDS, LoopConfig, LoopEnforcement
from tstd.hooks_config import HooksConfig
from tstd.mock import MockProvider, Script
from tstd.protocol import TodoLoop, TurnComplete, TurnNeed
from tstd.router import TierRouter
from tstd.session import Session

__all__ = ["told"]
PYTHON = _python("pass").split(" -c ", 1)[0]


def _shell(command: str) -> Script:
    return _call("shell", command=command)


START = [
    _list(("Header", "in_progress", None)),
    _write(),
    _exits(0),
    _list(("Header", "done", None)),
    _say("Yes, the script ran."),
]


def _suite(root: Path, name: str, *codes: int) -> str:
    """A check in *root* that ends with *codes*, one per run; its command line."""
    (root / f"{name}.codes").write_text("\n".join(map(str, codes)), encoding="utf-8")
    (root / f"{name}.py").write_text(
        "import pathlib, sys\n"
        f"left = pathlib.Path({f'{name}.codes'!r})\n"
        "first, *rest = left.read_text().split()\n"
        "left.write_text('\\n'.join(rest or [first]))\n"
        "sys.exit(int(first))\n",
        encoding="utf-8",
    )
    return f"{PYTHON} {name}.py"


async def _job(
    root: Path,
    script: list[Script],
    *,
    mode: LoopEnforcement = "enforce",
    goal: str | None = None,
    review_rounds: int = DEFAULT_REVIEW_ROUNDS,
    scheduled: bool = False,
    hooks: HooksConfig | None = None,
) -> Session:
    """The chat, once the job in it has ended."""
    session = Session(str(root))
    session.goal = goal
    session.scheduled_run = scheduled
    dispatcher = make_shell_dispatcher(root)
    mock = MockProvider(sequences={"test-brain": script, "test-worker": [_say("GREEN")] * 5})
    loop = LoopConfig(enforcement=mode, review_rounds=review_rounds)
    config = make_config().model_copy(update={"loop": loop, "hooks": hooks or HooksConfig()})
    router = TierRouter(lead_turns=80)
    runner = await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    await session.add_user_message("Build the page.")
    await wait_for_turn(session, 1, 10.0)
    await runner.cancel()
    return session


async def _run(
    root: Path,
    script: list[Script],
    *,
    mode: LoopEnforcement = "enforce",
    goal: str | None = None,
) -> tuple[list[str], TurnComplete]:
    """The kinds of the review's events, and the turn's end."""
    return _ended(await _job(root, script, mode=mode, goal=goal))


def _ended(session: Session) -> tuple[list[str], TurnComplete]:
    events = session.event_log.all_events
    kinds = [e.kind for e in events if isinstance(e, TodoLoop) and e.kind.startswith("review_")]
    return kinds, [e for e in events if isinstance(e, TurnComplete)][-1]


def _left(ended: TurnComplete) -> list[TurnNeed]:
    """What the turn's end names, without its last: these agents never say whether the
    goal is met."""
    assert ended.needs[-1].kind == "unclear"
    return ended.needs[:-1]


# ── A failed check stands ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "after",
    ["mkdir -p dist", "git init -q . && git add -A", "rm -rf build", "echo done"],
    ids=["mkdir", "git", "rm", "echo"],
)
async def test_another_command_does_not_settle_a_check_that_failed(
    tmp_path: Path, after: str
) -> None:
    round_calls = [_exits(1), _shell(after), _say("2 tests still fail.")]
    kinds, ended = await _run(tmp_path, [*START, *round_calls * 3])
    assert kinds == ["review_started", "review_failed"]
    assert ended.outcome == "needs_you"
    assert [(n.kind, n.reason) for n in _left(ended)] == [("check", "exited with code 1")]


async def test_another_check_that_passed_leaves_it_not_checked(tmp_path: Path) -> None:
    """Nobody can tell what the build says about the tests: the command is named."""
    tests, build = _suite(tmp_path, "unit", 1), _suite(tmp_path, "build", 0)
    round_calls = [_shell(tests), _shell(build), _say("It builds.")]
    kinds, ended = await _run(tmp_path, [*START, *round_calls * 3])
    assert kinds == ["review_started", "review_unchecked"]
    assert ended.outcome == "unchecked"
    assert [(n.kind, "unit.py" in n.text) for n in _left(ended)] == [("unsettled", True)]


@pytest.mark.parametrize(
    "note",
    [
        _write("2 tests still fail", path="NOTES.md"),
        _shell("echo '2 failed' > ../out.log"),
        _shell("cat > report.txt <<'EOF'\n2 failed\nEOF"),
        _write("y"),
    ],
    ids=["note", "log", "report", "edit"],
)
async def test_a_failed_check_needs_its_own_pass_whatever_is_written_after_it(
    tmp_path: Path, note: Script
) -> None:
    unit, build = _suite(tmp_path, "unit", 1), _suite(tmp_path, "build", 0)
    script = [*START, _shell(unit), note, _shell(build), _say(), _shell(build), *[_say()] * 4]
    kinds, ended = await _run(tmp_path, script)
    assert kinds[-1] == "review_unchecked"
    assert ended.outcome == "unchecked"
    assert [(n.kind, "unit.py" in n.text) for n in _left(ended)] == [("unsettled", True)]


@pytest.mark.parametrize(
    ("command", "again"),
    [
        # It never ends by itself, so its last run is no failure either.
        (f"timeout 1 {PYTHON} -m http.server 0", "unsettled"),
        (f"diff {PYTHON} /dev/null", "check"),
        ("test -f dist.js", "check"),
        (f"{PYTHON} tests/no_such_file.py", "check"),
    ],
    ids=["stopped-server", "diff", "not-built-yet", "typo"],
)
@pytest.mark.parametrize("last", [False, True], ids=["once", "run-again"])
async def test_the_latest_run_of_a_command_that_does_not_pass_decides(
    tmp_path: Path, command: str, again: str, last: bool
) -> None:
    """The tests passed after it, so the job is done, and the command is named.

    When it fails once more after them, nothing passed since: that needs you.
    """
    round_calls = [_shell(command), _exits(0), _say("It starts, and the tests pass.")]
    script = [*START, *round_calls, *([_shell(command)] if last else []), *[_say()] * 3]
    kinds, ended = await _run(tmp_path, script)
    needs_you = last and again == "check"
    assert kinds == ["review_started", "review_failed" if needs_you else "review_unchecked"]
    assert ended.outcome == ("needs_you" if needs_you else "unchecked")
    assert [(n.kind, n.text) for n in _left(ended)] == [(again if last else "unsettled", command)]


async def test_a_server_the_tool_stopped_takes_nothing_back(tmp_path: Path) -> None:
    server = _call("shell", command=f"{PYTHON} -m http.server 0", timeout_secs=1)
    kinds, ended = await _run(tmp_path, [*START, _exits(0), server, *[_say("Goal: met")] * 3])
    assert kinds == ["review_started", "review_clean"]
    assert (ended.outcome, ended.needs) == ("checked", [])


async def test_failing_again_after_an_edit_needs_you(tmp_path: Path) -> None:
    unit = _suite(tmp_path, "unit", 1)
    script = [*START, _shell(unit), _exits(0), _write("y"), _say(), _shell(unit), *[_say()] * 4]
    kinds, ended = await _run(tmp_path, script)
    assert kinds[-1] == "review_failed"
    assert ended.outcome == "needs_you"
    assert [(n.kind, n.reason) for n in _left(ended)] == [("check", "exited with code 1")]


async def test_a_note_read_again_is_no_pass_after_a_failure(tmp_path: Path) -> None:
    unit, note = _suite(tmp_path, "unit", 1), "NOTES.md"
    read = _call("fs_read", path=note)
    script = [*START, _shell(unit), _write("2 fail", path=note), read, *[_say()] * 5]
    kinds, ended = await _run(tmp_path, script)
    assert kinds[-1] == "review_failed"
    assert ended.outcome == "needs_you"


async def test_every_check_that_still_fails_is_listed(tmp_path: Path) -> None:
    unit, lint = _suite(tmp_path, "unit", 1), _suite(tmp_path, "lint", 2)
    round_calls = [_shell(unit), _shell(lint), _say("Both fail.")]
    _, ended = await _run(tmp_path, [*START, *round_calls * 3])
    assert ended.outcome == "needs_you"
    assert [n.reason for n in _left(ended)] == ["exited with code 1", "exited with code 2"]


async def test_the_same_check_passing_settles_it(tmp_path: Path) -> None:
    unit = _suite(tmp_path, "unit", 1, 0)
    kinds, ended = await _run(
        tmp_path, [*START, _shell(unit), _shell(f"cd . && {unit} 2>&1"), *[_say("Goal: met")] * 3]
    )
    assert kinds == ["review_started", "review_clean"]
    assert (ended.outcome, ended.needs) == ("checked", [])


# ── Only the check's own exit code counts ────────────────────────────────


async def test_a_check_piped_into_another_command_is_not_checked(tmp_path: Path) -> None:
    unit = _suite(tmp_path, "unit", 1)
    piped = [_shell(f"{unit} 2>&1 | tail -5"), _say("All good.\n\nGoal: met")]
    kinds, ended = await _run(tmp_path, [*START, *piped * 3])
    assert kinds == ["review_started", "review_unchecked"]
    assert (ended.outcome, ended.needs) == ("unchecked", [])


async def test_a_look_through_a_pipe_leaves_the_pass_before_it(tmp_path: Path) -> None:
    look = f"{PYTHON} -c 'print(1)' | head -3"
    kinds, ended = await _run(tmp_path, [*START, _exits(0), _shell(look), *[_say("Goal: met")] * 3])
    assert kinds == ["review_started", "review_clean"]
    assert (ended.outcome, ended.needs) == ("checked", [])


@pytest.mark.parametrize(
    ("change", "outcome"),
    [("true", "checked"), ("cp bad.py test_page.py", "unchecked")],
    ids=["same", "replaced"],
)
@pytest.mark.parametrize("mode", ["off", "enforce"])
@pytest.mark.parametrize("told", BOTH, indirect=True)
async def test_a_check_that_passed_and_ran_again_through_a_pipe(
    tmp_path: Path, change: str, outcome: str, mode: LoopEnforcement, told: bool
) -> None:
    """Its own pass stands while nothing was edited since, by a command either."""
    unit = _suite(tmp_path, "test_page", 0)
    (tmp_path / "bad.py").write_text("raise SystemExit('2 failed')", encoding="utf-8")
    start = [START[0], _write(), _shell(unit), *START[3:]]
    piped = [_shell(change), _shell(f"{unit} 2>&1 | tail -5"), _say("All good.\n\nGoal: met")]
    begin = [_write(), _shell(unit)] if mode == "off" else start
    kinds, ended = await _run(tmp_path, [*begin, *piped * 3], mode=mode)
    assert ended.outcome == ("needs_you" if told and outcome == "unchecked" else outcome)
    assert ["test_page.py" in n.text for n in ended.needs] == [True] * (outcome == "unchecked")
    if mode == "enforce":
        # Replacing the file is an edit, so another round looks; the same line again is not.
        says = "review_failed" if told else "review_unchecked"
        rounds, says = (1, "review_clean") if outcome == "checked" else (2, says)
        assert kinds == ["review_started"] * rounds + [says]


@pytest.mark.parametrize("edited", [True, False])
async def test_a_failed_check_run_again_through_a_pipe(tmp_path: Path, edited: bool) -> None:
    """After an edit nobody can tell any more; without one it still fails."""
    unit = _suite(tmp_path, "unit", 1)
    again = [*([_write("y")] if edited else []), _shell(f"{unit} | tail -5")]
    _, ended = await _run(tmp_path, [_write(), _shell(unit), *again, *[_say()] * 3], mode="off")
    assert ended.outcome == ("unchecked" if edited else "needs_you")
    assert [n.kind for n in ended.needs] == ["unsettled" if edited else "check"]


async def test_a_round_that_ran_no_check_is_never_followed_by_done_and_checked(
    tmp_path: Path,
) -> None:
    kinds, ended = await _run(tmp_path, [*START, *[_say("Looks good.\n\nGoal: met")] * 3])
    assert kinds == ["review_started", "review_unchecked"]
    assert (ended.outcome, ended.needs) == ("unchecked", [])


@pytest.mark.parametrize("mode", ["off", "remind", "enforce", "end_check"])
async def test_making_a_folder_checks_nothing(tmp_path: Path, mode: LoopEnforcement) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _shell("mkdir -p dist"),
        _list(("Header", "done", None)),
        *[_say("Yes, the folder is there.\n\nGoal: met")] * 6,
    ]
    _, ended = await _run(tmp_path, script, mode=mode)
    assert (ended.outcome, ended.needs) == ("unchecked", [])


async def test_a_failed_check_needs_you_with_no_review_round(tmp_path: Path) -> None:
    script = [_write(), _exits(1), _shell("sleep 0"), *[_say()] * 3]
    _, ended = await _run(tmp_path, script, mode="off")
    assert ended.outcome == "needs_you"


# ── With a goal in words ─────────────────────────────────────────────────


async def test_a_goal_judged_met_does_not_hide_a_check_that_failed(tmp_path: Path) -> None:
    """The worker judges the reply's words, not the command that exited 1."""
    round_calls = [_exits(1), _say("All done.")]
    kinds, ended = await _run(tmp_path, [*START, *round_calls * 3], goal="The page works")
    assert kinds == ["review_started", "review_failed"]
    assert ended.outcome == "needs_you"
    assert [(n.kind, n.reason) for n in _left(ended)] == [("check", "exited with code 1")]


async def test_a_goal_judged_met_still_checks_the_job(tmp_path: Path) -> None:
    _, ended = await _run(tmp_path, [_write(), *[_say()] * 6], mode="off", goal="The page works")
    assert (ended.outcome, ended.needs) == ("checked", [])
