"""A turn that a restart, an update or a crash cut goes on by itself (TD-5587).

``crash`` is a copy of the data folder and the project as they were while the
first daemon still ran, which is what a computer that lost power finds. A second
daemon starts on the copy.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import loopback_serve
from tests.test_dispatch import make_config, wait_for_turn
from tests.test_server_wait import _call, _say, _turns, _until
from tstd import plan_review, questions, session_lifecycle, session_persist
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.config import ModelConfig
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.policy import PolicyRule
from tstd.protocol import (
    AnswerQuestion,
    ApprovalRequest,
    AssistantDelta,
    AssistantRetract,
    DaemonEvent,
    PlanReview,
    PlanReviewed,
    QuestionAnswer,
    QuestionAnswered,
    QuestionRequest,
    ReviewPlan,
    SessionState,
    SetPlan,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnResumed,
    UserTurn,
)
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.session_persist import SessionPersist
from tstd.tools import ToolDispatcher
from tstd.turn_seal import (
    CUT_BY_RESTART,
    CUT_CODE,
    INTERRUPTED_BY_RESTART,
    NOT_BEGUN,
    NOT_BEGUN_CODE,
)

Model = Callable[[list[ChatMessage]], Script]


@pytest.fixture(autouse=True)
def _loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


class Thinking(MockProvider):
    """A model that reads the conversation and answers what follows from it."""

    def __init__(self, model: Model) -> None:
        super().__init__()
        self._model = model

    def _script_for(self, model: str) -> Script:
        return self._model(self.calls[-1].messages)


def quiet() -> ModelConfig:
    """The turn alone, without the app's own questions."""
    config = make_config()
    config.loop.enforcement = "off"
    return config


@asynccontextmanager
async def _daemon(
    data: Path, model: Model | list[Script], *, config: ModelConfig | None = None, ask: bool = False
) -> AsyncIterator[tuple[Daemon, MockProvider]]:
    mock = (
        MockProvider(sequences={"test-brain": model})
        if isinstance(model, list)
        else Thinking(model)
    )
    daemon = Daemon(data_dir=data, provider=mock)
    daemon.skip_all_approvals = not ask
    daemon.config = config or quiet()
    task = asyncio.create_task(daemon.run())
    try:
        # A busy disk can take seconds over the files of a new folder.
        await asyncio.wait_for(daemon._restore_done.wait(), 60)
        yield daemon, mock
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 60)


async def _asked(
    daemon: Daemon, work: Path, message: str, *, first: Callable[[], None] = lambda: None
) -> Session:
    raw = await daemon._start_session(str(work))
    assert raw is not None
    session = _chat(daemon, str(json.loads(raw)["session_id"]))
    first()
    await session.add_user_message(message)
    return session


def _chat(daemon: Daemon, session_id: str) -> Session:
    session = daemon.session_registry.get(session_id)
    assert session is not None, "nobody opened the chat, and it is not running"
    return session


def _place(data: Path, session_id: str) -> dict[str, Any] | None:
    path = data / "sessions" / session_id / "turn.json"
    try:  # a turn's end takes it away at any moment, also between a look and the reading
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return None


async def _place_gone(data: Path, session_id: str) -> None:
    """It goes once the turn's end is on the disk."""
    await _until(lambda: _place(data, session_id) is None)


async def _has(file: Path, text: str) -> None:
    await _until(lambda: file.exists() and file.read_text() == text, 20.0)


async def _ended(session: Session, count: int) -> TurnComplete:
    """The turn's end. A busy computer takes its time over a start and a turn."""
    return await wait_for_turn(session, count, 30.0)


def _of(session: Session, kind: type[Any]) -> list[Any]:
    return [e for e in session.event_log.all_events if isinstance(e, kind)]


# ── killed at every moment ───────────────────────────────────────────────


def _job(messages: list[ChatMessage]) -> Script:
    """Four steps, one after the other. A step that was cut is looked at, and done again
    only if nothing of it is there, as the note asks."""
    done: dict[str, str] = {}
    calls = {c.id: c for m in messages for c in m.tool_calls or []}
    for message in messages:
        call = calls.get(message.tool_call_id or "")
        if message.role != "tool" or call is None or call.function is None:
            continue
        said, words = call.function.arguments, content_as_text(message.content)
        for step in ("one", "two", "three"):
            if f"echo {step}" in said:
                cut = words.startswith(CUT_BY_RESTART)
                done[step] = "look" if cut else "" if words.startswith(NOT_BEGUN) else "done"
            elif f"look-{step}" in said:
                done[step] = "done" if f"{step}\n" in words else ""
        if call.function.name == "fs_write":  # the same again does no harm
            done["file"] = "" if words.startswith((NOT_BEGUN, CUT_BY_RESTART)) else "done"
    looks = [step for step, state in done.items() if state == "look"]
    if looks:
        return _call("shell", command=f"cat log.txt # look-{looks[0]}")
    if done.get("one") != "done":
        return _call("shell", command="echo one >> log.txt")
    both = [
        ("fs_write", json.dumps({"path": "a.txt", "content": "whole"}), "file"),
        ("shell", json.dumps({"command": "echo two >> log.txt"}), "two"),
        ("fs_read", json.dumps({"path": "a.txt"}), "read"),
    ]
    left = tuple((name, said) for name, said, step in both if done.get(step) != "done")
    if len(left) > 1:
        return Script(kind="tool_call", narration="Now both.", tool_batch=left)
    if done.get("three") != "done":
        return _call("shell", command="echo three >> log.txt")
    return _say("All of it is done.")


def _crash_ignore(_directory: str, names: list[str]) -> list[str]:
    """Skip live SQLite / temp files in a crash snapshot, keeping ``audit.key`` intact."""
    return [
        name
        for name in names
        if name != "audit.key"
        and (name.endswith(".tmp") or name.startswith("audit") or ".db" in name)
    ]


class Moments:
    """A copy of both folders before each write into the data folder: the work is where it
    is then, and the write is lost."""

    def __init__(self, data: Path, work: Path, into: Path) -> None:
        self._data, self._work, self._into = data, work, into
        self.taken: list[tuple[str, Path]] = []
        self.open = False
        self._one = threading.Lock()  # two files can be written at once

    def begin(self) -> None:
        self.open = True

    def take(self, what: str) -> None:
        if not self.open:
            return
        with self._one:
            copy = self._into / str(len(self.taken))
            shutil.copytree(self._data, copy / "d", ignore=_crash_ignore)
            shutil.copytree(self._work, copy / "ws")
            self.taken.append((what, copy))


@pytest.fixture
def moments(tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Moments]:
    found = Moments(tmp_path / "d", work, tmp_path / "copies")
    replace, append = session_persist._replace_with, SessionPersist.append_event

    def replaces(path: Path, *args: Any) -> None:
        found.take(path.name)
        replace(path, *args)

    def appends(self: SessionPersist, session_id: str, event: DaemonEvent) -> Any:
        if event.type in ("user_turn", "tool_call", "tool_result", "turn_complete"):
            found.take(event.type)
        return append(self, session_id, event)

    monkeypatch.setattr(session_persist, "_replace_with", replaces)
    monkeypatch.setattr(SessionPersist, "append_event", appends)
    yield found
    monkeypatch.undo()


def _moved(copy: Path, work: Path) -> None:
    """Put the project back as it was then: the chat knows it by its path."""
    shutil.rmtree(work)
    shutil.copytree(copy / "ws", work)


async def test_killed_at_every_write_the_work_is_done_once(
    tmp_path: Path, work: Path, moments: Moments
) -> None:
    async with _daemon(tmp_path / "d", _job) as (daemon, _):
        session = await _asked(daemon, work, "Do the four steps.", first=moments.begin)
        await _ended(session, 1)
        moments.open = False
        sid = session.id
    assert (work / "log.txt").read_text() == "one\ntwo\nthree\n"
    wrong: list[str] = []
    kinds: set[str] = set()
    for number, (what, copy) in enumerate(moments.taken):
        _moved(copy, work)
        place = _place(copy / "d", sid)
        kinds.add(str(place["step"]["at"]) if place else "none")
        async with _daemon(copy / "d", _job) as (daemon, _):
            await daemon._ensure_restored(sid)
            chat = _chat(daemon, sid)
            assert not chat.held_messages, "nobody has to send it, also if no turn had begun"
            if not chat.turn_in_flight and not _turns(chat):
                await chat.add_user_message("Do the four steps.")  # it was never accepted
            end = await _ended(chat, 1)
            await _place_gone(copy / "d", sid)
            log = (work / "log.txt").read_text()
            ids = [e.tool_call_id for e in _of(chat, ToolResult)]
            asked = [e.tool_call_id for e in _of(chat, ToolCall)]
            bad = {
                "failed": end.failed,
                "log": log != "one\ntwo\nthree\n",
                "file": (work / "a.txt").read_text() != "whole",
                "results": sorted(ids) != sorted(asked),
            }
            if any(bad.values()):
                wrong.append(
                    f"{number} before {what}, {place and place['step']}: "
                    f"{[name for name, is_bad in bad.items() if is_bad]} {log!r} {end.error_code}"
                )
    assert not wrong, "\n".join(wrong)
    assert kinds >= {"none", "start", "call", "batch"}, kinds


# ── one moment at a time ─────────────────────────────────────────────────


def _crash(data: Path, copy: Path) -> Path:
    """The data folder as it is on the disk now."""
    shutil.copytree(data, copy, ignore=_crash_ignore)
    return copy


def _results(session: Session) -> list[tuple[str, str | None]]:
    return [(e.output, e.error_code) for e in _of(session, ToolResult)]


#: A command that runs until it is stopped.
_LONG = "echo begun >> log.txt; sleep 60; echo ended >> log.txt"


async def _at_the_long_one(session: Session, work: Path) -> None:
    await _until(lambda: (work / "log.txt").exists(), 20.0)


async def test_half_an_answer_is_taken_back_and_the_model_asked_again(
    tmp_path: Path, work: Path
) -> None:
    slow = Script(kind="stream", content="one two three four five", chunk_delay=0.3)
    async with _daemon(tmp_path / "d", [slow]) as (daemon, _):
        first = await _asked(daemon, work, "Count.")
        await _until(lambda: "two" in "".join(e.delta for e in _of(first, AssistantDelta)))
        cut = _of(first, AssistantDelta)[0].response_id
        await _until(
            lambda: "two" in (tmp_path / "d/sessions" / first.id / "events.jsonl").read_text()
        )
        copy = _crash(tmp_path / "d", tmp_path / "copy")
    async with _daemon(copy, [_say("One, two.")]) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        taken = [(e.response_id, e.reason) for e in _of(session, AssistantRetract)]
        assert taken == [(cut, "restart")]
        assert [e.turn_id for e in _of(session, TurnResumed)] == [_turn_id(session)]
        assert len(mock.calls) == 1
        assert [m.role for m in session.conversation] == ["system", "user", "assistant"]


def _turn_id(session: Session) -> str:
    return next(e.turn_id for e in session.event_log.all_events if isinstance(e, UserTurn))


@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_a_command_that_was_cut_is_told_and_not_run_again(
    tmp_path: Path, work: Path, ending: str
) -> None:
    data = after = tmp_path / "d"
    batch = Script(
        kind="tool_call",
        tool_batch=(
            ("fs_write", json.dumps({"path": "a.txt", "content": "a"})),
            ("shell", json.dumps({"command": _LONG})),
            ("fs_write", json.dumps({"path": "b.txt", "content": "b"})),
        ),
    )
    async with _daemon(data, [batch]) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        if ending == "crash":
            after = _crash(data, tmp_path / "copy")
    async with _daemon(after, [_say("I see.")]) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        done, cut, never = _results(session)
        assert done[1] is None and cut[1] == CUT_CODE and never == (NOT_BEGUN, NOT_BEGUN_CODE)
        assert cut[0].startswith(CUT_BY_RESTART)
        told = [content_as_text(m.content) for m in mock.calls[0].messages if m.role == "tool"]
        assert [text.splitlines()[0] for text in told[1:]] == [
            CUT_BY_RESTART.splitlines()[0],
            NOT_BEGUN.splitlines()[0],
        ]
    assert (work / "log.txt").read_text() == "begun\n" and not (work / "b.txt").exists()


async def test_the_reading_that_was_cut_is_done_again_and_says_nothing(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is lost by it, so the agent is not bothered."""
    (work / "a.txt").write_text("inside")
    data = tmp_path / "d"
    append = SessionPersist.append_event

    def hangs(self: SessionPersist, session_id: str, event: DaemonEvent) -> Any:
        if isinstance(event, ToolResult):
            _crash(data, tmp_path / "copy")
        return append(self, session_id, event)

    monkeypatch.setattr(SessionPersist, "append_event", hangs)
    async with _daemon(data, [_call("fs_read", path="a.txt"), _say("Read.")]) as (daemon, _):
        first = await _asked(daemon, work, "Read it.")
        await _ended(first, 1)
    monkeypatch.setattr(SessionPersist, "append_event", append)
    async with _daemon(tmp_path / "copy", [_say("Read.")]) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        assert ["inside" in text for text, _ in _results(session)] == [True]
        assert "inside" in content_as_text(mock.calls[0].messages[-1].content)


@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_a_card_that_waited_is_there_again_and_runs_once(
    tmp_path: Path, work: Path, ending: str
) -> None:
    data = after = tmp_path / "d"
    say = _call("shell", command="echo once >> log.txt")
    async with _daemon(data, [say], ask=True) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _until(lambda: first.state == "awaiting_approval")
        await _until(lambda: bool((_place(data, first.id) or {}).get("asks")))
        if ending == "crash":
            after = _crash(data, tmp_path / "copy")
    async with _daemon(after, [_say("Done.")], ask=True) as (daemon, _):
        session = _chat(daemon, first.id)
        await _until(lambda: session.state == "awaiting_approval")
        cards = _of(session, ApprovalRequest)
        assert len({card.tool_call_id for card in cards}) == 1
        assert not _of(session, ToolResult) and not (work / "log.txt").exists()
        assert session.resolve_approval(cards[-1].tool_call_id, approved=True)
        assert not (await _ended(session, 1)).failed
        assert len(_results(session)) == 1
    assert (work / "log.txt").read_text() == "once\n"


_ASK = _call(
    "ask_user",
    questions=[
        {
            "question": "Which colour?",
            "header": "Colour",
            "options": [{"label": "Red"}, {"label": "Blue"}],
        }
    ],
)


async def test_a_question_that_waited_is_asked_again(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    async with _daemon(data, [_ASK]) as (daemon, _):
        first = await _asked(daemon, work, "Paint it.")
        await _until(lambda: bool(_of(first, QuestionRequest)))
    async with _daemon(data, [_say("Blue it is.")]) as (daemon, _):
        session = _chat(daemon, first.id)
        await _until(lambda: len(_of(session, QuestionRequest)) == 2)
        before, again = _of(session, QuestionRequest)
        assert (before.tool_call_id, before.questions) == (again.tool_call_id, again.questions)
        assert not _of(session, ToolResult), "nobody answered, so nothing says that it is over"


class _Window:
    """A connection, as far as an answer to a card needs one."""

    def __init__(self) -> None:
        self.got: list[dict[str, Any]] = []

    async def send(self, frame: str) -> None:
        self.got.append(json.loads(frame))


_SHELL = _call("shell", command="echo once >> log.txt")
_PLAN = _call("exit_plan_mode", plan="1. Paint it blue.")


@pytest.mark.parametrize(
    ("call", "card", "answer", "told"),
    [
        (_SHELL, ApprovalRequest, {"type": "approve"}, "exit code: 0"),
        (_SHELL, ApprovalRequest, {"type": "deny", "reason": "not now"}, "not now"),
        (_SHELL, ApprovalRequest, {"type": "stop_turn"}, None),
        (
            _ASK,
            QuestionRequest,
            {"type": "answer_question", "answers": [{"selected": ["Blue"], "text": ""}]},
            "Blue",
        ),
        (_PLAN, PlanReview, {"type": "review_plan", "decision": "approve"}, "approved"),
    ],
    ids=["approve", "deny", "stop", "question", "plan"],
)
async def test_an_answer_counts_that_comes_before_the_card_is_open_again(
    tmp_path: Path,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    call: Script,
    card: type[Any],
    answer: dict[str, Any],
    told: str | None,
) -> None:
    """After a restart the chat shows the card at once, and the turn opens it a moment later."""
    data, gate, window = tmp_path / "d", asyncio.Event(), _Window()
    async with _daemon(data, [call], ask=True) as (daemon, _):
        raw = await daemon._start_session(str(work))
        first = _chat(daemon, str(json.loads(raw or "{}")["session_id"]))
        if card is PlanReview:
            await daemon._handle_set_plan(SetPlan(session_id=first.id, on=True))
        await first.add_user_message("Go.")
        await _until(lambda: bool(_of(first, card)))
        ident = _of(first, card)[0].tool_call_id
    run = ToolDispatcher.dispatch_many

    async def later(self: ToolDispatcher, *args: Any, **more: Any) -> Any:
        await gate.wait()
        return await run(self, *args, **more)

    monkeypatch.setattr(ToolDispatcher, "dispatch_many", later)
    async with _daemon(data, [_say("Done.")], ask=True) as (daemon, _):
        session = _chat(daemon, first.id)
        says = {"tool_call_id": ident} if told is not None else {}
        frame = json.dumps({"session_id": session.id, **says, **answer})
        if told is None:  # an answer, and a Stop before the card is there
            early = {"type": "approve", "session_id": session.id, "tool_call_id": ident}
            assert await daemon._handle_message(json.dumps(early), window) is None
        assert await daemon._handle_message(frame, window) is None
        if told is not None:
            await asyncio.sleep(0.1)
            assert not _of(session, ToolResult) and not window.got
        gate.set()
        end = await _ended(session, 1)
        if told is None:
            assert end.error_code == "stopped" and not (work / "log.txt").exists()
            await _until(lambda: [m["code"] for m in window.got] == ["no_pending_approval"])
            return
        assert not end.failed and not window.got
        ((output, _code),) = _results(session)
        assert told in output
        assert (work / "log.txt").exists() == (answer["type"] == "approve")
        # The next click on it finds nothing, as ever.
        late = await daemon._handle_message(frame, window)
        assert late is not None and json.loads(late)["code"].startswith("no_pending_")


@pytest.mark.parametrize("changed", [True, False])
async def test_a_yes_for_an_older_card_is_none_for_the_file_as_it_is_now(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    """The person allows the change that the old card shows; the file has changed since."""
    data, gate, window = tmp_path / "d", asyncio.Event(), _Window()
    run = ToolDispatcher.dispatch_many
    gate.set()

    async def asks(self: ToolDispatcher, *args: Any, **more: Any) -> Any:
        await gate.wait()
        for chat in (a for a in (*args, *more.values()) if isinstance(a, Session)):
            chat.policy.rules[:] = [PolicyRule(tool="fs_write", effect="ask")]
        return await run(self, *args, **more)

    monkeypatch.setattr(ToolDispatcher, "dispatch_many", asks)
    (work / "a.txt").write_text("mine\n")
    edit = _call("fs_write", path="a.txt", content="agent\n")
    async with _daemon(data, [_call("fs_read", path="a.txt"), edit], ask=True) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _until(lambda: bool(_of(first, ApprovalRequest)))
        (old,) = _of(first, ApprovalRequest)
    if changed:
        (work / "a.txt").write_text("mine\nand more of mine\n")
    gate.clear()
    async with _daemon(data, [_say("Done.")], ask=True) as (daemon, _):
        session = _chat(daemon, first.id)
        yes = {"type": "approve", "session_id": session.id, "tool_call_id": old.tool_call_id}
        assert await daemon._handle_message(json.dumps(yes), window) is None
        gate.set()
        if changed:
            await _until(lambda: [m["code"] for m in window.got] == ["no_pending_approval"])
            new = _of(session, ApprovalRequest)[-1]
            assert "+agent" in (new.diff or "") and "-and more of mine" in (new.diff or "")
            assert (work / "a.txt").read_text().endswith("more of mine\n")
            # A yes for the new card counts.
            assert await daemon._handle_message(json.dumps(yes), window) is None
        await _ended(session, 1)
        assert (work / "a.txt").read_text() == "agent\n" and len(window.got) == changed


@pytest.fixture
def lost_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The data folder just before the first result of a call is written down."""
    append, copy = SessionPersist.append_event, tmp_path / "copy"

    def appends(self: SessionPersist, session_id: str, event: DaemonEvent) -> Any:
        if isinstance(event, ToolResult) and not copy.exists():
            _crash(tmp_path / "d", copy)
        return append(self, session_id, event)

    monkeypatch.setattr(SessionPersist, "append_event", appends)
    yield copy


async def test_an_answer_that_the_person_gave_is_not_asked_for_again(
    tmp_path: Path, work: Path, lost_result: Path
) -> None:
    async with _daemon(tmp_path / "d", [_ASK, _say("Blue.")]) as (daemon, _):
        first = await _asked(daemon, work, "Paint it.")
        await _until(lambda: bool(_of(first, QuestionRequest)))
        call = _of(first, QuestionRequest)[0].tool_call_id
        said = [QuestionAnswer(selected=["Blue"], text="")]
        answer = AnswerQuestion(session_id=first.id, tool_call_id=call, answers=said)
        assert questions.answer(first, answer) is None
        await _ended(first, 1)
    async with _daemon(lost_result, [_say("Blue it is.")]) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        assert len(_of(session, QuestionRequest)) == 1
        assert len(_of(session, QuestionAnswered)) == 1
        assert "Blue" in content_as_text(mock.calls[0].messages[-1].content)


async def test_a_plan_that_the_person_approved_stays_approved(
    tmp_path: Path, work: Path, lost_result: Path
) -> None:
    planned = _call("exit_plan_mode", plan="1. Paint it blue.")

    async with _daemon(tmp_path / "d", [planned, _say("I begin.")]) as (daemon, _):
        raw = await daemon._start_session(str(work))
        first = _chat(daemon, str(json.loads(raw or "{}")["session_id"]))
        await daemon._handle_set_plan(SetPlan(session_id=first.id, on=True))
        await first.add_user_message("Plan it.")
        await _until(lambda: bool(_of(first, PlanReview)))
        call = _of(first, PlanReview)[0].tool_call_id
        yes = ReviewPlan(session_id=first.id, tool_call_id=call, decision="approve")
        assert plan_review.answer(first, yes) is None
        await _ended(first, 1)
    async with _daemon(lost_result, [_say("I begin.")]) as (daemon, _):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        assert len(_of(session, PlanReview)) == 1 and len(_of(session, PlanReviewed)) == 1
        assert session.router is not None and not session.router.plan_mode
        ((told, code),) = _results(session)
        assert code is None and "approved" in told


async def test_an_answer_that_ran_out_of_room_is_gone_on_from(tmp_path: Path, work: Path) -> None:
    """Its first part is saved, so only the rest is asked for again."""
    data = tmp_path / "d"
    long = Script(kind="stream", content="One, two, ", finish_reason="length")
    rest = Script(kind="stream", content="three, four, five.", chunk_delay=0.3)
    async with _daemon(data, [long, rest]) as (daemon, _):
        first = await _asked(daemon, work, "Count.")
        await _until(lambda: "three" in "".join(e.delta for e in _of(first, AssistantDelta)))
        await _until(lambda: "three" in (data / "sessions" / first.id / "events.jsonl").read_text())
        copy = _crash(data, tmp_path / "copy")
    async with _daemon(copy, [_say("three.")]) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        sent = [(m.role, content_as_text(m.content)) for m in mock.calls[0].messages]
        assert any(role == "assistant" and "One, two," in text for role, text in sent)
        gone = {e.response_id for e in _of(session, AssistantRetract)}
        shown = [e.delta for e in _of(session, AssistantDelta) if e.response_id not in gone]
        assert "".join(shown) == "One, two, three."


async def test_the_audit_log_has_one_turn_and_each_call_by_its_name(
    tmp_path: Path, work: Path
) -> None:
    data = tmp_path / "d"
    async with _daemon(data, [_call("fs_list", path="."), _call("shell", command=_LONG)]) as (d, _):
        first = await _asked(d, work, "Go.")
        await _at_the_long_one(first, work)
    async with _daemon(data, [_say("I see.")]) as (daemon, _):
        await _ended(_chat(daemon, first.id), 1)
    with sqlite3.connect(data / "audit.db") as db:
        calls = db.execute("SELECT name, status FROM tool_calls ORDER BY id").fetchall()
        turns = db.execute("SELECT count(*) FROM turns").fetchone()[0]
        each = {row[0] for row in db.execute("SELECT turn_key FROM model_calls")}
    assert calls == [("fs_list", "success"), ("shell", "error")]
    assert turns == 1 and len(each) == 1 and None not in each


@pytest.mark.parametrize("kind", ["scheduled", "autonomy", "tst_run"])
async def test_a_turn_of_no_chat_is_closed_as_before(tmp_path: Path, work: Path, kind: str) -> None:
    data = tmp_path / "d"
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        copy = _crash(data, tmp_path / "copy")
    disk = SessionPersist(copy)
    row = disk.load_turn(first.id)
    assert isinstance(row, dict) and row["kind"] == "chat"
    disk.save_turn(first.id, {**row, "kind": kind})
    async with _daemon(copy, []) as (daemon, mock):
        await daemon._ensure_restored(first.id)
        assert [t.error_code for t in _turns(_chat(daemon, first.id))] == [INTERRUPTED_BY_RESTART]
        assert not mock.calls


async def test_an_older_version_in_between_closes_the_turn_for_good(
    tmp_path: Path, work: Path
) -> None:
    """It knows nothing of the file, ends the turn as it always did and leaves the file."""
    data = tmp_path / "d"
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        copy = _crash(data, tmp_path / "copy")
    file = copy / "sessions" / first.id / "turn.json"
    kept = file.read_bytes()
    file.unlink()
    async with _daemon(copy, []) as (daemon, _):
        await daemon._ensure_restored(first.id)
        assert [t.error_code for t in _turns(_chat(daemon, first.id))] == [INTERRUPTED_BY_RESTART]
    file.write_bytes(kept)
    async with _daemon(copy, [_say("Here.")]) as (daemon, mock):
        assert daemon.session_registry.get(first.id) is None, "nothing takes it up"
        await daemon._ensure_restored(first.id)
        session = _chat(daemon, first.id)
        assert not session.turn_in_flight and not mock.calls
        await session.add_user_message("Are you there?")
        assert not (await _ended(session, 2)).failed
        await _place_gone(copy, first.id)


async def test_a_turn_that_the_person_stopped_stays_stopped(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the crash comes before the turn's end is written down."""
    data = tmp_path / "d"
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        assert _place(data, first.id) is not None
        add = first.event_log.add
        release = asyncio.Event()

        async def hold_end(event: DaemonEvent) -> DaemonEvent:
            if isinstance(event, TurnComplete):
                await release.wait()
            return await add(event)

        monkeypatch.setattr(first.event_log, "add", hold_end)
        try:
            stop = asyncio.create_task(first.stop_turn())
            await _until(lambda: _place(data, first.id) is None)
            copy = _crash(data, tmp_path / "copy")
        finally:
            release.set()
        await stop
        await _ended(first, 1)
    assert "turn_complete" not in (copy / "sessions" / first.id / "events.jsonl").read_text()
    async with _daemon(copy, []) as (daemon, mock):
        assert daemon.session_registry.get(first.id) is None, "nothing takes it up"
        await daemon._ensure_restored(first.id)
        session = _chat(daemon, first.id)
        assert [t.error_code for t in _turns(session)] == [INTERRUPTED_BY_RESTART]
        await asyncio.sleep(0.1)
        assert not session.turn_in_flight and not mock.calls


async def test_after_a_second_crash_at_the_same_step_it_waits_for_the_person(
    tmp_path: Path, work: Path
) -> None:
    """A command that takes the whole app with it is not tried for ever by nobody."""
    from tstd.alert_text import message_for

    copies = [tmp_path / "d", tmp_path / "copy1", tmp_path / "copy2", tmp_path / "copy3"]
    ran = 0

    def tries_again(messages: list[ChatMessage]) -> Script:
        return _call("shell", command=_LONG)

    sid = ""
    for number in range(2):
        async with _daemon(copies[number], tries_again) as (daemon, _):
            session = _chat(daemon, sid) if sid else await _asked(daemon, work, "Go.")
            sid, ran = session.id, ran + 1
            await _has(work / "log.txt", "begun\n" * ran)
            assert not [e for e in _of(session, SessionState) if e.state == "paused"]
            _crash(copies[number], copies[number + 1])
    async with _daemon(copies[2], [_say("I leave it.")]) as (daemon, mock):
        session = _chat(daemon, sid)
        await _until(lambda: session.state == "paused")
        pause = [e for e in _of(session, SessionState) if e.state == "paused"][-1]
        assert pause.reason is not None and pause.reason.startswith("TST Desk crashed twice")
        assert "sleep 60" in pause.reason
        note = message_for(pause)
        assert note is not None and "crashed twice" in note
        lines_said = len(_of(session, TurnResumed))
        await asyncio.sleep(0.1)
        assert not mock.calls and lines_said == 1
        _crash(copies[2], copies[3])
        await session.resume()
        assert not (await _ended(session, 1)).failed
        assert [code for _, code in _results(session)] == [CUT_CODE, CUT_CODE]
        assert len(_of(session, TurnResumed)) == 2
    async with _daemon(copies[3], []) as (daemon, mock):
        session = _chat(daemon, sid)  # one more restart meanwhile does not let it go on
        await _until(lambda: session.state == "paused")
        assert not mock.calls


@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_a_paused_turn_is_paused_again_until_the_person_resumes_it(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Nothing is asked of the model in the pause, before the restart and after it."""
    data, copy, calls = tmp_path / "d", tmp_path / "copy", 0
    caps = CapsSection(max_iterations=2)
    read = session_lifecycle.boundary_from_mapping

    def with_caps(*args: Any) -> BoundaryConfig:
        config = read(*args)
        config.caps = caps
        return config

    monkeypatch.setattr(session_lifecycle, "boundary_from_mapping", with_caps)

    def again(messages: list[ChatMessage]) -> Script:
        nonlocal calls
        calls += 1
        return _call("fs_read", path="same.txt") if calls < 40 else _say("Done.")

    (work / "same.txt").write_text("the same\n")
    async with _daemon(data, again, ask=True) as (daemon, _):
        session = await _asked(daemon, work, "Go.")
        await _until(lambda: session.state == "paused")
        _crash(data, copy)
        before = [e for e in _of(session, SessionState) if e.state == "paused"][-1].reason
        asked = calls
    calls = 39
    async with _daemon(copy if ending == "crash" else data, again, ask=True) as (daemon, _):
        session = _chat(daemon, session.id)
        await _until(lambda: session.state == "paused")
        await asyncio.sleep(0.1)
        assert calls == 39 and asked >= 2
        assert [e for e in _of(session, SessionState) if e.state == "paused"][-1].reason == before
        caps.max_iterations = None
        await session.resume()
        assert not (await _ended(session, 1)).failed
        assert calls == 40


@pytest.mark.parametrize("what", ["folder gone", "damaged", "wrong", "newer", "not the turn"])
async def test_what_cannot_go_on_is_closed_and_the_chat_opens(
    tmp_path: Path, work: Path, what: str
) -> None:
    data = tmp_path / "d"
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        copy = _crash(data, tmp_path / "copy")
    file = copy / "sessions" / first.id / "turn.json"
    row = json.loads(file.read_text())
    if what == "folder gone":
        shutil.rmtree(work)
    elif what == "damaged":
        file.write_text('{"v": 1, "turn_id"')
    elif what == "wrong":  # good JSON, and not what was written
        file.write_text(json.dumps({**row, "spent": {**row["spent"], "calls": "x"}}))
    else:
        del row["sum"]
        changed = {"v": 99} if what == "newer" else {"turn_id": "x"}
        SessionPersist(copy).save_turn(first.id, {**row, **changed})
    async with _daemon(copy, []) as (daemon, mock):
        await daemon._ensure_restored(first.id)
        session = _chat(daemon, first.id)
        assert [t.error_code for t in _turns(session)] == [INTERRUPTED_BY_RESTART]
        assert not mock.calls and not session.turn_in_flight and not file.exists()
        last = session.conversation[-1]
        assert last.role == "tool" and content_as_text(last.content) == CUT_BY_RESTART


async def test_ten_chats_at_once_go_on_each_with_its_own_work(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"

    def model(messages: list[ChatMessage]) -> Script:
        asked = next(content_as_text(m.content) for m in messages if m.role == "user")
        name = next(word for word in asked.split() if word.startswith("chat"))
        if messages[-1].role == "user":
            return _call("shell", command=f"echo {name} >> {name}.txt; sleep 60")
        return _say(f"{name} is done.")

    async with _daemon(data, model) as (daemon, _):
        ids = [(await _asked(daemon, work, f"Do chat{n} now")).id for n in range(10)]
        await _until(lambda: len(list(work.glob("chat*.txt"))) == 10, 30.0)
        copy = _crash(data, tmp_path / "copy")
    async with _daemon(copy, model) as (daemon, _):
        for number, sid in enumerate(ids):
            session = _chat(daemon, sid)
            assert not (await _ended(session, 1)).failed
            said = "".join(e.delta for e in _of(session, AssistantDelta))
            assert f"chat{number} is done." in said
            assert (work / f"chat{number}.txt").read_text() == f"chat{number}\n"


async def test_what_the_turn_has_used_counts_on(tmp_path: Path, work: Path) -> None:
    """Its limits, its cost and its tokens are those of one turn."""
    data = tmp_path / "d"

    def model(messages: list[ChatMessage]) -> Script:
        if sum(m.role == "assistant" for m in messages) < 2:
            return _call("fs_list", path=".")
        return _call("shell", command=_LONG)

    async with _daemon(data, model) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        assert first.cost_tracker is not None
        used = (first.cost_tracker.turn_cost(), first.cost_tracker.turn_tokens())
        copy = _crash(data, tmp_path / "copy")
    async with _daemon(copy, lambda _: _say("Done.")) as (daemon, _):
        session = _chat(daemon, first.id)
        end = await _ended(session, 1)
        assert end.cost == pytest.approx(used[0] * 4 / 3)
        assert end.tokens == used[1] * 4 / 3
        assert session.router is not None and session.router.turn_count == 4
        assert (session.delegate_runtime and session.delegate_runtime.iterations) == 4


# ── where it meets the other changes (TD-5571) ───────────────────────────


async def test_the_whole_tools_yes_waits_for_the_card_like_the_others(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5586: "Always allow this tool", clicked before the card is open again."""
    data, gate, window = tmp_path / "d", asyncio.Event(), _Window()
    async with _daemon(data, [_SHELL], ask=True) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _until(lambda: bool(_of(first, ApprovalRequest)))
        ident = _of(first, ApprovalRequest)[0].tool_call_id
    run = ToolDispatcher.dispatch_many

    async def later(self: ToolDispatcher, *args: Any, **more: Any) -> Any:
        await gate.wait()
        return await run(self, *args, **more)

    monkeypatch.setattr(ToolDispatcher, "dispatch_many", later)
    async with _daemon(data, [_say("Done.")], ask=True) as (daemon, _):
        session = _chat(daemon, first.id)
        click = {"type": "always_allow_tool", "session_id": session.id, "tool_call_id": ident}
        assert await daemon._handle_message(json.dumps(click), window) is None
        await asyncio.sleep(0.1)
        assert not window.got
        gate.set()
        # A command is no tool from outside, so the card says why and stays.
        await _until(lambda: [m["code"] for m in window.got] == ["not_always_allowable"])
        await _until(lambda: session.state == "awaiting_approval")
        assert not _of(session, ToolResult)


@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_a_helper_that_was_cut_is_told_behind_the_calls_of_the_reply(
    tmp_path: Path, work: Path, ending: str
) -> None:
    """TD-5605: its note goes in with the next model call and not between a call and its
    result, where every model server refuses the conversation."""
    data = after = tmp_path / "d"
    helper = _call("delegate", task="Look around", kind="research", background=True)
    batch = Script(
        kind="tool_call",
        tool_batch=(
            ("shell", json.dumps({"command": _LONG})),
            ("fs_write", json.dumps({"path": "b.txt", "content": "b"})),
        ),
    )

    def answers(messages: list[ChatMessage]) -> Script:
        if not any(m.role == "assistant" for m in messages):
            here = any("Go on two ways." in content_as_text(m.content) for m in messages)
            return helper if here else Script(kind="stream", content="a b c", chunk_delay=30)
        return batch

    async with _daemon(data, answers) as (daemon, _):
        first = await _asked(daemon, work, "Go on two ways.")
        await _at_the_long_one(first, work)
        assert [job.live for job in first.workers.all()] == [True]
        if ending == "crash":
            after = _crash(data, tmp_path / "copy")
    async with _daemon(after, [_say("I see.")]) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        sent = mock.calls[0].messages
        assert [m.role for m in sent[-5:]] == ["tool", "assistant", "tool", "tool", "user"]
        assert content_as_text(sent[-3].content).startswith(CUT_BY_RESTART)
        note = content_as_text(sent[-1].content)
        assert note.startswith("[Worker w-1 (") and note.count("[Worker w-1 (") == 1
    assert (work / "log.txt").read_text() == "begun\n"


def _one_model(config: ModelConfig) -> ModelConfig:
    """The same model for each call, or the scripts are not read in order."""
    one = config.presets["test"]
    config.presets["test"] = one.model_copy(update={"worker": one.brain})
    return config


@pytest.mark.goal_gate
async def test_a_change_that_came_with_the_answer_still_belongs_to_its_step(
    tmp_path: Path, work: Path
) -> None:
    """TD-5588: "not sure" with a write and a command, which a restart cuts. The step is
    asked about after its check, and not once more before it."""
    config, data = _one_model(make_config()), tmp_path / "d"
    config.loop.goal_check = "per_change"
    item = {"content": "Write it", "status": "in_progress", "check": "read it back"}
    goal = {"request": "A file", "quality": "One line", "check": "Read it back"}
    begin = [_call("task_list", tasks=[item], goal=goal), _call("fs_write", path="a", content="a")]
    unsure = Script(
        kind="tool_call",
        narration="Not sure: I have not read it back yet.",
        tool_batch=(
            ("fs_write", json.dumps({"path": "b.txt", "content": "b"})),
            ("shell", json.dumps({"command": _LONG})),
        ),
    )
    async with _daemon(data, [*begin, unsure], config=config) as (daemon, _):
        first = await _asked(daemon, work, "Write it.")
        await _at_the_long_one(first, work)
        copy = _crash(data, tmp_path / "copy")
    check = _call("shell", command="python3 -c \"print(open('b.txt').read())\"")
    async with _daemon(copy, [check, _say("Closer: it says b.")], config=config) as (daemon, mock):
        session = _chat(daemon, first.id)
        await _until(lambda: len(mock.calls) >= 2, 30.0)
        asked = [
            sum("Does the work you just did" in content_as_text(m.content) for m in call.messages)
            for call in mock.calls[:2]
        ]
        assert asked == [1, 2], [m.content for m in mock.calls[1].messages]
        assert not [e for e in _of(session, ToolResult) if e.error_code == "goal_gate"]


async def test_a_list_that_is_sent_by_numbers_goes_on_so(tmp_path: Path, work: Path) -> None:
    """TD-5589: the reply that a restart cut had named a step by its number, so the next call,
    with a new step only, leaves nothing out."""
    config, data = _one_model(quiet()), tmp_path / "d"
    steps = [{"content": name, "status": "pending"} for name in ("Header", "Footer")]
    batch = Script(
        kind="tool_call",
        tool_batch=(
            ("task_list", json.dumps({"tasks": [{"n": 1, "status": "done"}]})),
            ("shell", json.dumps({"command": _LONG})),
        ),
    )
    begin = _call("task_list", tasks=steps)
    async with _daemon(data, [begin, batch], config=config) as (daemon, _):
        first = await _asked(daemon, work, "Write a page.")
        await _at_the_long_one(first, work)
        copy = _crash(data, tmp_path / "copy")
        place = _place(copy, first.id)
        assert place is not None and place["place"]["shown"] == ["Header", "Footer"]
    more = _call("task_list", tasks=[{"content": "Map", "status": "pending"}])
    async with _daemon(copy, [more, _say("Later.")], config=config) as (daemon, _):
        session = _chat(daemon, first.id)
        await _ended(session, 1)
        left = [(i.content, i.status, i.kept_open) for i in session.task_list]
        # The call before the cut one ran, and the agent reads what it said.
        told = [content_as_text(m.content) for m in session.conversation if m.role == "tool"]
        assert told[1].startswith("Task list saved: 1 of 2 done") or told[1].startswith("Saved: 1")
        assert told[2].startswith(CUT_BY_RESTART)
        assert [text for text, _ in _results(session)][:3] == told[:3]
    want = [("Header", "done", False), ("Footer", "pending", False), ("Map", "pending", False)]
    assert left == want


def test_every_tool_of_our_own_is_decided() -> None:
    """A call that was cut runs again only if it changes and sends nothing. A new tool is
    looked at here."""
    from tstd.tools import create_registry
    from tstd.tools.registry import runs_again

    tools = create_registry(accessibility=True, lsp_enabled=True).list_tools()
    assert {tool.name for tool in tools if not runs_again(tool)} == {
        *("shell", "fs_write", "fs_edit", "delegate", "workflow", "send_file"),
        *("browser_check", "browser_click", "browser_navigate", "browser_scroll"),
        *("browser_sign_in", "browser_type"),
        *("desktop_act", "desktop_click", "desktop_launch", "desktop_move"),
        *("desktop_press_keys", "desktop_scroll", "desktop_type"),
        *("github_comment", "github_create_branch", "github_create_issue", "github_put_file"),
        *("github_delete_branch", "github_git", "github_merge", "github_open_pull"),
        "github_update_settings",
    }
    assert {tool.name for tool in tools if runs_again(tool)} == {
        *("ask_user", "exit_plan_mode", "propose_steering_edit", "schedule_propose"),
        *("browser_read", "browser_screenshot", "browser_wait", "desktop_screenshot"),
        *("desktop_snapshot", "desktop_windows", "fs_grep", "fs_list", "fs_read"),
        *("github_get_file", "github_get_issue", "github_get_pull", "github_get_tree"),
        *("github_list_issues", "github_list_pulls", "github_list_repos", "github_pull_checks"),
        *("consult", "delegate_output", "delegate_stop", "load_skill", "lsp_definition"),
        *("lsp_references", "lsp_symbols", "schedule_list", "session_search", "show_artifact"),
        *("shell_job_output", "shell_job_stop", "task_list", "tool_search", "wait_for"),
        *("web_fetch", "web_search"),
    }
