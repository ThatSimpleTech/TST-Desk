"""A turn whose model server fails waits for it and goes on by itself.

Each test runs the real agent loop against the scripted mock provider; the
waits are scaled down. ``tstd.server_wait`` is read by name, so the file also
runs, and fails, on an engine without it.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import random
import time
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.test_add_model import _ask, _stop
from tests.test_delegate import _parent_dispatcher, _workspace
from tests.test_dispatch import make_config, mock_factory, start_loop, wait_for_turn
from tests.test_model_discovery import ModelsEndpoint, local_config
from tests.test_scheduler_limit import _NOW, _base_job
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_switch_preset import _brain, _open, _seeded
from tests.test_turn_failure_card import Reply, _answer, _loop, _refusal, _Server
from tstd.alert_text import message_for
from tstd.config import LoopConfig, ModelConfig, Preset
from tstd.daemon import Daemon
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.protocol import (
    AssistantDelta,
    AssistantRetract,
    RunPermissions,
    RunRule,
    SessionState,
    TaskListItem,
    TodoLoop,
    TurnComplete,
)
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.scheduler import runner as scheduled_runs
from tstd.scheduler.store import get_job, save_job
from tstd.session import QueuedUserMessage, Session, SessionRunner

pytestmark = pytest.mark.server_wait

DOWN = Script(kind="error", status_code=503, error_code="service_unavailable", content="busy")
ITEMS = [
    TaskListItem(content="Header", status="in_progress"),
    TaskListItem(content="Footer", status="pending"),
]


@pytest.fixture(autouse=True)
def _short(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Waits of 50 ms, or of a minute in a test that ends one itself."""
    try:
        module = importlib.import_module("tstd.server_wait")
    except ModuleNotFoundError:
        return
    long = request.node.get_closest_marker("long_wait") is not None
    monkeypatch.setattr(module, "FIRST_WAIT", 60.0 if long else 0.05)
    monkeypatch.setattr(module, "LONGEST_WAIT", 60.0 if long else 0.1)


def _say(text: str) -> Script:
    return Script(kind="stream", content=text)


def _call(name: str, **arguments: Any) -> Script:
    return Script(kind="tool_call", tool_name=name, tool_arguments=json.dumps(arguments))


def _list(*items: tuple[str, str]) -> Script:
    return _call("task_list", tasks=[{"content": c, "status": s} for c, s in items])


def _error(status: int, code: str) -> Script:
    return Script(kind="error", status_code=status, error_code=code, content="no")


def _turns(session: Session) -> list[TurnComplete]:
    return [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]


def _waits(session: Session) -> list[Any]:
    """The events that say the turn waits for its server."""
    return [
        e
        for e in session.event_log.all_events
        if e.type == "provider_retry" and getattr(e, "waiting", None) is not None
    ]


def _paused_for(session: Session) -> str | None:
    """Why the chat says it is paused."""
    return next(
        e.reason
        for e in reversed(session.event_log.all_events)
        if isinstance(e, SessionState) and e.state == "paused"
    )


async def _ended(session: Session, turn: int) -> TurnComplete:
    """The chat's *turn*-th ending, with patience for a busy computer."""
    return await wait_for_turn(session, turn, _timeout=20.0)


async def _until(ready: Callable[[], bool], seconds: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while not ready():
        assert asyncio.get_running_loop().time() < deadline, "never happened"
        await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def _chat(
    tmp_path: Path,
    brain: list[Script],
    *,
    config: ModelConfig | None = None,
    seed: list[TaskListItem] | None = None,
    **sequences: list[Script],
) -> AsyncIterator[tuple[Session, MockProvider, TierRouter]]:
    session = Session(str(tmp_path))
    session.task_list = list(seed or [])
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(
        sequences={
            "test-brain": brain,
            **{k.replace("_", "-"): v for k, v in sequences.items()},
        }
    )
    router = TierRouter(lead_turns=80)
    config = config or make_config()
    runner = await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    try:
        yield session, mock, router
    finally:
        await runner.cancel()


# ── the turn goes on ─────────────────────────────────────────────────────


async def test_work_goes_on_where_it_was_and_the_list_still_drives_it(tmp_path: Path) -> None:
    """A job at work, open items, and a server that is down."""
    config = make_config().model_copy(update={"loop": LoopConfig(review="basic")})
    brain = [
        _list(("Header", "in_progress"), ("Footer", "pending")),
        _call("shell", command="echo header >> page.txt"),
        DOWN,
        DOWN,
        DOWN,
        _say("The header is written."),  # stops with an item open: sent back
        _call("shell", command="echo footer >> page.txt"),
        _list(("Header", "done"), ("Footer", "done")),
        _say("Both are written."),
    ]
    async with _chat(tmp_path, brain, config=config) as (session, mock, _):
        await session.add_user_message("Build the page: a header and a footer.")
        turn = await _ended(session, 1)
        await asyncio.sleep(0.1)

        assert not turn.failed
        assert len(_turns(session)) == 1
        # What ran before the outage did not run again.
        assert (tmp_path / "page.txt").read_text() == "header\nfooter\n"
        assert [e.waiting.tries for e in _waits(session)] == [1, 2, 3]
        assert "sent_back" in [
            e.kind for e in session.event_log.all_events if isinstance(e, TodoLoop)
        ]
        assert {t.status for t in session.task_list} == {"done"}
        # The same request went out each time.
        sent = [[content_as_text(m.content) for m in c.messages] for c in mock.calls[2:6]]
        assert sent[0] == sent[1] == sent[2] == sent[3]


@pytest.mark.parametrize(
    "failure",
    [
        Script(kind="rate_limit", content="slow down"),
        _error(500, "server_error"),
        _error(502, "bad_gateway"),
        _error(504, "gateway_timeout"),
    ],
    ids=["429", "500", "502", "504"],
)
@pytest.mark.usefixtures("either_gate")
async def test_a_plain_question_is_answered_when_the_server_is_back(
    tmp_path: Path, failure: Script
) -> None:
    config = make_config()
    config.provider_retry.initial_delay = config.provider_retry.max_delay = 0.001
    async with _chat(tmp_path, [failure] * 4 + [_say("Four.")], config=config) as (session, _, _r):
        await session.add_user_message("What is two and two?")
        turn = await _ended(session, 1)

        assert not turn.failed
        assert _waits(session)
        assert content_as_text(session.conversation[-1].content) == "Four."


async def test_a_reply_that_keeps_breaking_off_is_withdrawn_and_written_anew(
    tmp_path: Path,
) -> None:
    """Over a real provider client: the connection ends in the middle of the text."""
    half = 200, _answer("Half an ans")[1].split("\n\n")[0] + "\n\n"
    server = _Server(half, half, half, half, _answer("The whole answer."))
    async with _loop(tmp_path, server, retries=2) as session:
        await session.add_user_message("hello")
        turn = await _ended(session, 1)

        assert not turn.failed
        assert len(_waits(session)) == 2
        assert content_as_text(session.conversation[-1].content) == "The whole answer."
        events = session.event_log.all_events
        gone = {e.response_id for e in events if isinstance(e, AssistantRetract)}
        left = [
            e.delta for e in events if isinstance(e, AssistantDelta) and e.response_id not in gone
        ]
        assert "".join(left) == "The whole answer."
        assert server.spoken(4) == server.spoken(0)


async def test_calls_nobody_answered_do_not_count(tmp_path: Path) -> None:
    """Four failed rounds and one answer are one call of the turn, not five."""
    async with _chat(tmp_path, [DOWN] * 4 + [_say("Hi.")]) as (session, _, router):
        session.boundary_config.caps.max_iterations = 2
        await session.add_user_message("hello")
        turn = await _ended(session, 1)

        assert not turn.failed
        assert router.turn_count == 1
        assert session.state == "running"


async def test_the_next_try_starts_at_the_tiers_own_model(tmp_path: Path) -> None:
    config = make_config()
    own = config.presets["test"].brain
    assert own is not None
    backup = own.model_copy(update={"slug": "test-backup", "fallbacks": []})
    config.presets["test"].brain = own.model_copy(update={"fallbacks": [backup]})
    async with _chat(
        tmp_path, [DOWN, _say("Mine.")], config=config, test_backup=[DOWN, _say("Not mine.")]
    ) as (session, mock, _):
        await session.add_user_message("hello")
        turn = await _ended(session, 1)

        assert not turn.failed
        assert [c.model for c in mock.calls] == ["test-brain", "test-backup", "test-brain"]


async def test_a_workers_outage_goes_to_the_brain_as_its_failures_did(
    tmp_path: Path,
) -> None:
    brain = [_call("fs_list", path="."), _say("Done.")]
    async with _chat(tmp_path, brain, test_worker=[DOWN] * 5) as (session, mock, router):
        router.restore_turn_count(router.lead_turns - 1)  # one lead call is left
        await session.add_user_message("go")
        assert not (await _ended(session, 1)).failed
        assert [c.model for c in mock.calls] == [
            "test-brain",
            "test-worker",
            "test-worker",
            "test-worker",
            "test-brain",
        ]


async def _not_up_yet(model: str) -> ModelsEndpoint:
    """A local server that is down; ``start(server.port)`` brings it up.

    Its port is below the range an outgoing connection gets, so none takes it
    meanwhile.
    """
    server = ModelsEndpoint([model])
    for port in random.sample(range(20_000, 30_000), 50):
        with contextlib.suppress(OSError):
            await server.start(port)
            await server.stop()
            return server
    raise AssertionError("no free port")


async def test_a_local_server_that_starts_late_is_waited_for(tmp_path: Path) -> None:
    server = await _not_up_yet("started-late:7b")
    port, base_url = server.port, server.base_url
    session = Session(str(tmp_path))
    mock = MockProvider(default=_say("hi"))
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s, TierRouter(), mock_factory(mock), local_config(base_url)
        ),
    )
    await runner.start()
    try:
        await session.add_user_message("hello")
        await asyncio.sleep(0.3)
        await server.start(port)
        turn = await _ended(session, 1)
        assert not turn.failed
        assert [c.model for c in mock.calls] == ["started-late:7b"]
    finally:
        await runner.cancel()
        await server.stop()


class _Helped(MockProvider):
    """Scripts the chat and its helpers apart, also where both use one model."""

    def __init__(self, brain: list[Script], worker: list[Script]) -> None:
        super().__init__(sequences={"chat": brain, "helper": worker})
        self.asked: list[str] = []

    def _script_for(self, model: str) -> Script:
        task = content_as_text(self.calls[-1].messages[1].content) or ""
        who = "helper" if "\n\nTask:\n" in task else "chat"
        self.asked.append("checker" if model == "test-validator" else who)
        return super()._script_for(self.asked[-1])


def _helper_config(server: str = "mock.local", model: str = "test-brain") -> ModelConfig:
    """The chat works with test-brain at ``mock.local``, its helpers with *model* at *server*."""
    config = make_config()
    worker = config.presets["test"].worker
    worker.base_url, worker.slug = f"http://{server}/v1", model
    return config


@contextlib.asynccontextmanager
async def _with_helpers(
    tmp_path: Path, config: ModelConfig, brain: list[Script], worker: list[Script]
) -> AsyncIterator[tuple[Session, _Helped]]:
    ws = _workspace(tmp_path)
    session = Session(str(ws))
    mock = _Helped(brain, worker)
    dispatcher = _parent_dispatcher(ws)
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    try:
        yield session, mock
    finally:
        await runner.cancel()


def _alerts(session: Session) -> list[str]:
    said = [text for e in session.event_log.all_events if (text := message_for(e))]
    return [text for text in said if text.startswith("Waiting")]


async def test_a_foreground_helper_keeps_what_it_found(tmp_path: Path) -> None:
    """A helper that lost its server ended with its findings gone (delegate.py)."""
    brain = [_call("delegate", task="read a.txt"), _say("Done.")]
    worker = [_call("fs_list", path="."), DOWN, DOWN, _say("It lists one file.")]
    async with _with_helpers(tmp_path, _helper_config(), brain, worker) as (session, mock):
        await session.add_user_message("look")
        assert not (await _ended(session, 1)).failed
        report = next(content_as_text(m.content) for m in session.conversation if m.role == "tool")
        assert "It lists one file." in report
        assert mock.asked.count("helper") == 4


@pytest.mark.parametrize(
    ("server", "model"),
    [
        ("helper.local", "test-worker"),
        ("helper.local", "test-brain"),
        # One address may serve many models, each up or down by itself.
        ("mock.local", "test-worker"),
    ],
)
async def test_a_foreground_helper_on_another_model_or_server_hands_its_failure_back(
    tmp_path: Path, server: str, model: str
) -> None:
    """The chat's own model is up: it can do the work itself, or say why not."""
    brain = [_call("delegate", task="read a.txt"), _say("I read it myself.")]
    worker = [_call("fs_list", path="."), DOWN, _say("Too late.")]
    config = _helper_config(server, model)
    async with _with_helpers(tmp_path, config, brain, worker) as (session, mock):
        await session.add_user_message("look")
        turn = await _ended(session, 1)
        assert not turn.failed
        assert mock.asked.count("helper") == 2
        assert not _waits(session)
        report = next(content_as_text(m.content) for m in session.conversation if m.role == "tool")
        assert "busy" in report


async def test_a_foreground_helper_waits_when_the_chat_works_on_its_server_by_now(
    tmp_path: Path,
) -> None:
    """The chat moved to a backup, which is the helper's own model."""
    config = _helper_config("helper.local", "test-worker")
    preset = config.presets["test"]
    preset.brain.fallbacks = [preset.worker.model_copy()]
    brain = [DOWN, _call("delegate", task="read a.txt"), DOWN, _say("Done.")]
    async with _with_helpers(tmp_path, config, brain, [DOWN, _say("It lists one file.")]) as (
        session,
        _,
    ):
        await session.add_user_message("look")
        assert not (await _ended(session, 1)).failed
        report = next(content_as_text(m.content) for m in session.conversation if m.role == "tool")
        assert "It lists one file." in report


async def test_a_background_helper_waits_for_its_server_and_rings_nobody(tmp_path: Path) -> None:
    brain = [
        _call("delegate", task="read a.txt", kind="research", background=True),
        *[_say("The helper is at work.")] * 3,
    ]
    worker = [DOWN, DOWN, _say("It lists one file."), _say("Goal: met")]
    config = _helper_config("helper.local", "test-worker")
    async with _with_helpers(tmp_path, config, brain, worker) as (session, mock):
        await session.add_user_message("look")
        assert not (await _ended(session, 1)).failed
        assert mock.asked.count("helper") == 4
        assert any(
            "It lists one file." in (content_as_text(m.content) or "") for m in session.conversation
        )
        assert not _alerts(session)


async def test_helpers_that_wait_together_ring_once(tmp_path: Path) -> None:
    tasks = [{"task": f"read {name}", "kind": "research"} for name in ("a.txt", "b.txt", "c.txt")]
    brain = [_call("workflow", tasks=tasks), _say("Done.")]
    worker = [DOWN] * 5 + [_say("It lists one file.")] * 3 + [_say("Goal: met")] * 3
    async with _with_helpers(tmp_path, _helper_config(), brain, worker) as (session, mock):
        await session.add_user_message("look")
        assert not (await _ended(session, 1)).failed
        assert mock.asked.count("helper") == 11
        assert [e.waiting.tries for e in _waits(session)] == [1, 2, 3, 4, 5]
        assert len({e.waiting.since for e in _waits(session)}) == 1
        assert len(_alerts(session)) == 1


@pytest.mark.long_wait
async def test_the_chats_own_wait_after_its_helpers_is_the_same_outage(tmp_path: Path) -> None:
    """The person wrote, so the helper hands over; the server is still down."""
    brain = [_call("delegate", task="read a.txt"), DOWN, _say("Done.")]
    async with _with_helpers(tmp_path, _helper_config(), brain, [DOWN] * 9) as (session, _):
        await session.add_user_message("look")
        await _until(lambda: len(_waits(session)) == 1)
        await session.add_user_message("any news?", steer=True)
        await _until(lambda: len(_waits(session)) == 2)
        session.try_server_now()
        assert not (await _ended(session, 1)).failed
        assert len(_alerts(session)) == 1


async def test_the_next_outage_rings_again(tmp_path: Path) -> None:
    brain = [DOWN, DOWN, _call("fs_list", path="."), DOWN, _say("Done.")]
    async with _chat(tmp_path, brain) as (session, _, _r):
        await session.add_user_message("look")
        assert not (await _ended(session, 1)).failed
        assert [e.waiting.tries for e in _waits(session)] == [1, 2, 1]
        assert len(_alerts(session)) == 2


class _Always(_Server):
    """A model server that gives every request the same reply."""

    def __init__(self, reply: Reply | Exception) -> None:
        super().__init__(reply)
        self._reply = reply

    def handle(self, request: httpx.Request) -> httpx.Response:
        self._replies = [self._reply]
        return super().handle(request)


@pytest.mark.parametrize(
    ("reply", "requests"),
    [
        # The first call has its own tries: one and two more. Each later try
        # is one request, and the third call of the turn is the last.
        ((200, _answer("Half an ans")[1].split("\n\n")[0] + "\n\n"), 3 + 1 + 1),
        ((200, "data: [DONE]\n\n"), 3 + 1 + 1),
        (httpx.ReadTimeout("quiet"), 3 + 1 + 1),
        # The first 500 may be a server that restarts, so it does not count.
        (_refusal(500, "broken"), 3 + 1 + 1 + 1),
    ],
    ids=["cut", "empty", "timeout", "500"],
)
@pytest.mark.usefixtures("either_gate")
async def test_a_server_that_always_fails_ends_at_the_call_cap(
    tmp_path: Path, reply: Reply | Exception, requests: int
) -> None:
    server = _Always(reply)
    async with _loop(tmp_path, server, retries=2) as session:
        session.boundary_config.caps.max_iterations = 3
        await session.add_user_message("hello")
        await _until(lambda: session.state == "paused" or bool(_turns(session)))
        assert session.state == "paused" and not _turns(session)
        assert len(server.asked) == requests
        # The card counts every round, and the row no longer says "waiting".
        assert [e.waiting.tries for e in _waits(session)] == list(range(1, requests - 1))
        assert session.server_down is None


@pytest.mark.usefixtures("either_gate")
async def test_a_pause_at_the_call_cap_during_a_wait_names_the_server(tmp_path: Path) -> None:
    server = _Always(_refusal(500, "broken"))
    async with _loop(tmp_path, server, retries=2) as session:
        session.boundary_config.caps.max_iterations = 3
        await session.add_user_message("hello")
        await _until(lambda: session.state == "paused" or bool(_turns(session)))
        assert _paused_for(session) == (
            "iteration cap exceeded: 3 >= 3, waiting for the model server at mock.local"
        )


async def test_a_pause_at_the_call_cap_of_a_turn_that_does_not_wait_names_no_server(
    tmp_path: Path,
) -> None:
    async with _chat(tmp_path, [_list(("a", "in_progress"))] * 4) as (session, _, _):
        session.boundary_config.caps.max_iterations = 2
        await session.add_user_message("hello")
        await _until(lambda: session.state == "paused" or bool(_turns(session)))
        assert _paused_for(session) == "iteration cap exceeded: 2 >= 2"


@pytest.mark.parametrize(
    "reply",
    [httpx.ConnectError("refused"), _refusal(503, "busy"), _refusal(429, "slow down")],
    ids=["refused", "503", "429"],
)
async def test_a_server_that_took_nothing_reaches_no_call_cap(
    tmp_path: Path, reply: Reply | Exception
) -> None:
    server = _Always(reply)
    async with _loop(tmp_path, server, retries=2) as session:
        session.boundary_config.caps.max_iterations = 2
        await session.add_user_message("hello")
        await _until(lambda: len(_waits(session)) == 5 or bool(_turns(session)))
        assert session.state == "running" and not _turns(session)
        assert len(server.asked) <= 3 + 5


async def test_a_helpers_tries_count_as_its_calls_once_the_server_took_them(
    tmp_path: Path,
) -> None:
    config = _helper_config()
    config.delegate.max_iterations = 2
    brain = [_call("delegate", task="read a.txt"), _say("It failed."), _say("Goal: met")]
    broken = [_error(500, "server_error")] * 9
    async with _with_helpers(tmp_path, config, brain, broken) as (session, mock):
        await session.add_user_message("look")
        assert not (await _ended(session, 1)).failed
        report = next(content_as_text(m.content) for m in session.conversation if m.role == "tool")
        assert "all 2 of its model calls" in report
        assert mock.asked.count("helper") == 3
        assert session.server_down is None


# ── what still needs the person ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("said", "code"),
    [
        ("failed to parse grammar", "server_error"),
        ("JSON schema conversion failed: unresolved $ref", "server_error"),
        ("jinja template error: Conversation roles must alternate", "server_error"),
        ("the chat template does not support tools", "server_error"),
        ("Jinja Exception: Conversation roles must alternate", "template_error"),
    ],
)
async def test_a_500_about_the_request_itself_is_not_waited_out(
    tmp_path: Path, said: str, code: str
) -> None:
    server = _Always(_refusal(500, said))
    async with _loop(tmp_path, server, retries=2) as session:
        await session.add_user_message("hello")
        turn = await _ended(session, 1)
        assert (turn.failed, turn.error_code) == (True, code)
        assert turn.failure is not None and said.split(": ")[-1] in turn.failure.detail
        assert not _waits(session)
        # Its normal tries, where it has them, and nothing after.
        assert len(server.asked) == (1 if code == "template_error" else 3)


async def test_a_reply_cut_off_over_the_grammar_is_asked_again_and_not_waited_for(
    tmp_path: Path,
) -> None:
    cut = _answer("Half an ans")[1].split("\n\n")[0] + "\n\n"
    error = json.dumps({"error": {"code": 500, "message": "Unexpected empty grammar stack"}})
    server = _Always((200, f"{cut}data: {error}\n\n"))
    async with _loop(tmp_path, server, retries=2) as session:
        await session.add_user_message("hello")
        turn = await _ended(session, 1)
        assert (turn.failed, turn.error_code) == (True, "stream_interrupted")
        assert not _waits(session)
        assert len(server.asked) == 3


async def test_a_500_from_a_web_page_that_says_schema_is_waited_out(tmp_path: Path) -> None:
    page = "<html><body itemtype='https://schema.org/WebPage'>Internal error</body></html>"
    server = _Server((500, page), (500, page), _answer("Hello."))
    async with _loop(tmp_path, server, retries=1) as session:
        await session.add_user_message("hello")
        assert not (await _ended(session, 1)).failed
        assert len(_waits(session)) == 1


async def test_a_500_that_names_the_context_size_goes_to_the_size_repair(tmp_path: Path) -> None:
    refused = _refusal(500, "the request exceeds the available context size, try increasing it")
    server = _Server(refused, _answer("Hello."))
    async with _loop(tmp_path, server, retries=2) as session:
        await session.add_user_message("hello")
        assert not (await _ended(session, 1)).failed
        assert not _waits(session)
        assert len(server.asked) == 2
        shrunk = [e for e in session.event_log.all_events if e.type == "context_compacted"]
        assert [e.trigger for e in shrunk] == ["size_refusal"]


async def test_a_500_that_keeps_naming_the_context_size_ends_the_turn(tmp_path: Path) -> None:
    server = _Always(_refusal(500, "the request exceeds the available context size"))
    async with _loop(tmp_path, server, retries=2) as session:
        await session.add_user_message("hello")
        turn = await _ended(session, 1)
        assert (turn.failed, turn.error_code) == (True, "context_overflow")
        assert not _waits(session)
        assert len(server.asked) == 3


async def test_a_backups_error_does_not_make_a_500_the_requests(tmp_path: Path) -> None:
    """A gateway quotes its own backup's failure after the first server's."""
    said = "upstream died. Error doing the fallback: maximum context length is 8192, bad grammar"
    server = _Server(_refusal(500, said), _refusal(500, said), _answer("Hello."))
    async with _loop(tmp_path, server, retries=1) as session:
        await session.add_user_message("hello")
        assert not (await _ended(session, 1)).failed
        assert len(_waits(session)) == 1


@pytest.mark.parametrize(
    "failure",
    [
        _error(401, "auth_failed"),
        _error(402, "insufficient_credits"),
        _error(404, "not_found"),
        _error(400, "bad_request"),
    ],
    ids=["key", "balance", "unknown model", "refused"],
)
async def test_a_failure_the_person_must_fix_still_ends_the_turn(
    tmp_path: Path, failure: Script
) -> None:
    """Passes today too: it pins what must not change."""
    async with _chat(tmp_path, [failure, _say("never")]) as (session, mock, _):
        await session.add_user_message("hello")
        turn = await _ended(session, 1)
        assert turn.failed and turn.failure is not None
        assert turn.error_code == failure.error_code
        assert len(mock.calls) == 1
        assert not _waits(session)


async def test_an_outage_that_ends_in_a_refused_key_ends_the_turn(tmp_path: Path) -> None:
    async with _chat(tmp_path, [DOWN, _error(401, "auth_failed")]) as (session, _, _r):
        await session.add_user_message("hello")
        turn = await _ended(session, 1)
        assert turn.failed and turn.error_code == "auth_failed"
        assert len(_waits(session)) == 1
        assert session.server_down is None


# ── what ends a wait ─────────────────────────────────────────────────────


@pytest.mark.long_wait
async def test_stop_ends_the_wait(tmp_path: Path) -> None:
    async with _chat(tmp_path, [DOWN, _say("never")]) as (session, mock, _):
        await session.add_user_message("hello")
        await _until(lambda: bool(_waits(session)))
        await session.stop_turn()
        turn = await _ended(session, 1)
        assert turn.error_code == "stopped" and not turn.failed
        assert len(mock.calls) == 1
        assert not session.turn_in_flight and session.server_down is None


@pytest.mark.long_wait
async def test_a_message_joins_the_turn_and_tries_at_once(tmp_path: Path) -> None:
    async with _chat(tmp_path, [DOWN, _say("Blue it is.")]) as (session, mock, _):
        await session.add_user_message("Pick a colour.")
        await _until(lambda: bool(_waits(session)))
        await session.add_user_message("Make it blue.")
        turn = await _ended(session, 1)
        assert not turn.failed
        assert "Make it blue." in content_as_text(mock.calls[1].messages[-1].content)
        await asyncio.sleep(0.05)
        assert len(mock.calls) == 2 and not session.turn_in_flight


@pytest.mark.long_wait
async def test_a_message_that_waited_already_goes_in_before_it(tmp_path: Path) -> None:
    async with _chat(tmp_path, [DOWN, _say("Green it is.")]) as (session, mock, _):
        await session.add_user_message("Pick a colour.")
        await session.add_user_message("Make it blue.")
        await _until(lambda: bool(_waits(session)))
        await session.add_user_message("No, make it green.")
        assert not (await _ended(session, 1)).failed
        said = [content_as_text(m.content) for m in mock.calls[1].messages if m.role == "user"]
        assert [s.split("\n")[0] for s in said][-2:] == ["Make it blue.", "No, make it green."]
        await asyncio.sleep(0.05)
        assert len(mock.calls) == 2 and not session.turn_in_flight


@pytest.mark.long_wait
async def test_a_message_joins_a_turn_whose_local_server_is_not_up(tmp_path: Path) -> None:
    """The turn has made no model call yet, and the message is in its first."""
    server = await _not_up_yet("started-late:7b")
    port, base_url = server.port, server.base_url
    session = Session(str(tmp_path))
    mock = MockProvider(default=_say("Blue it is."))
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s, TierRouter(), mock_factory(mock), local_config(base_url)
        ),
    )
    await runner.start()
    try:
        await session.add_user_message("Pick a colour.")
        await _until(lambda: bool(_waits(session)))
        await server.start(port)
        await session.add_user_message("Make it blue.")
        assert not (await _ended(session, 1)).failed
        assert len(mock.calls) == 1
        assert "Make it blue." in content_as_text(mock.calls[0].messages[-1].content)
    finally:
        await runner.cancel()
        await server.stop()


@pytest.mark.long_wait
async def test_try_now_asks_at_once(tmp_path: Path) -> None:
    async with _chat(tmp_path, [DOWN, _say("Hi.")]) as (session, _, _r):
        await session.add_user_message("hello")
        await _until(lambda: bool(_waits(session)))
        assert session.retry_turn() is None
        assert not (await _ended(session, 1)).failed


@pytest.mark.long_wait
async def test_a_model_switched_during_the_wait_takes_over(tmp_path: Path) -> None:
    config = make_config()
    own = config.presets["test"].brain
    assert own is not None
    other = own.model_copy(update={"slug": "other-brain"})
    async with _chat(
        tmp_path, [DOWN, _say("never")], config=config, other_brain=[_say("Hi from the other.")]
    ) as (session, mock, _):
        await session.add_user_message("hello")
        await _until(lambda: bool(_waits(session)))
        # What the daemon's _switch_chat does to a chat whose server is down.
        session.config = config.model_copy(
            update={
                "presets": {
                    **config.presets,
                    "other": Preset(brain=other, worker=other, validator=other),
                },
                "active_preset": "other",
            }
        )
        session.try_server_now()
        assert not (await _ended(session, 1)).failed
        assert [c.model for c in mock.calls] == ["test-brain", "other-brain"]


# ── what the person is told ──────────────────────────────────────────────


async def test_the_chat_names_the_server_and_one_alert_goes_out(tmp_path: Path) -> None:
    async with _chat(tmp_path, [DOWN, DOWN, _say("Hi.")]) as (session, _, _r):
        await session.add_user_message("hello")
        await _ended(session, 1)
        first = _waits(session)[0].waiting
        assert first.failure == "The model server isn't answering (503: busy)."
        assert first.next_try > first.since
        said = [text for e in session.event_log.all_events if (text := message_for(e))]
        assert [text.partition(":")[0] for text in said] == [
            "Waiting for the model server",
            "Turn complete",
        ]


# ── scheduled jobs ───────────────────────────────────────────────────────


async def test_a_job_cut_by_its_limit_while_waiting_is_tried_again(tmp_path: Path) -> None:
    """The limit still ends the run, and the job's own retries read why."""
    data, workspace = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    workspace.mkdir()
    save_job(data, _base_job(workspace=str(workspace), max_run=None, retries=2, retry_delay=600))
    daemon = Daemon(data_dir=data, provider=MockProvider(default=DOWN))
    daemon.config = make_config()
    daemon.config.scheduler.max_run_seconds = 0.6
    try:
        await daemon.run_due_jobs(_NOW)
        job = get_job(data, "inbox")
        assert job is not None
        assert job.attempt == 1 and job.resume_at is not None
        assert job.last_summary is not None and "waiting for it" in job.last_summary
    finally:
        await daemon._shutdown()


async def test_a_job_goes_on_when_the_server_is_back(tmp_path: Path) -> None:
    data, workspace = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    workspace.mkdir()
    save_job(data, _base_job(workspace=str(workspace), max_run=None, retries=0))
    daemon = Daemon(
        data_dir=data,
        provider=MockProvider(
            default=Script(kind="stream", content="digest", fail_times=3, status_code=503)
        ),
    )
    daemon.config = make_config()
    try:
        await daemon.run_due_jobs(_NOW)
        job = get_job(data, "inbox")
        assert job is not None and job.last_status == "ok"
    finally:
        await daemon._shutdown()


def _due(tmp_path: Path, **presets: str | None) -> Path:
    """The data folder of due jobs, each with the preset it runs on."""
    data = tmp_path / "data"
    data.mkdir()
    for name, preset in presets.items():
        workspace = tmp_path / name
        workspace.mkdir()
        job = _base_job(
            id=name,
            workspace=str(workspace),
            instruction=f"job {name}",
            max_run=None,
            retries=2,
            retry_delay=600,
            preset=preset,
        )
        save_job(data, job)
    return data


def _asked_by(mock: MockProvider, name: str) -> int:
    """How many requests job *name* made."""
    return len(
        [
            c
            for c in mock.calls
            if any(f"job {name}" in (content_as_text(m.content) or "") for m in c.messages)
        ]
    )


@pytest.fixture
def ends_at_the_second_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit of a run runs out when its chat waits for the server after a second try,
    however long the computer took to come there (TD-5608)."""
    real = scheduled_runs.await_turn_or_approval

    async def until_it_waits(session: Session, budget: float) -> bool:
        before = len(_waits(session))
        ends = asyncio.ensure_future(real(session, budget))
        while not ends.done():
            if session.server_down is not None and len(_waits(session)) > before + 1:
                ends.cancel()
                raise TimeoutError
            await asyncio.sleep(0.01)
        return await ends

    monkeypatch.setattr(scheduled_runs, "await_turn_or_approval", until_it_waits)


@pytest.mark.usefixtures("ends_at_the_second_wait")
async def test_only_the_first_job_of_a_pass_waits_for_a_server(tmp_path: Path) -> None:
    """The later ones make their normal tries, and their own retries apply."""
    data = _due(tmp_path, one=None, two=None, three=None)
    mock = MockProvider(default=DOWN)
    daemon = Daemon(data_dir=data, provider=mock)
    daemon.config = make_config()
    try:
        await daemon.run_due_jobs(_NOW)
        assert _asked_by(mock, "one") > 1
        assert _asked_by(mock, "two") == _asked_by(mock, "three") == 1
        jobs = [get_job(data, name) for name in ("one", "two", "three")]
        said = [job.last_summary or "" for job in jobs if job is not None]
        assert "waiting for it" in said[0]
        # The error is the server's own, and each one's own retries go on from there.
        assert said[1] == "attempt 1 of 3: The model server isn't answering (503: busy)."
        assert said[2] == said[1]
        assert [job.attempt for job in jobs if job is not None] == [1, 1, 1]

        before = _asked_by(mock, "one")
        await daemon.run_due_jobs(_NOW + timedelta(seconds=601))
        assert _asked_by(mock, "one") > before + 1
        assert _asked_by(mock, "two") == _asked_by(mock, "three") == 2
    finally:
        await daemon._shutdown()


@pytest.mark.usefixtures("ends_at_the_second_wait")
@pytest.mark.parametrize("other_by", ["address", "model"])
async def test_a_job_for_another_server_waits_for_it(tmp_path: Path, other_by: str) -> None:
    """One address may serve many models, each up or down by itself."""
    config = make_config()
    other = config.presets["test"].model_copy(deep=True)
    for tier in (other.brain, other.worker, other.validator):
        if other_by == "address":
            tier.base_url = "http://other.local/v1"
        else:
            tier.slug = "other-model"
    config.presets["other"] = other
    data = _due(tmp_path, one="test", two="other", three="other")
    mock = MockProvider(default=DOWN)
    daemon = Daemon(data_dir=data, provider=mock)
    daemon.config = config
    try:
        await daemon.run_due_jobs(_NOW)
        assert _asked_by(mock, "one") > 1
        assert _asked_by(mock, "two") > 1
        assert _asked_by(mock, "three") == 1
    finally:
        await daemon._shutdown()


async def test_a_message_that_waits_for_no_server_ends_with_its_error(tmp_path: Path) -> None:
    """What ``tst run`` sends. The message after it, from the window, waits."""
    async with _chat(tmp_path, [DOWN, DOWN, DOWN, _say("Hi.")]) as (session, mock, _):
        await session.add_user_message(
            QueuedUserMessage(display="hello", provider="hello", wait_for_server=False)
        )
        turn = await _ended(session, 1)
        assert (turn.failed, turn.error_code) == (True, "service_unavailable")
        assert not _waits(session) and len(mock.calls) == 1

        await session.add_user_message("hello again")
        assert not (await _ended(session, 2)).failed
        assert len(_waits(session)) == 2


@pytest.mark.parametrize("background", [False, True])
async def test_nor_do_its_helpers(tmp_path: Path, background: bool) -> None:
    call = _call("delegate", task="read a.txt", kind="research", background=background)
    brain = [call, *[_say("The helper failed.")] * 3]
    async with _with_helpers(tmp_path, _helper_config(), brain, [DOWN] * 9) as (session, mock):
        await session.add_user_message(
            QueuedUserMessage(display="look", provider="look", wait_for_server=False)
        )
        assert not (await _ended(session, 1)).failed
        assert mock.asked.count("helper") == 1


async def test_a_message_that_waits_for_no_server_does_not_wait_for_one_to_start(
    tmp_path: Path,
) -> None:
    config = local_config((await _not_up_yet("started-late:7b")).base_url)
    dispatcher = make_shell_dispatcher(tmp_path)
    session, mock = Session(str(tmp_path)), MockProvider(default=_say("hi"))
    runner = await start_loop(session, TierRouter(), mock, config, dispatcher.registry, dispatcher)
    try:
        await session.add_user_message(
            QueuedUserMessage(display="hello", provider="hello", wait_for_server=False)
        )
        turn = await _ended(session, 1)
        assert (turn.failed, turn.error_code) == (True, "model_unresolved")
    finally:
        await runner.cancel()


async def test_a_message_with_its_own_rules_keeps_its_own_turn(tmp_path: Path) -> None:
    """Passes today too, in its way: ``--deny`` on a message must not be lost."""
    async with _chat(tmp_path, [DOWN, DOWN, _say("One."), _say("Two.")]) as (session, _, _r):
        await session.add_user_message("first")
        await _until(lambda: bool(_waits(session)) or bool(_turns(session)))
        await session.add_user_message(
            QueuedUserMessage(
                display="second",
                provider="second",
                run_permissions=RunPermissions(deny=[RunRule(tool="shell")]),
            )
        )
        await _ended(session, 2)
        assert not any(t.failed for t in _turns(session))


# ── through the daemon ───────────────────────────────────────────────────


@pytest.mark.long_wait
async def test_a_model_chosen_during_the_call_takes_over_when_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was held for the turn's end, and this turn has none until a server answers."""
    mock = MockProvider(default=DOWN)
    daemon, task, ws, workspace = await _seeded(tmp_path, monkeypatch, mock)
    try:
        sid = await _open(ws, workspace)
        sess = daemon.session_registry.get(sid)
        assert sess is not None
        other = _brain(daemon, "budget")
        mock._sequences[other] = [_say("Hi from the other.")]
        sess.pending_preset = "budget"  # what a switch leaves while a call runs
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": "hello"}))
        assert not (await _ended(sess, 1)).failed
        assert sess.preset == "budget" and sess.pending_preset is None
        assert mock.calls[-1].model == other
    finally:
        await _stop(task, ws)


@pytest.mark.long_wait
async def test_the_picker_and_try_now_reach_a_waiting_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A switch was held until the turn's end, which a waiting turn never reaches."""
    mock = MockProvider(sequences={}, default=DOWN)
    daemon, task, ws, workspace = await _seeded(tmp_path, monkeypatch, mock)
    try:
        sid = await _open(ws, workspace)
        sess = daemon.session_registry.get(sid)
        assert sess is not None
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": "hello"}))
        await _until(lambda: bool(_waits(sess)) or bool(_turns(sess)))
        assert not _turns(sess)

        await ws.send(json.dumps({"type": "retry_turn", "session_id": sid}))
        await _until(lambda: len(_waits(sess)) == 2)

        # An install does not sit out its whole patience for this turn.
        started = asyncio.get_running_loop().time()
        await daemon._wait_for_open_turns(2.0)
        assert asyncio.get_running_loop().time() - started < 0.5

        other = _brain(daemon, "budget")
        mock._sequences[other] = [_say("Hi from the other.")]
        await _ask(
            ws, {"type": "switch_preset", "name": "budget", "session_id": sid}, "session_list"
        )
        turn = await _ended(sess, 1)
        assert not turn.failed
        assert sess.preset == "budget" and sess.pending_preset is None
        assert mock.calls[-1].model == other
    finally:
        await _stop(task, ws)


# ── a time the provider named, and a charter's clock ─────────────────────


async def test_a_time_the_provider_named_is_kept(tmp_path: Path) -> None:
    asked = Script(
        kind="error",
        status_code=429,
        error_code="asked_to_wait",
        content="The provider is limiting requests and asked TST Desk to wait 2 hours "
        "(until 14:00). Send again then, or switch this chat to another model.",
        retry_after=7200,
    )
    async with _chat(tmp_path, [asked, _say("Hi.")]) as (session, mock, _):
        await session.add_user_message("hello")
        await _until(lambda: bool(_waits(session)))
        await asyncio.sleep(0.3)
        waiting = _waits(session)[0].waiting
        assert waiting.next_try - waiting.since >= timedelta(hours=2)
        assert waiting.failure == (
            "The provider is limiting requests and asked TST Desk to wait 2 hours (until 14:00)."
        )
        assert len(mock.calls) == 1
        assert session.retry_turn() is None
        assert not (await _ended(session, 1)).failed


@pytest.mark.parametrize("autonomy", [False, True], ids=["chat", "autonomous run"])
async def test_the_clock_cap_counts_work_and_a_charter_counts_every_hour(
    tmp_path: Path, autonomy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat's clock stands still while it waits. A charter's does not, and it ends the run."""
    woken: list[str | None] = []
    # Every wait is an hour, in which nothing happens: the clock jumps.
    real, waited = time.time, [0.0]

    async def an_hour(*_args: object) -> bool:
        waited[0] += 3600
        return False

    monkeypatch.setattr("time.time", lambda: real() + waited[0])
    monkeypatch.setattr("tstd.server_wait._until", an_hour)

    async def wake(session: Session) -> None:
        woken.append(session.autonomy_stop_reason)

    monkeypatch.setattr("tstd.loop.deliver_wakeup", wake)
    async with _chat(tmp_path, [DOWN] * 6 + [_say("Hi.")]) as (session, _, _r):
        session.autonomy = autonomy
        session.boundary_config.caps.wall_clock_hours = 2
        await session.add_user_message("hello")
        if autonomy:
            await _until(lambda: bool(woken))
            assert (woken[0] or "").startswith("wall-clock cap")
        else:
            assert not (await _ended(session, 1)).failed
            assert session.state == "running"
