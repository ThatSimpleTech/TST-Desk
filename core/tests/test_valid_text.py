"""TD-5569: half of a character pair is U+FFFD, and never stops a chat.

JSON can spell half an emoji (``"\\ud83d"``), and a file name that is not
UTF-8 is read as such halves. One in a message, a model's answer, a tool's
result or a chat's name could not be saved, sent or listed: the chat never
answered again, also not after a restart, and a name took the whole list.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.machine_helpers import ask, loopback_serve, recv_until, window
from tstd.context.manifest import WorkspaceManifest
from tstd.daemon import Daemon
from tstd.protocol import (
    AssistantDelta,
    HandshakeError,
    TurnComplete,
    UserTurn,
    parse_client_message,
    parse_hello,
    parse_pair,
)
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    FunctionCall,
    ProviderClient,
    RetryConfig,
    StreamChunk,
    ToolCall,
)
from tstd.session import SessionEventLog
from tstd.session_persist import SessionPersist
from tstd.session_store import SessionStore
from tstd.tools.results import ToolResult

HALF = "\ud800"
#: An emoji's two halves.
FIRST, SECOND = "\ud83d", "\ude00"


class _Model:
    """A model server that streams *deltas* and keeps what it was asked."""

    def __init__(self) -> None:
        self.replies: Iterator[list[dict[str, Any]]] = iter(())
        self.asked: list[list[dict[str, Any]]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(json.loads(request.content)["messages"])
        deltas = next(self.replies, [{"content": "Hello."}])
        ends = "tool_calls" if any("tool_calls" in d for d in deltas) else "stop"
        choices = [{"index": 0, "delta": d, "finish_reason": None} for d in deltas]
        choices.append({"index": 0, "delta": {}, "finish_reason": ends})
        # json.dumps spells a half as an escape, as a server's would.
        lines = [f"data: {json.dumps({'id': 'c', 'choices': [c]})}\n\n" for c in choices]
        body = "".join(lines) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    def client(self) -> ProviderClient:
        return ProviderClient(
            "http://mock.local/v1",
            "test-key",
            client=httpx.AsyncClient(transport=httpx.MockTransport(self.handle)),
            retry_config=RetryConfig(max_retries=0),
        )


def _call(name: str, arguments: str) -> dict[str, Any]:
    function = {"name": name, "arguments": arguments}
    return {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": function}]}


@asynccontextmanager
async def _running(
    data: Path, model: _Model, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Daemon]:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data, provider=model.client())
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        yield daemon
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def _open(ws: Any, workspace: Path) -> str:
    opened = await ask(ws, {"type": "open_workspace", "path": str(workspace)}, "session_state")
    sid = str(opened["session_id"])
    await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
    return sid


async def _answer(ws: Any, sid: str, text: str) -> str:
    """What the chat answers to *text*."""
    await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": text}))
    said = ""
    while True:
        frame = await recv_until(ws, lambda f: f["type"] in ("assistant_delta", "turn_complete"))
        if frame["type"] == "turn_complete":
            assert not frame.get("failed"), frame
            return said
        said += frame["delta"]


async def test_what_a_window_sends_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Model()
    async with _running(tmp_path / "data", model, monkeypatch) as daemon, window(daemon) as ws:
        work = tmp_path / "ws"
        os.makedirs(work)
        sid = await _open(ws, work)
        assert await _answer(ws, sid, f"half {HALF} pair") == "Hello."
        assert "half \\ufffd pair" in json.dumps(model.asked)
        assert await _answer(ws, sid, "and now?") == "Hello."

        named = {"type": "rename_session", "session_id": sid, "title": f"a {HALF} name"}
        listed = await ask(ws, named, "session_list")
        assert [row["title"] for row in listed["sessions"]] == ["a \ufffd name"]
        searched = {"type": "search_sessions", "query": f"half {HALF}"}
        found = await ask(ws, searched, "session_search_results")
        assert found["query"] == "half \ufffd"


async def test_a_chat_that_an_earlier_version_left_stuck_works_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = tmp_path / "data", tmp_path / "ws"
    os.makedirs(work)
    persist = SessionPersist(data)
    persist.append_event("s1", UserTurn(session_id="s1", turn_id="t1", content="hi", seq=1))
    persist.append_event(
        "s1", TurnComplete(session_id="s1", tokens=0, cost=0, tier="brain", duration=0, seq=2)
    )
    arguments = '{"path": "a\\ud800"}'
    read = ToolCall(id="c1", function=FunctionCall(name="fs_read", arguments=arguments))
    talk = [
        ChatMessage(role="user", content="hi"),
        ChatMessage(role="assistant", content=None, tool_calls=[read]),
        ChatMessage(role="tool", content=f"no file a{HALF}", tool_call_id="c1"),
        ChatMessage(role="user", content=f"half {HALF} pair"),
    ]
    persist.save_conversation("s1", talk)
    waits = {"id": "m1", "display": f"waits {HALF}", "provider": f"waits {HALF}"}
    persist.save_queue("s1", [{**waits, "images_dropped": 0, "held": True}])
    store = SessionStore(data)
    await store.upsert("s1", str(work), "idle")
    await store.set_title("s1", f"a {HALF} name")
    await store.flush()

    model = _Model()
    async with _running(data, model, monkeypatch) as daemon, window(daemon) as ws:
        listed = await ask(ws, {"type": "list_sessions"}, "session_list")
        assert [row["title"] for row in listed["sessions"]] == ["a \ufffd name"]
        await ws.send(json.dumps({"type": "attach", "session_id": "s1", "from_seq": 3}))
        assert await _answer(ws, "s1", "are you there?") == "Hello."
        # The message that was held goes too, when the person sends it.
        await ws.send(json.dumps({"type": "send_queued", "session_id": "s1", "queued_id": "m1"}))
        queued = await recv_until(ws, lambda f: f["type"] == "user_turn")
        assert queued["content"] == "waits \ufffd"
        done = await recv_until(ws, lambda f: f["type"] == "turn_complete")
        assert not done["failed"]
    asked = json.dumps(model.asked)
    assert "half \\ufffd pair" in asked and "no file a\\ufffd" in asked


async def test_an_emoji_that_a_model_cuts_in_two_comes_whole() -> None:
    model = _Model()
    pieces = [
        {"reasoning_content": f"why {FIRST}"},
        {"reasoning_content": f"{SECOND} so"},
        {"reasoning_details": [{"index": 0, "type": "reasoning.text", "text": FIRST}]},
        {"reasoning_details": [{"index": 0, "type": "reasoning.text", "text": SECOND}]},
        {"content": "a "},
        {"content": FIRST},
        {"content": SECOND},
        {"content": f" b {HALF} c {FIRST}"},
        _call("note", f'{{"text": "{FIRST}'),
        _call("note", f'{SECOND}"}}'),
    ]
    model.replies = iter([pieces])
    client = model.client()
    request = ChatCompletionRequest(model="m", messages=[ChatMessage(role="user", content="go")])
    chunks = [c async for c in client.chat_completion_stream(request) if isinstance(c, StreamChunk)]
    await client.close()

    assert "".join(c.delta.content or "" for c in chunks) == "a \U0001f600 b \ufffd c \ufffd"
    details = [d["text"] for c in chunks for d in c.delta.reasoning_details or ()]
    assert "".join(details) == "\U0001f600"
    assert "".join(c.delta.reasoning or "" for c in chunks) == "why \U0001f600 so\U0001f600"
    calls = [t.function_arguments or "" for c in chunks for t in c.delta.tool_calls or ()]
    assert json.loads("".join(calls)) == {"text": "\U0001f600"}
    for chunk in chunks:
        str(chunk).encode("utf-8")


async def test_a_call_whose_arguments_spell_half_a_pair_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Model()
    model.replies = iter([[_call("fs_read", '{"path": "no\\ud800.txt"}')], [{"content": "Done."}]])
    async with _running(tmp_path / "data", model, monkeypatch) as daemon, window(daemon) as ws:
        work = tmp_path / "ws"
        os.makedirs(work)
        sid = await _open(ws, work)
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": "go"}))
        result = await recv_until(ws, lambda f: f["type"] in ("tool_result", "turn_complete"))
        assert result["type"] == "tool_result", result
        assert "no\ufffd.txt" in result["output"]
        ended = await recv_until(ws, lambda f: f["type"] == "turn_complete")
        assert not ended["failed"]


@pytest.mark.skipif(sys.platform != "linux", reason="the file system takes UTF-8 names only")
async def test_a_file_name_that_is_not_text_does_not_stop_the_folders_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "ws"
    os.makedirs(work)
    os.close(os.open(os.fsencode(work) + b"/bad\xff.txt", os.O_CREAT | os.O_WRONLY))
    assert "bad\ufffd.txt" in WorkspaceManifest().build(work).text
    model = _Model()
    async with _running(tmp_path / "data", model, monkeypatch) as daemon, window(daemon) as ws:
        assert await _answer(ws, await _open(ws, work), "hi") == "Hello."


async def test_no_event_and_no_result_holds_half_a_pair() -> None:
    event = AssistantDelta(session_id="s", delta=f"a {HALF} é", seq=1)
    assert json.loads(event.model_dump_json())["delta"] == "a \ufffd é"
    log = SessionEventLog()
    stored = await log.add(event)
    assert isinstance(stored, AssistantDelta) and stored.delta == "a \ufffd é"
    result = ToolResult(tool_call_id="c", name="n", status="success", output=f"x{HALF}")
    assert result.output == "x\ufffd"


def test_a_first_message_with_half_a_pair_is_malformed() -> None:
    """It was read as a wrong token, and a wrong token is another answer."""
    hello = {"type": "hello", "version": 1, "token": HALF}
    pair = {"type": "pair", "version": 1, "code": f"ABCD234{HALF}", "device_name": "x"}
    for parse, first in ((parse_hello, hello), (parse_pair, pair)):
        with pytest.raises(HandshakeError) as refused:
            parse(json.dumps(first))
        assert refused.value.code == "bad_request"


def test_only_a_half_is_changed() -> None:
    from tstd.valid_text import valid_json, valid_json_text, valid_text

    for text in ("", "plain", "é ñ 漢", "\U0001f600", "\ufffd"):
        assert valid_text(text) is text
    assert valid_text(f"{FIRST}{SECOND}") == "\U0001f600"
    assert valid_text(f"{SECOND}{FIRST}a") == "\ufffd\ufffda"
    for raw in ('"\\ud83d\\ude00"', '"\\\\ud800"', '"\\u00e9\\n"', '{"a": [1, null]}', '"\\"\\\\"'):
        assert valid_json_text(raw) is raw or valid_json_text(raw) == raw
        assert valid_json(raw) == json.loads(raw)
    assert valid_json('{"a\\ud800": ["\\uDE00", "\\ud83d\\ud83d\\ude00"]}') == {
        "a\ufffd": ["\ufffd", "\ufffd\U0001f600"]
    }
    message = parse_client_message('{"type": "search_sessions", "query": "\\\\ud800 \\ud800"}')
    assert message.model_dump()["query"] == "\\ud800 \ufffd"
