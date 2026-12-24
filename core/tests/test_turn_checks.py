"""A failed check stands, and only its own exit code settles it (TD-5520, TD-5521).

"Found nothing to fix" and "Done and checked" followed tests that failed when
any other command ran after them, or when their output went through ``tail``.
Each loop test runs the real agent loop and reads the review and the turn's end.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import _python, make_shell_dispatcher
from tests.test_turn_outcome import _call, _exits, _list, _say, _write
from tstd.config import LoopConfig, LoopEnforcement
from tstd.mock import MockProvider, Script
from tstd.protocol import TodoLoop, TurnComplete
from tstd.router import TierRouter
from tstd.session import Session

START = [
    _list(("Header", "in_progress", None)),
    _write(),
    _exits(0),
    _list(("Header", "done", None)),
    _say("Yes, the script ran."),
]


def _shell(command: str) -> Script:
    return _call("shell", command=command)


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
    return f"{_python('pass').split(' -c ', 1)[0]} {name}.py"


async def _run(
    root: Path,
    script: list[Script],
    *,
    mode: LoopEnforcement = "enforce",
    goal: str | None = None,
) -> tuple[list[str], TurnComplete]:
    """The kinds of the review's events, and the turn's end."""
    session = Session(str(root))
    session.goal = goal
    dispatcher = make_shell_dispatcher(root)
    mock = MockProvider(sequences={"test-brain": script, "test-worker": [_say("GREEN")] * 5})
    config = make_config().model_copy(update={"loop": LoopConfig(enforcement=mode)})
    router = TierRouter(lead_turns=80)
    runner = await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    await session.add_user_message("Build the page.")
    await wait_for_turn(session, 1, 10.0)
    await runner.cancel()
    events = session.event_log.all_events
    kinds = [e.kind for e in events if isinstance(e, TodoLoop) and e.kind.startswith("review_")]
    return kinds, [e for e in events if isinstance(e, TurnComplete)][-1]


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
    assert [(n.kind, n.reason) for n in ended.needs] == [("check", "exited with code 1")]


async def test_another_check_that_passed_does_not_settle_it_either(tmp_path: Path) -> None:
    tests, build = _suite(tmp_path, "unit", 1), _suite(tmp_path, "build", 0)
    round_calls = [_shell(tests), _shell(build), _say("It builds.")]
    kinds, ended = await _run(tmp_path, [*START, *round_calls * 3])
    assert kinds == ["review_started", "review_failed"]
    assert ended.outcome == "needs_you"
    assert ["unit.py" in n.text for n in ended.needs] == [True]


async def test_every_check_that_still_fails_is_listed(tmp_path: Path) -> None:
    unit, lint = _suite(tmp_path, "unit", 1), _suite(tmp_path, "lint", 2)
    round_calls = [_shell(unit), _shell(lint), _say("Both fail.")]
    _, ended = await _run(tmp_path, [*START, *round_calls * 3])
    assert ended.outcome == "needs_you"
    assert [n.reason for n in ended.needs] == ["exited with code 1", "exited with code 2"]


async def test_the_same_check_passing_settles_it(tmp_path: Path) -> None:
    unit = _suite(tmp_path, "unit", 1, 0)
    kinds, ended = await _run(
        tmp_path, [*START, _shell(unit), _shell(f"cd . && {unit} 2>&1"), *[_say()] * 3]
    )
    assert kinds == ["review_started", "review_clean"]
    assert (ended.outcome, ended.needs) == ("checked", [])


async def test_once_the_work_is_edited_any_check_that_passes_settles_it(tmp_path: Path) -> None:
    unit, build = _suite(tmp_path, "unit", 1), _suite(tmp_path, "build", 0)
    kinds, ended = await _run(
        tmp_path,
        [*START, _shell(unit), _write("y"), _shell(build), _say(), _shell(build), *[_say()] * 3],
    )
    assert kinds[-1] == "review_clean"
    assert ended.outcome == "checked"


async def test_one_off_code_replaced_by_other_code_is_not_checked(tmp_path: Path) -> None:
    """Nobody can tell whether the second script checks what the first one did."""
    kinds, ended = await _run(tmp_path, [*START, _exits(2), _exits(0), *[_say()] * 3])
    assert kinds == ["review_started", "review_unchecked"]
    assert (ended.outcome, ended.needs) == ("unchecked", [])


# ── Only the check's own exit code counts ────────────────────────────────


async def test_a_check_piped_into_another_command_is_not_checked(tmp_path: Path) -> None:
    unit = _suite(tmp_path, "unit", 1)
    piped = [_shell(f"{unit} 2>&1 | tail -5"), _say("All good.")]
    kinds, ended = await _run(tmp_path, [*START, *piped * 3])
    assert kinds == ["review_started", "review_unchecked"]
    assert (ended.outcome, ended.needs) == ("unchecked", [])


@pytest.mark.parametrize("mode", ["off", "remind", "enforce", "end_check"])
async def test_making_a_folder_checks_nothing(tmp_path: Path, mode: LoopEnforcement) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _shell("mkdir -p dist"),
        _list(("Header", "done", None)),
        *[_say("Yes, the folder is there.")] * 6,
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
    assert [(n.kind, n.reason) for n in ended.needs] == [("check", "exited with code 1")]


async def test_a_goal_judged_met_still_checks_the_job(tmp_path: Path) -> None:
    _, ended = await _run(tmp_path, [_write(), *[_say()] * 6], mode="off", goal="The page works")
    assert (ended.outcome, ended.needs) == ("checked", [])
