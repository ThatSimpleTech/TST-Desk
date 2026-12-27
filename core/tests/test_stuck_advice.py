"""A stuck job gets the stronger model's advice: before its last review round, when the
agent gives up on a check that fails, and before the turn pauses.

Each test runs the real agent loop against the scripted mock provider: the
team's brain opens the chat, its worker does the work, and the brain's next
call, if there is one, is the app asking it for advice.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.test_delegate import _bind_runtime
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_turn_checks import PYTHON
from tests.test_turn_outcome import _call, _list, _say, _write
from tstd.config import LoopConfig, ModelConfig
from tstd.fallback import BackupChain, TurnBackups
from tstd.goal_end import FORMS
from tstd.job_checks import JobChecks
from tstd.mock import MockProvider, Script
from tstd.protocol import CostUpdate, TaskListItem, TodoLoop, TurnComplete, WorkGoal
from tstd.provider import ChatMessage, content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.todo_notes import NOTE_PREFIX
from tstd.tools.consult import CONTEXT_CHAR_CAP
from tstd.tools.results import ToolResult

ADVICE = "The margin is set twice. Remove the one in reset.css, then run the check."
FAILS = "FAILED header: expected 0 px, got 3 px"
KEY = "sk-ant-api03-" + "Ab3dEf6hIj9kLm2n" * 5


def _unit(root: Path, *codes: int, says: str = FAILS) -> str:
    """A check that ends with *codes*, one per run, and says why when it fails."""
    (root / "codes.txt").write_text("\n".join(map(str, codes)), encoding="utf-8")
    (root / "unit.py").write_text(
        "import pathlib, sys\n"
        "left = pathlib.Path('codes.txt')\n"
        "first, *rest = left.read_text().split()\n"
        "left.write_text('\\n'.join(rest or [first]))\n"
        f"print({says!r} if int(first) else 'ok')\n"
        "sys.exit(int(first))\n",
        encoding="utf-8",
    )
    return f"{PYTHON} unit.py"


def _shell(command: str) -> Script:
    return _call("shell", command=command)


#: The brain's one call to open the chat; the worker takes over from there.
OPENS = [_list(("Header", "in_progress", None))]
BLOCKED = _list(("Header", "blocked", "unit.py still fails"))
DONE = _list(("Header", "done", None))


TRIED = "Tried again, still off.\n\nGoal: needs the user, a font that fits the space"


def _gives_up(check: str) -> list[Script]:
    """The worker tries once, blocks the item, and changes nothing in review round 1."""
    return [
        _write("margin: 3px"),
        _shell(check),
        BLOCKED,
        _say("The header is still off."),
        _shell(check),
        _say("It still fails.\n\nGoal: needs the user, I do not know what else to try"),
    ]


def _keeps_trying(check: str, rounds: int) -> list[Script]:
    """The worker blocks the item, then changes the work in each of *rounds* rounds."""
    script = [_write("margin: 3px"), _shell(check), BLOCKED, _say("Still off.")]
    for n in range(rounds):
        script += [_write(f"margin: {n + 4}px"), _shell(check), _say(TRIED)]
    return script


class Ran:
    """One finished turn, as the window and the models saw it."""

    def __init__(self, session: Session, mock: MockProvider) -> None:
        self.session, self.mock = session, mock
        events = session.event_log.all_events
        self.loop = [e for e in events if isinstance(e, TodoLoop) and e.kind not in ("goal_set",)]
        self.kinds = [e.kind for e in self.loop]
        self.ended = [e for e in events if isinstance(e, TurnComplete)][-1]
        #: The app's requests to a stronger model carry no tools.
        self.asked = [c for c in mock.calls if not c.tools]
        self.worker = [c for c in mock.calls if c.model == "test-worker"]

    @property
    def context(self) -> str:
        [request] = self.asked
        return content_as_text(request.messages[1].content)

    def notes(self) -> str:
        return "\n".join(
            content_as_text(m.content) for m in self.session.conversation if m.role == "user"
        )


async def _start(
    root: Path,
    worker: list[Script],
    advice: list[Script] | None = None,
    *,
    config: ModelConfig | None = None,
    scheduled: bool = False,
    lead_turns: int = 1,
    opens: list[Script] = OPENS,
    message: str = "Build the page: the header sits at the top.",
    **loop: Any,
) -> tuple[Session, MockProvider]:
    session = Session(str(root))
    session.scheduled_run = scheduled
    dispatcher = make_shell_dispatcher(root)
    brain = [*opens, *([_say(ADVICE)] if advice is None else advice)]
    mock = MockProvider(sequences={"test-brain": brain, "test-worker": worker})
    config = (config or make_config()).model_copy(update={"loop": LoopConfig(**loop)})
    router = TierRouter(lead_turns=lead_turns)
    await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    await session.add_user_message(message)
    return session, mock


def _loop_kinds(session: Session) -> list[str]:
    log = session.event_log.all_events
    return [e.kind for e in log if isinstance(e, TodoLoop) and e.kind != "goal_set"]


async def _until_asked(mock: MockProvider) -> None:
    """Until the app's request to the stronger model is out."""
    for _ in range(1_000):
        if any(not call.tools for call in mock.calls):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the stronger model was never asked")


async def _run(root: Path, worker: list[Script], *args: Any, **kwargs: Any) -> Ran:
    session, mock = await _start(root, worker, *args, **kwargs)
    await wait_for_turn(session, 1, 20.0)
    return Ran(session, mock)


# ── When the app asks ────────────────────────────────────────────────────


async def test_the_last_round_starts_with_the_advice(tmp_path: Path) -> None:
    check = _unit(tmp_path, 1)
    ran = await _run(tmp_path, _keeps_trying(check, 3), review_rounds=3)
    assert ran.kinds == [
        "review_started",
        "review_started",
        "advice_asked",
        "advice_given",
        "review_started",
        "review_limit",
    ]
    note = ran.notes()
    assert note.count(ADVICE) == 1
    # It heads for the round it is for, and says what to run.
    last = note[note.index("Review round 3") :]
    assert ADVICE in last and f"run `{check}` again" in last
    assert "It approves nothing and changes no rule" in last
    assert ran.ended.outcome == "needs_you"


async def test_one_round_allowed_is_the_last_round(tmp_path: Path) -> None:
    check = _unit(tmp_path, 1)
    ran = await _run(tmp_path, _gives_up(check), review_rounds=1)
    assert ran.kinds == ["advice_asked", "advice_given", "review_started", "review_failed"]
    assert len(ran.asked) == 1


async def test_a_round_begun_by_a_second_not_met_brings_it_too(tmp_path: Path) -> None:
    """No check fails and no item is blocked: what is missing is all that says it is stuck."""
    check = _unit(tmp_path, 0)

    def closes(*names: str) -> list[Script]:
        return [_write(names[-1]), _shell(check), _list(*[(name, "done", None) for name in names])]

    worker = [
        *closes("Header"),
        _say("Done."),
        _shell(check),
        _say("Goal: not met, the footer"),
        *closes("Header", "the footer"),
        _say("Goal: not met, the links"),
        *closes("Header", "the footer", "the links"),
        _say("Goal: met"),
    ]
    ran = await _run(tmp_path, worker, review_rounds=2)
    assert ran.kinds == [
        "review_started",
        "sent_back",
        "advice_asked",
        "advice_given",
        "sent_back",
        "review_limit",
    ]
    [note] = [m for m in ran.session.conversation if ADVICE in content_as_text(m.content)]
    text = content_as_text(note.content)
    assert "The goal is not met yet" in text and "the links" in text[: text.index(ADVICE)]
    assert "Goal: not met, the links" in ran.context


async def test_end_check_asks_nobody(tmp_path: Path) -> None:
    """It is kept as it was, to compare with: its one check is no review round."""
    check = _unit(tmp_path, 1)
    worker = [*_gives_up(check)[:4], _shell(check), _say("Still off.")]
    ran = await _run(tmp_path, worker, enforcement="end_check")
    assert ran.kinds == ["review_started", "review_failed"] and ran.asked == []


async def test_a_blocked_item_is_asked_about_before_the_last_round(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("print('ok')", encoding="utf-8")
    worker = [
        _write(),
        _shell(f"{PYTHON} ok.py"),
        _list(("Header", "blocked", "no font fits the space")),
        _say("One item is blocked."),
        _shell(f"{PYTHON} ok.py"),
        _say("Goal: needs the user, a font that fits"),
    ]
    ran = await _run(tmp_path, worker, review_rounds=1)
    assert ran.kinds[:2] == ["advice_asked", "advice_given"]
    assert "reason: no font fits the space" in ran.context
    assert "run its check again" in ran.notes()


# ── The agent gives up while a check fails ───────────────────────────────

NEEDS_FONT = "Goal: needs the user, a font"
LOOKS = [_call("fs_list", path=".")]


def _fixes(check: str) -> list[Script]:
    """The worker does what the advice says; the round after it finds nothing."""
    fixed = [_write("margin: 0"), _shell(check), DONE, _say("Yes, unit.py passes.")]
    return [*fixed, _shell(check), _say("The header is at the top.\n\nGoal: met")]


@pytest.mark.parametrize("rounds", [0, 5])
async def test_giving_up_with_rounds_left_brings_the_advice_and_the_next_round(
    tmp_path: Path, rounds: int
) -> None:
    check = _unit(tmp_path, 1, 1, 0)
    worker = [*_gives_up(check), *_fixes(check)]
    ran = await _run(tmp_path, worker, review_rounds=rounds)
    assert ran.kinds == [
        "review_started",
        "advice_asked",
        "advice_given",
        "review_started",
        "review_started",
        "review_clean",
    ]
    note = ran.notes()
    second = note[note.index("Review round 2") : note.index("Review round 3")]
    assert ADVICE in second and f"run `{check}` again" in second
    assert (ran.ended.outcome, ran.ended.needs) == ("checked", [])
    assert len(ran.asked) == 1 and len(ran.worker) == len(worker)


@pytest.mark.parametrize(
    "gives_up",
    [
        [_say("Still off.")] * 4,
        [_say("Still off."), _say("The page is built.\n\nGoal: met")],
        [_say("Still off."), *[_say("Not done: the header\n\nGoal: met")] * 2],
    ],
    ids=["nothing said", "met", "met, with a part not done"],
)
async def test_only_the_failing_check_counts_and_not_what_the_reply_says(
    tmp_path: Path, gives_up: list[Script]
) -> None:
    """A round that changed nothing after "run the checks", however the reply ends."""
    check = _unit(tmp_path, 1, 0)
    worker = [_write("margin: 3px"), _shell(check), BLOCKED, _say("Still off."), *gives_up]
    worker += _fixes(check)
    ran = await _run(tmp_path, worker)
    assert ran.kinds[:4] == ["review_started", "advice_asked", "advice_given", "review_started"]
    assert (ran.ended.outcome, ran.ended.needs) == ("checked", [])
    # What it said before is no answer any more, and nothing went on the list for it.
    assert [(i.content, i.status) for i in ran.session.task_list] == [("Header", "done")]
    assert len(ran.worker) == len(worker)


async def test_giving_up_again_ends_the_turn(tmp_path: Path) -> None:
    """One call a turn: the last round brings none after it."""
    check = _unit(tmp_path, 1)
    worker = [*_gives_up(check), _shell(check), _say(f"No.\n\n{NEEDS_FONT}")]
    ran = await _run(tmp_path, worker, review_rounds=2)
    assert ran.kinds == [
        "review_started",
        "advice_asked",
        "advice_given",
        "review_started",
        "review_failed",
    ]
    assert ran.ended.outcome == "needs_you"
    assert len(ran.asked) == 1 and len(ran.worker) == len(worker)


async def test_the_old_review_gets_it_too(tmp_path: Path) -> None:
    check = _unit(tmp_path, 1)
    worker = [*_gives_up(check), _shell(check), _say("Still off.")]
    ran = await _run(tmp_path, worker, review="basic")
    assert ran.kinds.count("advice_asked") == 1
    assert ran.kinds[-2:] == ["review_started", "review_failed"]


async def test_a_job_without_a_list_gets_a_round_too(tmp_path: Path) -> None:
    check = _unit(tmp_path, 1, 0)
    worker = [_write("margin: 3px"), _shell(check), _say("It fails."), *[_say(NEEDS_FONT)] * 2]
    worker += [_write("margin: 0"), _shell(check), _say("It is right.\n\nGoal: met")]
    ran = await _run(tmp_path, worker, opens=LOOKS)
    assert ran.kinds == [
        "list_asked",
        "compared",
        "advice_asked",
        "advice_given",
        "review_started",
        "review_clean",
    ]
    assert (ran.ended.outcome, ran.ended.needs) == ("checked", [])
    assert len(ran.worker) == len(worker)


async def test_a_question_about_the_checks_is_answered_and_nobody_is_asked(tmp_path: Path) -> None:
    """The check fails, and that is the answer: nothing was to be changed."""
    check = _unit(tmp_path, 1)
    worker = [_shell(check), _say("No, the header check fails."), _say("Goal: met")]
    ran = await _run(tmp_path, worker, opens=LOOKS, message="Do the checks pass?")
    assert ran.asked == [] and ran.kinds == ["list_asked", "compared"]
    assert (ran.ended.outcome, ran.ended.needs) == (None, [])
    assert len(ran.worker) == len(worker)


@pytest.mark.parametrize(
    ("message", "runs_it", "asked"),
    [
        ("now make it blue", False, False),
        ("Please put a short comment above the first line of the page", False, False),
        ("now make it blue", True, True),
        ("continue", False, True),
    ],
    ids=["a short order", "in a file of that job", "it ran again", "the job goes on"],
)
async def test_a_check_that_only_the_last_job_left_does_not_bring_it(
    tmp_path: Path, message: str, runs_it: bool, asked: bool
) -> None:
    """It still counts in how this job ends: only the stronger model is not asked for it."""
    check = _unit(tmp_path, 1)
    first = [_write("margin: 3px"), _shell(check), _say("It fails."), *[_say(NEEDS_FONT)] * 2]
    first += [_shell(check), _say(NEEDS_FONT)]
    second = [_write("blue"), *([_shell(check)] if runs_it else []), _say("Done.")]
    session, mock = await _start(
        tmp_path, [*first, *second, *[_say("Goal: met")] * 9], [_say(ADVICE)] * 2, opens=LOOKS
    )
    await wait_for_turn(session, 1, 20.0)
    kinds = _loop_kinds(session)
    assert kinds.count("advice_asked") == 1
    await session.add_user_message(message)
    await wait_for_turn(session, 2, 20.0)
    ran = Ran(session, mock)
    assert ("advice_asked" in _loop_kinds(session)[len(kinds) :]) is asked
    assert len(ran.asked) == 1 + asked
    assert (ran.ended.outcome, [n.kind for n in ran.ended.needs][:1]) == ("needs_you", ["check"])


@pytest.mark.parametrize("listed", [False, True], ids=["no list", "a list"])
@pytest.mark.parametrize(
    ("message", "runs_it"),
    [("continue", False), ("Try again.", True), ("Fix the check now.", True)],
)
async def test_only_a_check_is_left_and_the_message_goes_on(
    tmp_path: Path, message: str, runs_it: bool, listed: bool
) -> None:
    """The job did all its steps, and its check fails. Told to go on, the agent repairs
    something and runs no check. The app's note asks for the one that is left, and an agent
    that runs it then sees it fail; after "continue" the advice comes without that."""
    check = _unit(tmp_path, 1)
    first = [_write("margin: 3px"), _shell(check), _say("It fails."), *[_say("Goal: met")] * 2]
    order = [_list(("Set the margin", "in_progress", None))] if listed else []
    ticks = [_list(("Set the margin", "done", None))] if listed else []
    second = [*order, _write("margin: 2px"), *ticks, _say("I set it.")]
    second += [_shell(check)] if runs_it else []
    session, mock = await _start(
        tmp_path, [*first, *second, *[_say("Goal: met")] * 9], [_say(ADVICE)] * 2, opens=LOOKS
    )
    await wait_for_turn(session, 1, 20.0)
    assert [(i.content, i.status) for i in session.task_list if i.status != "done"] == []
    before, seen = len(_loop_kinds(session)), len(mock.calls)
    await session.add_user_message(message)
    await wait_for_turn(session, 2, 20.0)
    asked = "review_started" if listed else "compared"
    kinds = _loop_kinds(session)[before:]
    assert kinds.index(asked) < kinds.index("advice_asked")
    last = [content_as_text(call.messages[-1].content) for call in mock.calls[seen:]]
    note = next(text for text in last if "Before you end" in text).partition(NOTE_PREFIX)[2]
    assert f"`{check}` (exited with code 1)" in note
    assert note.endswith(FORMS)


async def test_a_blocked_step_alone_does_not_bring_it(tmp_path: Path) -> None:
    """Such a step often waits for something that only the person has."""
    check = _unit(tmp_path, 0)
    blocked = _list(("Header", "blocked", "the logo comes on Monday"))
    worker = [_write(), _shell(check), blocked, _say("One waits."), _shell(check)]
    ran = await _run(tmp_path, [*worker, _say("Goal: needs the user, the logo")])
    assert ran.asked == [] and ran.kinds == ["review_started", "review_clean"]
    assert ran.ended.outcome == "needs_you"


async def test_giving_up_without_advice_ends_as_before(tmp_path: Path) -> None:
    ran = await _run(tmp_path, _gives_up(_unit(tmp_path, 1)), [_say("  ")])
    assert ran.kinds == ["review_started", "advice_asked", "advice_failed", "review_failed"]
    assert ran.ended.outcome == "needs_you"
    assert [n.kind for n in ran.ended.needs] == ["blocked", "check"]
    assert len(ran.worker) == 6


async def test_stop_while_the_agent_that_gave_up_waits_for_advice(tmp_path: Path) -> None:
    slow = Script(kind="stream", content="slow " * 40, chunk_delay=0.25)
    session, mock = await _start(tmp_path, _gives_up(_unit(tmp_path, 1)), [slow])
    await _until_asked(mock)
    calls = len(mock.calls)
    await session.stop_turn()
    await wait_for_turn(session, 1, 3.0)
    assert Ran(session, mock).kinds == ["review_started", "advice_asked"]
    assert len(mock.calls) == calls


# ── Before the turn pauses with items open ───────────────────────────────

STOPS_TWICE = [_write("margin: 3px"), _say("I will stop here."), _say("There is nothing to add.")]


async def test_advice_comes_before_the_first_pause(tmp_path: Path) -> None:
    check = _unit(tmp_path, 0)
    worker = [
        *STOPS_TWICE,
        _shell(check),
        DONE,
        _say("Yes, unit.py passes."),
        _shell(check),
        _say("All good.\n\nGoal: met"),
    ]
    ran = await _run(tmp_path, worker)
    assert ran.kinds == [
        "sent_back",
        "advice_asked",
        "advice_given",
        "sent_back",
        "review_started",
        "review_clean",
    ]
    [note] = [m for m in ran.session.conversation if ADVICE in content_as_text(m.content)]
    text = content_as_text(note.content)
    assert "Next: 1. Header" in text and "stopped twice with items still open" in text
    assert note.check and note.steer
    [request] = ran.asked
    assert "stopped twice with todo items still open" in content_as_text(
        request.messages[1].content
    )
    assert ran.ended.outcome == "checked"
    assert len(ran.worker) == len(worker)


@pytest.mark.parametrize("advice", [ADVICE, "  "], ids=["with advice", "without"])
async def test_a_model_that_stops_again_pauses_as_before(tmp_path: Path, advice: str) -> None:
    session, mock = await _start(tmp_path, [*STOPS_TWICE, _say("No.")], [_say(advice)])
    async with asyncio.timeout(10):
        while "paused" not in _loop_kinds(session):  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    given = ["advice_given", "sent_back"] if advice == ADVICE else ["advice_failed"]
    assert _loop_kinds(session) == ["sent_back", "advice_asked", *given, "paused"]
    assert len([c for c in mock.calls if not c.tools]) == 1
    await session.stop_turn()
    await wait_for_turn(session, 1, 5.0)


async def _paused(session: Session, times: int = 1) -> None:
    async with asyncio.timeout(10):
        while _loop_kinds(session).count("paused") < times:  # noqa: ASYNC110
            await asyncio.sleep(0.02)


async def test_try_again_is_the_same_turn_and_continue_a_new_one(tmp_path: Path) -> None:
    """The stronger model is asked once a turn, and a turn that failed goes on as that turn."""
    failed = Script(kind="error", status_code=401, error_code="auth_error")
    again = [_say("The header is still off."), _say("It is off.")]
    asked_anew = [_say("I stop here."), _say("I stop."), _say("No.")]
    worker = [*STOPS_TWICE, failed, *again, *asked_anew]
    session, mock = await _start(tmp_path, worker, [_say(ADVICE), _say(ADVICE)])
    await wait_for_turn(session, 1, 20.0)
    assert _loop_kinds(session) == ["sent_back", "advice_asked", "advice_given", "sent_back"]
    assert session.retry_turn() is None
    await _paused(session)
    assert _loop_kinds(session)[4:] == ["sent_back", "paused"]
    await session.stop_turn()
    await wait_for_turn(session, 2, 5.0)
    await session.add_user_message("continue")
    await _paused(session, 2)
    assert _loop_kinds(session)[6:] == [
        *("sent_back", "advice_asked", "advice_given", "sent_back", "paused")
    ]
    assert len([c for c in mock.calls if not c.tools]) == 2
    await session.stop_turn()
    await wait_for_turn(session, 3, 5.0)


async def test_a_scheduled_run_asks_before_it_ends_with_items_open(tmp_path: Path) -> None:
    ran = await _run(tmp_path, [*STOPS_TWICE, _say("No.")], scheduled=True)
    assert ran.kinds == ["sent_back", "advice_asked", "advice_given", "sent_back"]
    assert ran.ended.outcome == "needs_you"


# ── When it does not ─────────────────────────────────────────────────────


async def test_a_job_that_is_right_makes_no_call(tmp_path: Path) -> None:
    check = _unit(tmp_path, 1, 0)
    worker = [
        _write("margin: 3px"),
        _shell(check),
        _write("margin: 0"),
        _shell(check),
        DONE,
        _say("Yes, unit.py passes."),
        _shell(check),
        _say("All good.\n\nGoal: met"),
    ]
    ran = await _run(tmp_path, worker, review_rounds=1)
    assert ran.asked == [] and ran.kinds == ["review_started", "review_clean"]
    assert ran.ended.outcome == "checked"


def _one_model() -> ModelConfig:
    config = make_config()
    preset = config.presets["test"]
    config.presets["test"] = preset.model_copy(update={"brain": preset.worker})
    return config


def _off() -> ModelConfig:
    config = make_config()
    config.consult = config.consult.model_copy(update={"tiers": []})
    return config


@pytest.mark.parametrize("why", ["one-model", "consult-off", "brain-does-the-work"])
async def test_without_a_stronger_model_the_job_ends_as_before(tmp_path: Path, why: str) -> None:
    check = _unit(tmp_path, 1)
    config = {"one-model": _one_model, "consult-off": _off}.get(why, make_config)()
    worker = _gives_up(check)
    if why == "consult-off":
        session, mock = await _start(tmp_path, worker, config=config, review_rounds=1)
    else:
        # One model for both roles, or a brain that keeps the lead, does it all.
        session = Session(str(tmp_path))
        dispatcher = make_shell_dispatcher(tmp_path)
        slug = "test-worker" if why == "one-model" else "test-brain"
        mock = MockProvider(sequences={slug: [*OPENS, *worker]})
        config = config.model_copy(update={"loop": LoopConfig(review_rounds=1)})
        router = TierRouter(lead_turns=1 if why == "one-model" else 80)
        await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
        await session.add_user_message("Build the page.")
    await wait_for_turn(session, 1, 20.0)
    ran = Ran(session, mock)
    assert ran.asked == []
    assert ran.kinds == ["review_started", "review_failed"]
    assert ran.ended.outcome == "needs_you"


def _worker_session(root: Path) -> tuple[Session, ModelConfig]:
    session = Session(str(root))
    runtime = _bind_runtime(session, make_shell_dispatcher(root), MockProvider())
    session.acting_tier = "worker"
    return session, runtime.config


def test_a_worker_on_a_backup_that_is_the_brains_model_has_nobody_to_ask(tmp_path: Path) -> None:
    from tstd.stuck_advice import adviser_for

    session, config = _worker_session(tmp_path)
    assert (found := adviser_for(session)) is not None and found.model == "test-brain"
    worker = config.tier("worker")
    session.turn_backups = TurnBackups()
    chain = BackupChain("worker", [worker, config.tier("brain")], position=1)
    session.turn_backups.chains["worker"] = chain
    assert adviser_for(session) is None


def test_nobody_is_asked_past_a_spend_cap(tmp_path: Path) -> None:
    from tstd.stuck_advice import adviser_for

    session, _ = _worker_session(tmp_path)
    caps = session.boundary_config.caps.model_copy(update={"spend_usd": 0.0})
    session.boundary_config = session.boundary_config.model_copy(update={"caps": caps})
    assert adviser_for(session) is None


# ── What it sends ────────────────────────────────────────────────────────


async def test_it_sends_the_goal_the_failure_and_the_changes(tmp_path: Path) -> None:
    check = _unit(tmp_path, 1)
    ran = await _run(tmp_path, _gives_up(check), review_rounds=1)
    [request] = ran.asked
    assert [m.role for m in request.messages] == ["system", "user"]
    context = ran.context
    assert "Build the page: the header sits at the top." in context
    assert "Quality: Loads fast" in context
    assert "[blocked] Header | reason: unit.py still fails" in context
    assert f"Failed: `{check}` exited with code 1." in context
    assert FAILS in context
    assert "+margin: 3px" in context
    assert "The header is still off." in context


async def test_keys_are_taken_out_of_what_is_sent_and_of_the_answer(tmp_path: Path) -> None:
    check = _unit(tmp_path, 1, says=f"{FAILS} {KEY}")
    worker = _gives_up(check)
    worker[0] = _write(f"margin: 3px; /* {KEY} */")
    ran = await _run(tmp_path, worker, [_say(f"Use {KEY} instead.")], review_rounds=1)
    assert FAILS in ran.context and KEY not in ran.context
    given = next(e for e in ran.loop if e.kind == "advice_given")
    assert given.advice is not None and "instead." in given.advice and KEY not in given.advice


def test_what_it_sends_fits_what_consult_may_send(tmp_path: Path) -> None:
    from tstd.stuck_advice import advice_context

    session = Session(str(tmp_path))
    session.conversation.append(ChatMessage(role="user", content="ask " * 5_000))
    session.conversation.append(ChatMessage(role="assistant", content="said " * 5_000))
    long = {"content": "c" * 200, "status": "blocked", "note": "n" * 500, "check": "k" * 300}
    session.task_list = [TaskListItem.model_validate(long)] * 50
    session.work_goal = WorkGoal(request="r" * 600, quality="q" * 600, check="c" * 600)
    vars(session)["verify_diffs"] = [f"+old {n}" * 200 for n in range(50)] + ["+newest " * 9_000]
    work = JobChecks(session)
    for n in range(5):
        output = "exit code: 1\n" + "o" * 50_000 + f"end {n}"
        result = ToolResult(tool_call_id="c", name="shell", status="success", output=output)
        work.track([("shell", {"command": f"python t{n}.py " + "a" * 400}, result)], tmp_path)
    text = advice_context(session, work)
    assert len(text) <= CONTEXT_CHAR_CAP
    assert "end 4" in text and "end 2" in text and "end 1" not in text
    assert "+newest" in text


# ── The meter, failures and Stop ─────────────────────────────────────────


async def test_the_call_is_on_the_stronger_models_meter_line(tmp_path: Path) -> None:
    ran = await _run(tmp_path, _gives_up(_unit(tmp_path, 1)), review_rounds=1)
    tracker = ran.session.cost_tracker
    assert tracker is not None
    [call] = [c for c in tracker.calls if c.source == "consult"]
    assert call.tier == "brain"
    assert any(isinstance(e, CostUpdate) for e in ran.session.event_log.all_events)
    # The app's own call leaves the model's consults alone.
    assert ran.session.consult_tally.used == 0
    asked, given = (e for e in ran.loop if e.kind.startswith("advice_"))
    assert (asked.model, asked.advice) == ("test-brain", None)
    assert (given.model, given.advice) == ("test-brain", ADVICE)


@pytest.mark.parametrize(
    "answer",
    [Script(kind="error", content="no such model", status_code=404), _say("  ")],
    ids=["error", "empty"],
)
async def test_no_advice_changes_nothing_else(tmp_path: Path, answer: Script) -> None:
    ran = await _run(tmp_path, _gives_up(_unit(tmp_path, 1)), [answer], review_rounds=1)
    assert ran.kinds == ["advice_asked", "advice_failed", "review_started", "review_failed"]
    assert ran.ended.outcome == "needs_you" and ran.ended.failed is False
    assert "stronger model" not in ran.notes()


async def test_stop_ends_the_call_and_the_turn(tmp_path: Path) -> None:
    slow = Script(kind="stream", content="slow " * 40, chunk_delay=0.25)
    session, mock = await _start(tmp_path, _gives_up(_unit(tmp_path, 1)), [slow], review_rounds=1)
    await _until_asked(mock)
    calls = len(mock.calls)
    await session.stop_turn()
    await wait_for_turn(session, 1, 3.0)
    ran = Ran(session, mock)
    assert ran.kinds == ["advice_asked"]
    assert len(mock.calls) == calls  # nothing is asked after Stop
    assert ran.ended.outcome is None


async def test_a_message_sent_meanwhile_is_answered_next(tmp_path: Path) -> None:
    slow = Script(kind="stream", content="Remove it. " * 4, chunk_delay=0.1)
    check = _unit(tmp_path, 1)
    worker = [*_gives_up(check), _say("Read it.\n\nGoal: needs the user, a font")]
    session, mock = await _start(tmp_path, worker, [slow], review_rounds=1)
    await _until_asked(mock)
    await session.add_user_message("Use the blue header instead.")
    await wait_for_turn(session, 2, 10.0)
    ran = Ran(session, mock)
    assert "advice_given" in ran.kinds
    seen = [c for c in ran.worker if "blue header" in str([m.content for m in c.messages])]
    assert seen and seen[0].tools


async def test_a_scheduled_run_asks_too(tmp_path: Path) -> None:
    ran = await _run(tmp_path, _gives_up(_unit(tmp_path, 1)), review_rounds=1, scheduled=True)
    assert ran.kinds[:2] == ["advice_asked", "advice_given"]


async def test_the_advice_is_not_the_persons_words(tmp_path: Path) -> None:
    ran = await _run(tmp_path, _gives_up(_unit(tmp_path, 1)), review_rounds=1)
    [note] = [m for m in ran.session.conversation if ADVICE in content_as_text(m.content)]
    assert note.check and note.steer
