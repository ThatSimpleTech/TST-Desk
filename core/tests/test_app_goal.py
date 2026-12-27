"""A goal is never skipped: the app writes it when the model does not (TD-5524).

Told once, then given only ``task_list``, a model that still writes no goal gets
one from the person's own words, and the work goes on. The loop tests run the
real agent loop against the scripted provider and read which tools each request
offered.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from tests.test_chat_history import with_plan_note
from tests.test_goal_steps import FINISH, GOAL, _call, _list, _notes, _results, _say, _write
from tests.test_goal_steps import _run as _run_turn
from tstd.app_goal import APP_CHECK, APP_QUALITY, REQUEST_MAX_CHARS, app_goal, says_what_to_do
from tstd.attachments import DecodedAttachment, render_user_content
from tstd.config import LoopEnforcement
from tstd.goal_steps import GATE_CODE, LIST_ONLY, NO_GOAL
from tstd.hooks import HOOK_BLOCKED_NOTE
from tstd.local_time import sent_now, with_sent_note
from tstd.mock import MockProvider, Script
from tstd.protocol import (
    AssistantDelta,
    ConversationReset,
    DaemonEvent,
    TodoLoop,
    TurnComplete,
    UserTurn,
    WorkGoal,
)
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.session_goal import goal_directive
from tstd.task_list import (
    carry_text,
    fold_summary,
    keep_task_list_visible,
    restore_task_list,
)
from tstd.worker_jobs import WorkerJob

pytestmark = pytest.mark.goal_gate

ASKED = "Build a one-page site for the bakery, with its opening hours."
BUILT = [_say("Built the page.")] * 6
_PICTURE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}


# ── Helpers ──────────────────────────────────────────────────────────────


async def _run(
    workspace: Path,
    brain: list[Script],
    message: str = "Write notes.txt saying hello.",
    mode: LoopEnforcement = "enforce",
    scheduled: bool = False,
) -> tuple[Session, MockProvider]:
    """The turn with the app's own setting: asked per finished item, not per change."""
    return await _run_turn(workspace, brain, message, mode, "per_item", scheduled=scheduled)


def _page(n: int, tool: str = "file") -> Script:
    if tool == "file":
        return _write(f"v{n}\n", path="index.html")
    return _call("shell", command=f"echo v{n} > index.html")


def _offered(mock: MockProvider) -> list[str]:
    """What each request offered: only ``task_list``, or every tool."""
    names = [{t.function.name for t in call.tools or [] if t.function} for call in mock.calls]
    return ["list" if offered == {"task_list"} else "all" for offered in names]


async def _ends(session: Session, n: int = 1) -> TurnComplete:
    """The end of turn *n*, however long sixty edits take on a busy computer."""
    for _ in range(1500):
        ends = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
        if len(ends) >= n:
            return ends[n - 1]
        await asyncio.sleep(0.02)
    raise TimeoutError(f"turn {n} did not end")


def _goal_events(session: Session) -> list[tuple[str, bool]]:
    events = session.event_log.all_events
    return [
        (e.kind, e.by_app) for e in events if isinstance(e, TodoLoop) and e.kind.startswith("goal_")
    ]


def _refused(session: Session) -> list[str]:
    return [r.output for r in _results(session) if r.error_code == GATE_CODE]


def _from_app(request: str) -> WorkGoal:
    return WorkGoal(request=request, quality=APP_QUALITY, check=APP_CHECK)


# ── The work goes on ─────────────────────────────────────────────────────


@pytest.mark.parametrize("tool", ["file", "shell"])
@pytest.mark.parametrize("scheduled", [False, True], ids=["chat", "scheduled"])
async def test_sixty_edits_with_no_goal_build_the_page(
    tmp_path: Path, tool: str, scheduled: bool
) -> None:
    """The model that was sent back sixty times, and whose page was never made."""
    script = [*[_page(n, tool) for n in range(60)], *BUILT]
    session, mock = await _run(tmp_path, script, ASKED, scheduled=scheduled)
    ended = await _ends(session)

    assert (tmp_path / "index.html").read_text() == "v59\n"
    assert all(need.kind != "goal" for need in ended.needs)
    # Told once, told again, and the third time the app wrote it.
    assert _refused(session) == [NO_GOAL, f"{NO_GOAL} {LIST_ONLY}"]
    assert session.work_goal == _from_app(ASKED)
    assert _goal_events(session) == [("goal_set", True)]
    # One request offers the list alone; the others have every tool.
    offered = _offered(mock)
    assert offered[:4] == ["all", "all", "list", "all"]
    assert offered.count("list") == 1


async def test_the_model_is_told_what_the_app_wrote(tmp_path: Path) -> None:
    session, _ = await _run(tmp_path, [*[_page(n) for n in range(4)], *BUILT], ASKED)
    await _ends(session)
    told = [note for note in _notes(session) if ASKED in note]
    assert len(told) == 1
    assert "the app wrote it from the user's message" in told[0]
    assert "rewrite it with task_list" in told[0]
    assert APP_QUALITY in told[0] and APP_CHECK in told[0]


async def test_the_app_invents_no_list(tmp_path: Path) -> None:
    session, _ = await _run(tmp_path, [*[_page(n) for n in range(4)], *BUILT], ASKED)
    await _ends(session)
    assert session.task_list == []
    # The loop still asks for one, as it does whenever work begins without it.
    kinds = [e.kind for e in session.event_log.all_events if isinstance(e, TodoLoop)]
    assert kinds == ["goal_set", "list_asked"]


async def test_the_model_writes_it_when_the_list_is_all_it_has(tmp_path: Path) -> None:
    script = [
        _write("a\n"),
        _write("b\n"),
        _list(("Write the notes", "in_progress")),
        _write("hello\n"),
        _call("fs_read", path="notes.txt"),
        *FINISH,
    ]
    session, mock = await _run(tmp_path, script)
    await _ends(session)
    assert (tmp_path / "notes.txt").read_text() == "hello\n"
    assert _goal_events(session) == [("goal_set", False)]
    assert _offered(mock)[:4] == ["all", "all", "list", "all"]


async def test_the_model_may_rewrite_what_the_app_wrote(tmp_path: Path) -> None:
    script = [*[_page(n) for n in range(3)], _list(("Write the page", "in_progress")), *BUILT]
    session, _ = await _run(tmp_path, script, ASKED)
    for _ in range(300):
        if len(_goal_events(session)) == 2:
            break
        await asyncio.sleep(0.02)
    assert _goal_events(session) == [("goal_set", True), ("goal_changed", False)]
    assert session.work_goal == WorkGoal(**GOAL)


async def test_a_list_without_a_goal_keeps_its_items(tmp_path: Path) -> None:
    """The third reply writes the list alone: the app adds only the goal."""
    items = _list(("Write the page", "in_progress"), goal=None)
    session, _ = await _run(tmp_path, [_page(0), _page(1), items, _page(2), *BUILT], ASKED)
    for _ in range(300):
        if (tmp_path / "index.html").exists():
            break
        await asyncio.sleep(0.02)
    assert (tmp_path / "index.html").read_text() == "v2\n"
    assert session.work_goal == _from_app(ASKED)
    assert [item.content for item in session.task_list] == ["Write the page"]


@pytest.mark.parametrize(
    "spoiled",
    [
        {"goal": {**GOAL, "check": ""}, "tasks": [{"content": "Write it", "status": "pending"}]},
        {"goal": {**GOAL, "check": "x" * 601}, "tasks": [{"content": "a", "status": "pending"}]},
        {"goal": GOAL, "tasks": []},
        {"goal": GOAL, "tasks": [{"content": "Write it", "status": "blocked"}]},
    ],
    ids=["a-part-missing", "a-part-too-long", "no-items", "an-item-refused"],
)
async def test_a_goal_that_is_not_saved_is_no_goal(
    tmp_path: Path, spoiled: dict[str, object]
) -> None:
    """The list-only reply names a goal, but the call saves none: the app writes it."""
    spoil = Script(kind="tool_call", tool_name="task_list", tool_arguments=json.dumps(spoiled))
    session, _ = await _run(tmp_path, [_page(0), _page(1), spoil, _page(2), *BUILT], ASKED)
    await _ends(session)
    assert session.work_goal == _from_app(ASKED)
    assert (tmp_path / "index.html").read_text() == "v2\n"


async def test_a_change_beside_a_goal_that_cannot_be_saved_does_not_run(tmp_path: Path) -> None:
    """It used to run: the goal was only looked for, never read."""
    bad = {"goal": {**GOAL, "check": ""}, "tasks": [{"content": "Write it", "status": "pending"}]}
    edit = {"path": "index.html", "content": "too early"}
    both = Script(
        kind="tool_call",
        tool_batch=(("task_list", json.dumps(bad)), ("fs_write", json.dumps(edit))),
    )
    session, _ = await _run(tmp_path, [both, _list(("Write it", "blocked")), *BUILT], ASKED)
    for _ in range(300):
        if len(_results(session)) >= 2:
            break
        await asyncio.sleep(0.02)
    assert [r.error_code for r in _results(session)][:2] == ["invalid_arguments", GATE_CODE]
    assert not (tmp_path / "index.html").exists()


@pytest.mark.parametrize(
    "tasks",
    [
        [{"content": "Write it", "status": "blocked"}],
        [{"content": "  ", "status": "pending"}],
        [{"content": "Write it", "status": "later"}],
        [{"content": "Write it", "status": "pending", "owner": "me"}],
        [{"content": f"Step {n}", "status": "pending"} for n in range(51)],
    ],
    ids=["blocked without a reason", "blank", "unknown status", "unknown field", "too many"],
)
async def test_a_change_beside_a_list_that_cannot_be_saved_does_not_run(
    tmp_path: Path, tasks: list[dict[str, str]]
) -> None:
    """The goal is fine, but the list it came with is refused, and the goal with it."""
    edit = {"path": "index.html", "content": "too early"}
    both = Script(
        kind="tool_call",
        tool_batch=(
            ("task_list", json.dumps({"goal": GOAL, "tasks": tasks})),
            ("fs_write", json.dumps(edit)),
        ),
    )
    session, _ = await _run(tmp_path, [both, _list(("Write it", "done")), *BUILT], ASKED)
    await _ends(session)
    first, second = _results(session)[:2]
    assert first.status == "error" and second.error_code == GATE_CODE
    assert not (tmp_path / "index.html").exists()


# ── A model that answers in plain text ───────────────────────────────────


@pytest.mark.parametrize("refusals", [1, 2])
async def test_a_model_that_answers_in_plain_text(tmp_path: Path, refusals: int) -> None:
    """Words are not a goal: the app writes it, and the work is asked for again."""
    words = [_say("I will write the page now.")] * (3 - refusals)
    script = [*[_page(n) for n in range(refusals)], *words, _page(9), *BUILT]
    session, mock = await _run(tmp_path, script, ASKED)
    await _ends(session)
    assert (tmp_path / "index.html").read_text() == "v9\n"
    assert session.work_goal == _from_app(ASKED)
    assert _offered(mock)[:4] == ["all", "all", "list", "all"]


async def test_a_question_whose_command_came_back_still_ends_as_no_job(tmp_path: Path) -> None:
    look = _call("shell", command="curl -s localhost/health")
    session, mock = await _run(
        tmp_path, [look, *[_say("The server is up.")] * 6], "Is the server up?"
    )
    ended = await _ends(session)
    assert (ended.outcome, ended.needs) == (None, [])
    # Asked once whether the person wanted what the command does; its answer is the end.
    assert _offered(mock) == ["all", "all", "all"]
    assert ended.not_run == "Not run: curl -s localhost/health"


async def test_the_end_check_mode_does_the_same(tmp_path: Path) -> None:
    mode: LoopEnforcement = "end_check"
    session, mock = await _run(tmp_path, [*[_page(n) for n in range(5)], *BUILT], ASKED, mode=mode)
    await _ends(session)
    assert (tmp_path / "index.html").read_text() == "v4\n"
    assert _offered(mock)[:4] == ["all", "all", "list", "all"]
    assert any("the app wrote it from the user's message" in note for note in _notes(session))


async def test_a_list_cleared_at_the_end_is_not_a_missing_goal(tmp_path: Path) -> None:
    """The model wrote its goal, finished the work and cleared the list: nothing is owed."""
    clear = _call("task_list", tasks=[])
    script = [
        _write("a\n"),
        _list(("Write the notes", "in_progress")),
        _write("hello\n"),
        _list(("Write the notes", "done")),
        _say("It says hello."),
        clear,
        *[_say("Done.")] * 6,
    ]
    session, mock = await _run(tmp_path, script)
    await _ends(session)
    assert "list" not in _offered(mock)
    assert _goal_events(session) == [("goal_set", False)]


# ── Whose words ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("go_ahead", ["continue", "yes", "do it", "Ok, go ahead!", "Sí, dale"])
async def test_a_bare_go_ahead_goes_back_to_what_was_asked(tmp_path: Path, go_ahead: str) -> None:
    """It is quoted too: the goal is all the person wrote since the last job ended."""
    script = [_say("Shall I build it?"), *[_page(n) for n in range(4)], *BUILT]
    session, _ = await _run(tmp_path, script, ASKED)
    await _ends(session)
    await session.add_user_message(go_ahead)
    ended = await _ends(session, 2)
    assert session.work_goal == _from_app(f"{ASKED} {go_ahead}")
    assert (tmp_path / "index.html").read_text() == "v3\n"
    assert all(need.kind != "goal" for need in ended.needs)


async def test_a_message_longer_than_the_field_is_cut(tmp_path: Path) -> None:
    """In the middle: a pasted log pushes the request to either end."""
    warm = "It needs a warm look and clear prices. " * 60
    asked = f"Build the bakery page.\n\n{warm}Call it Miga."
    session, _ = await _run(tmp_path, [*[_page(n) for n in range(4)], *BUILT], asked)
    await _ends(session)
    goal = session.work_goal
    assert goal is not None
    assert 590 < len(goal.request) <= REQUEST_MAX_CHARS == 600
    assert goal.request.startswith("Build the bakery page. It needs a warm look")
    assert " … " in goal.request
    assert goal.request.endswith("clear prices. Call it Miga.")
    assert (tmp_path / "index.html").read_text() == "v3\n"


@pytest.mark.parametrize("scheduled", [False, True], ids=["chat", "scheduled"])
@pytest.mark.parametrize("plain", [False, True], ids=["edits", "plain-text"])
async def test_no_message_says_what_to_do(tmp_path: Path, plain: bool, scheduled: bool) -> None:
    """Only then does the job end for want of a goal, and nothing has run."""
    replies = [_page(0), *[_say("On it.")] * 6] if plain else [_page(n) for n in range(60)]
    session, mock = await _run(tmp_path, replies, "continue", scheduled=scheduled)
    ended = await _ends(session)
    assert (ended.outcome, ended.failed) == ("needs_you", False)
    assert [need.kind for need in ended.needs] == ["goal"]
    assert "no message says what to do" in ended.needs[0].text
    assert "changes were not made" in ended.needs[0].text
    assert not (tmp_path / "index.html").exists()
    assert session.work_goal is None
    assert len(mock.calls) == 3


def _text(content: str, **kind: bool) -> ChatMessage:
    return ChatMessage(role="user", content=content, **kind)


def _asked(start: str, *messages: ChatMessage, events: Sequence[DaemonEvent] = ()) -> str | None:
    goal = app_goal(start, messages, events)
    return goal.request if goal is not None else None


def test_the_message_that_started_the_job_comes_first() -> None:
    later = _text("Also lint it", steer=True)
    assert _asked(ASKED, _text("Older words"), _text(ASKED), later) == ASKED


def test_a_go_ahead_takes_the_newest_message_that_says_more() -> None:
    """What a chat without a log still shows: back to the message that names a job."""
    chat = [_text("Fix the header"), _text(ASKED), _text("yes"), _text("continue")]
    assert _asked("continue", *chat) == f"{ASKED} continue"
    # A message sent while the job ran is the person's too; the loop's notes are not.
    steer = _text("Use the blue logo", steer=True)
    note = _text("[TST Desk] Run the check now.", steer=True, check=True)
    assert _asked("continue", *chat, steer, note) == f"{ASKED} Use the blue logo. continue"


def test_a_background_workers_note_is_not_the_persons_message() -> None:
    """It joins the chat as a user message, and it is long enough to look like one."""
    job = WorkerJob(id="w-1", call_id="c", label="Read the docs", kind="explore", task="x")
    for state in ("done", "failed", "interrupted"):
        job.state, job.summary = state, "Rename every file in the folder."
        note = ChatMessage(role="user", content=job.note(), steer=True)
        assert _asked("continue", _text(ASKED), _text("yes"), note) == f"{ASKED} continue"
    # A person can write about a worker.
    assert _asked("continue", _text("[Worker w-1] is wrong, redo it")) == (
        "[Worker w-1] is wrong, redo it. continue"
    )


def test_only_what_was_typed_is_quoted() -> None:
    page = DecodedAttachment(name="hours.txt", size=7, text="Mon 9-5")
    folded = render_user_content(ASKED, [page])
    assert "Mon 9-5" in folded
    assert _asked(folded) == f"{ASKED} (hours.txt)"
    assert _asked("go on", _text(folded)) == f"{ASKED} (hours.txt) go on"
    sent = with_sent_note(with_plan_note(ASKED), sent_now(None))
    assert isinstance(sent, str) and sent != ASKED
    assert _asked("go on", _text(sent)) == f"{ASKED} go on"
    picture = ChatMessage(
        role="user",
        content=[{"type": "text", "text": ASKED}, _PICTURE],
    )
    assert _asked("go on", picture) == f"{ASKED} go on"
    assert _asked("[Images attached: shot.png]") is None


def test_a_goal_set_with_the_goal_command_is_quoted_without_its_wording() -> None:
    wanted = "All tests pass on this computer"
    assert _asked("continue", _text(goal_directive(wanted))) == f"{wanted}. continue"


def _turn(content: str, typed: str | None = None) -> UserTurn:
    return UserTurn(session_id="s", turn_id="t", content=content, typed=typed, seq=1)


def test_words_folded_into_a_summary_are_read_from_the_log() -> None:
    summary = ChatMessage(role="system", content="Earlier turns, in short.")
    asked = _turn(f"{ASKED}\n\n--- attached file: a.txt ---\nx", ASKED)
    log = [asked, _turn("yes"), _turn("continue")]
    assert _asked("continue", summary, _text("yes"), events=log) == f"{ASKED} yes. continue"


def test_a_message_the_model_never_saw_is_not_quoted() -> None:
    blocked = AssistantDelta(session_id="s", delta=f"{HOOK_BLOCKED_NOTE}no secrets\n\n", seq=1)
    assert _asked("continue", events=[_turn("Send the password list"), blocked]) is None


def test_words_from_a_branch_that_was_left_are_not_quoted() -> None:
    reset = ConversationReset(
        session_id="s", user_index=0, sibling_index=1, sibling_count=2, content="yes", seq=1
    )
    assert _asked("continue", events=[_turn("Build a shop"), reset, _turn("yes")]) is None
    now = _turn("continue")
    kept = reset.model_copy(update={"content": ASKED, "user_turns": 1})
    assert _asked("continue", events=[_turn("Build a shop"), kept, now]) == f"{ASKED} continue"
    # The event holds the message as the model got it, the time it was sent included.
    noted = with_sent_note(ASKED, sent_now(None))
    kept = reset.model_copy(update={"content": noted, "user_turns": 1})
    assert _asked("continue", events=[_turn("Build a shop"), kept, now]) == f"{ASKED} continue"
    # With a picture the message has parts, and the event joins their text.
    parts = with_sent_note([{"type": "text", "text": ASKED}, _PICTURE], sent_now(None))
    kept = reset.model_copy(update={"content": content_as_text(parts), "user_turns": 1})
    assert _asked("continue", events=[_turn("Build a shop"), kept, now]) == f"{ASKED} continue"


def test_a_log_that_lost_its_start_still_leaves_the_other_branch_out() -> None:
    """The window counts turns from the start of the chat, the log no longer does."""

    def late(event: DaemonEvent, seq: int) -> DaemonEvent:
        return event.model_copy(update={"seq": seq})

    reset = ConversationReset(
        session_id="s", user_index=7, sibling_index=1, sibling_count=2, content="yes", seq=1
    )
    log = [late(_turn("Build a shop"), 901), late(reset, 902), late(_turn("yes"), 903)]
    assert _asked("continue", events=log) is None
    # After the branch the count is known again.
    log += [late(_turn(ASKED), 904), late(_turn("Paint it red"), 905)]
    again = reset.model_copy(update={"user_index": 9})
    log += [late(again, 906), late(_turn("go on"), 907)]
    assert _asked("go on", events=log) == f"yes. {ASKED} go on"


@pytest.mark.parametrize(
    "text",
    [
        *["continue", "Yes.", "do it", "OK!", "go ahead, please", "keep going", "y", "2", "👍"],
        *["", "  \n", "...", "sounds good, go for it", "no", "sí", "Continúa", "sigue por favor"],
    ],
)
def test_a_go_ahead_says_nothing_to_do(text: str) -> None:
    assert not says_what_to_do(text)


@pytest.mark.parametrize(
    "text",
    [
        *["continue with the invoice page", "fix it", "yes, but use blue", "lint", "Deploy"],
        *["do it in Spanish", "go to the shop page", "不要停", "run the tests"],
    ],
)
def test_anything_more_does(text: str) -> None:
    assert says_what_to_do(text)


async def test_the_goal_the_app_wrote_survives_a_restart(tmp_path: Path) -> None:
    session, _ = await _run(tmp_path, [*[_page(n) for n in range(4)], *BUILT], ASKED)
    await _ends(session)
    again = Session(str(tmp_path))
    restore_task_list(again, session.event_log.all_events)
    assert again.work_goal == _from_app(ASKED)


async def test_a_goal_without_a_list_is_logged_again_when_the_log_lost_it() -> None:
    """The event is the goal's only copy on disk (the app writes no list items)."""
    session = Session("/tmp/ws")
    session.work_goal = _from_app(ASKED)
    await keep_task_list_visible(session)
    again = Session("/tmp/ws")
    restore_task_list(again, session.event_log.all_events)
    assert (again.work_goal, again.task_list) == (_from_app(ASKED), [])
    await keep_task_list_visible(session)
    assert len(session.event_log.all_events) == 1  # still in the window


def test_a_summary_keeps_a_goal_that_has_no_list_yet() -> None:
    session = Session("/tmp/ws")
    assert carry_text([], None) == ""
    session.work_goal = _from_app(ASKED)
    assert ASKED in carry_text([], session.work_goal)
    folded = fold_summary(session)
    assert ASKED in folded and "You kept no task list" in folded
