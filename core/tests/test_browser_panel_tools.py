"""The browser tools on TST Desk's own browser (TD-5471).

Each chat drives its own tab; ``browser_read`` returns the page as capped
text; navigate takes ``go``; type takes ``key``. The tools are offered
only while the app answers, acting asks only with ``browser_asks`` on, and
a deleted chat's tab is closed.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.browser_host import FakeHost, fake_host, ok
from tests.test_loop import make_config, mock_factory, wait_for_turn
from tests.test_security_suite import make_dispatcher
from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier, DecisionRequest
from tstd.browser import TINY_PNG_B64, MockBrowserDriver, PanelBrowserDriver
from tstd.browser.page_read import ELEMENTS_CAP, TEXT_CAP
from tstd.config import ComputerUseConfig
from tstd.daemon import Daemon
from tstd.loop import _cu_offered, agent_loop, session_boundary
from tstd.mock import MockProvider, Script
from tstd.protocol import DesignHit, parse_daemon_event
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.tools import ToolDispatcher
from tstd.tools.browser import register_browser_handlers

SECRET = "correct horse battery staple"


class _Chat:
    """What the handlers read off a session: its id and where frames go."""

    def __init__(self, chat_id: str, persist: Path) -> None:
        self.id = chat_id
        self.persist_dir = persist
        self.events: list[object] = []
        self.event_log = self

    async def add(self, event: object) -> object:
        self.events.append(event)
        return event


def _panel_dispatcher(tmp_path: Path, host_path: Path) -> ToolDispatcher:
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(dispatcher, PanelBrowserDriver(host_path))
    return dispatcher


def _answer(request: dict[str, Any]) -> dict[str, Any]:
    """A host with one page open: each op's ordinary reply."""
    return {
        "open": ok(url="https://example.com/", title="Example", loading=False),
        "go": ok(url="https://a.test/", title="A", loading=False),
        "keys": ok(typed=len(request.get("text", ""))),
        "snapshot": ok(png=TINY_PNG_B64, width=1, height=1),
    }.get(str(request["op"]), ok())


def _page_value(text: str, elements: int) -> dict[str, Any]:
    box = {"x": 10, "y": 20, "width": 80, "height": 30}
    button = {"tag": "button", "role": "", "name": "Sign in", "box": box}
    return {
        "url": "https://example.com/login",
        "title": "Sign in",
        "text": text,
        "text_chars": len(text),
        "elements": [button] * elements,
        "view": {"width": 1280, "height": 800, "scroll_y": 0, "page_height": 2400},
    }


# ── browser_read ─────────────────────────────────────────────────────────


async def test_read_is_class_a_and_shows_the_page_and_its_click_points(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(value=_page_value("Welcome back", 1))) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        chat = _Chat("chat-1", tmp_path / "s")
        result = await dispatcher.dispatch("c1", "browser_read", {}, session=chat)
    assert result.status == "success"
    assert result.decision_class is DecisionClass.A
    assert host.requests[0]["tab"] == "chat-1"
    lines = result.output.splitlines()
    assert lines[0] == "https://example.com/login"
    assert "Title: Sign in" in lines
    assert "Welcome back" in lines
    # Centre of the 80x30 box at (10, 20), as browser_click wants it.
    assert '1 button "Sign in" 50,35 80x30' in lines
    assert "cut" not in result.output and "only the first" not in result.output


async def test_read_says_when_text_and_elements_are_cut(tmp_path: Path) -> None:
    value = _page_value("w" * (TEXT_CAP + 500), ELEMENTS_CAP + 1)
    async with fake_host(tmp_path, lambda r: ok(value=value)) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        result = await dispatcher.dispatch(
            "c1", "browser_read", {}, session=_Chat("chat-1", tmp_path)
        )
    assert f"the first {TEXT_CAP} of {TEXT_CAP + 500} characters" in result.output
    assert f"only the first {ELEMENTS_CAP} are listed" in result.output
    numbered = [ln for ln in result.output.splitlines() if ln.split(" ", 1)[0].isdigit()]
    assert len(numbered) == ELEMENTS_CAP


async def test_read_lists_the_newest_downloads_of_this_tab(tmp_path: Path) -> None:
    saved = [f"/Users/me/Downloads/file-{n}.pdf" for n in range(25)]

    def answer(request: dict[str, Any]) -> object:
        if request["op"] == "status":
            return ok(tabs=[{"tab": "chat-1", "downloads": saved}])
        return ok(value=_page_value("Done", 0))

    async with fake_host(tmp_path, answer) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        result = await dispatcher.dispatch(
            "c1", "browser_read", {}, session=_Chat("chat-1", tmp_path)
        )
    lines = result.output.splitlines()
    start = lines.index("Downloaded by this tab (newest last):")
    assert lines[start + 1 : start + 21] == saved[5:]
    assert lines[start + 21] == "5 earlier downloads not listed."


async def test_read_on_the_test_mock_lists_its_elements(tmp_path: Path) -> None:
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(dispatcher, MockBrowserDriver())
    result = await dispatcher.dispatch("c1", "browser_read", {}, session=_Chat("c", tmp_path))
    assert result.status == "success"
    assert '2 button "Sign in" 245,112 90x24' in result.output


# ── navigate, type ───────────────────────────────────────────────────────


async def test_each_chat_drives_its_own_tab(tmp_path: Path) -> None:
    async with fake_host(tmp_path, _answer) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        for chat in ("chat-a", "chat-b"):
            result = await dispatcher.dispatch(
                "c",
                "browser_navigate",
                {"url": "https://example.com"},
                session=_Chat(chat, tmp_path),
            )
            assert result.status == "success"
    opens = [(r["tab"], r["url"]) for r in host.requests if r["op"] == "open"]
    assert opens == [("chat-a", "https://example.com"), ("chat-b", "https://example.com")]


async def test_navigate_goes_back_and_needs_exactly_one_of_url_or_go(tmp_path: Path) -> None:
    async with fake_host(tmp_path, _answer) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        chat = _Chat("chat-1", tmp_path)
        back = await dispatcher.dispatch("c1", "browser_navigate", {"go": "back"}, session=chat)
        neither = await dispatcher.dispatch("c2", "browser_navigate", {}, session=chat)
        both = await dispatcher.dispatch(
            "c3", "browser_navigate", {"url": "https://a.test/", "go": "reload"}, session=chat
        )
    assert back.status == "success" and json.loads(back.output)["url"] == "https://a.test/"
    assert host.requests[0] == {"op": "go", "tab": "chat-1", "action": "back", "timeout_ms": 30_000}
    assert neither.error_code == both.error_code == "bad_request"
    assert [r["op"] for r in host.requests].count("go") == 1


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        ("/Users/me/My Page.html", "file:///Users/me/My%20Page.html"),
        # The tests' HOME is set per test, so this one is worked out inside it.
        ("~/a.html", None),
        ("file:///etc/hosts", "file:///etc/hosts"),
        ("https://a.test/x", "https://a.test/x"),
        ("//cdn.test/x.js", "//cdn.test/x.js"),
    ],
)
async def test_a_plain_path_opens_as_a_local_file(
    tmp_path: Path, given: str, sent: str | None
) -> None:
    if sent is None:
        sent = (Path.home() / given[2:]).as_uri()
    async with fake_host(tmp_path, _answer) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        result = await dispatcher.dispatch(
            "c1", "browser_navigate", {"url": given}, session=_Chat("chat-1", tmp_path)
        )
    assert result.status == "success"
    assert host.requests[0]["url"] == sent


async def test_type_presses_a_key_and_never_returns_the_text(tmp_path: Path) -> None:
    async with fake_host(tmp_path, _answer) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        chat = _Chat("chat-1", tmp_path)
        typed = await dispatcher.dispatch(
            "c1", "browser_type", {"text": SECRET, "key": "Enter"}, session=chat
        )
        key_only = await dispatcher.dispatch("c2", "browser_type", {"key": "Tab"}, session=chat)
        nothing = await dispatcher.dispatch("c3", "browser_type", {}, session=chat)
    keys = [r for r in host.requests if r["op"] == "keys"]
    assert keys == [
        {"op": "keys", "tab": "chat-1", "text": SECRET, "key": "Enter"},
        {"op": "keys", "tab": "chat-1", "key": "Tab"},
    ]
    assert json.loads(typed.output) == {"typed_chars": len(SECRET), "pressed": "Enter"}
    assert SECRET not in typed.output
    assert json.loads(key_only.output) == {"typed_chars": 0, "pressed": "Tab"}
    assert nothing.error_code == "bad_request"


async def test_an_unknown_key_is_refused_before_the_host(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(typed=0)) as host:
        dispatcher = _panel_dispatcher(tmp_path, host.path)
        result = await dispatcher.dispatch(
            "c1", "browser_type", {"key": "F13"}, session=_Chat("chat-1", tmp_path)
        )
    assert result.error_code == "invalid_arguments"
    assert host.requests == []


# ── Offered only while the app answers ───────────────────────────────────


def _offered_names(mock: MockProvider) -> set[str]:
    tools = mock.calls[0].tools or []
    return {t.function.name for t in tools if t.function is not None}


async def _first_request_tools(tmp_path: Path, dispatcher: ToolDispatcher) -> set[str]:
    mock = MockProvider(default=Script(kind="stream", content="done"))
    session = Session(str(tmp_path))
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(),
            mock_factory(mock),
            make_config(),
            tool_registry=dispatcher.registry,
            tool_dispatcher=dispatcher,
        ),
    )
    await runner.start()
    try:
        await session.add_user_message("look something up")
        await wait_for_turn(session, 1, 10.0)
    finally:
        await runner.cancel()
    return _offered_names(mock)


async def test_browser_tools_are_offered_only_while_the_app_answers(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(platform="macos", tabs=[])) as host:
        offered = await _first_request_tools(tmp_path, _panel_dispatcher(tmp_path, host.path))
    assert {"browser_read", "browser_navigate", "browser_click"} <= offered
    assert host.requests[0] == {"op": "status"}
    # The same socket path with no app behind it: none of them, the rest stay.
    gone = await _first_request_tools(tmp_path, _panel_dispatcher(tmp_path, host.path))
    assert not any(name.startswith("browser_") for name in gone)
    assert "fs_read" in gone and "desktop_click" in gone


def test_hiding_the_browser_keeps_mcp_tools_with_a_browser_name() -> None:
    from tests.test_cu_gate import _defs

    offered = _cu_offered(_defs("browser_click", "browser_use__open", "fs_read"), browser=False)
    assert offered is not None
    assert [d.function.name for d in offered if d.function] == ["browser_use__open", "fs_read"]


# ── Approval: browser_asks ───────────────────────────────────────────────


def _classify(tool: str, *, asks: bool, actuates: bool = True, **kw: Any) -> Any:
    boundary = Boundary(workspace_root=Path("/w"), browser_asks=asks, **kw)
    return DecisionClassifier(boundary).classify(
        DecisionRequest(tool_name=tool, is_mutation=actuates, actuates=actuates)
    )


@pytest.mark.parametrize("tool", ["browser_navigate", "browser_click", "browser_type"])
def test_browser_actions_run_unasked_unless_browser_asks(tool: str) -> None:
    unasked = _classify(tool, asks=False)
    asked = _classify(tool, asks=True)
    assert (unasked.decision_class, unasked.rule.id) == (DecisionClass.A, "browser-actuation")
    assert (asked.decision_class, asked.rule.id) == (DecisionClass.B, "desktop-actuation")


def test_desktop_and_mcp_actions_still_ask() -> None:
    assert _classify("desktop_click", asks=False).decision_class is DecisionClass.B
    mcp = DecisionRequest(tool_name="browser_click", actuates=True, provenance="mcp:web")
    decision = DecisionClassifier(Boundary(workspace_root=Path("/w"))).classify(mcp)
    assert decision.decision_class is not DecisionClass.A


def test_plan_mode_still_refuses_browser_actions() -> None:
    decision = _classify("browser_click", asks=False, plan_mode=lambda: True)
    assert decision.refused and decision.rule.id == "plan-mode"


def test_the_sessions_wall_carries_browser_asks() -> None:
    session = Session("/w")
    assert session_boundary(session).browser_asks is False
    config = make_config()
    session.config = config.model_copy(
        update={"computer_use": ComputerUseConfig(browser_asks=True)}
    )
    assert session_boundary(session).browser_asks is True


# ── The daemon: design hit-test and deleting a chat ──────────────────────


async def _open(daemon: Daemon, workspace: Path) -> str:
    await asyncio.to_thread(workspace.mkdir)
    raw = await daemon._handle_message(
        json.dumps({"type": "open_workspace", "path": str(workspace)}), None
    )
    assert raw is not None
    session_id: str = json.loads(raw)["session_id"]
    return session_id


async def _wait_for(host: FakeHost, op: str) -> dict[str, Any]:
    for _ in range(200):
        found = [r for r in host.requests if r["op"] == op]
        if found:
            return found[0]
        await asyncio.sleep(0.02)
    raise AssertionError(f"the host never got {op!r}: {host.requests}")


async def test_design_hit_test_reads_the_chats_own_tab(tmp_path: Path) -> None:
    hit = {"xpath": "//*[@id='go']", "role": "button", "box": {"x": 1, "y": 2}}
    async with fake_host(tmp_path, lambda r: ok(value=hit)) as host:
        daemon = Daemon(data_dir=tmp_path / "data")
        daemon.browser_driver = PanelBrowserDriver(host.path)
        try:
            sid = await _open(daemon, tmp_path / "ws")
            raw = await daemon._handle_message(
                json.dumps({"type": "design_hit_test", "session_id": sid, "x": 3, "y": 4}), None
            )
        finally:
            await daemon._shutdown()
    assert raw is not None
    event = parse_daemon_event(raw)
    assert isinstance(event, DesignHit) and event.xpath == "//*[@id='go']"
    assert host.requests[0]["op"] == "eval" and host.requests[0]["tab"] == sid


async def test_deleting_a_chat_closes_its_tab(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok()) as host:
        daemon = Daemon(data_dir=tmp_path / "data")
        daemon.browser_driver = PanelBrowserDriver(host.path)
        try:
            sid = await _open(daemon, tmp_path / "ws")
            reply = await daemon._handle_message(
                json.dumps({"type": "delete_session", "session_id": sid}), None
            )
            assert reply is not None and json.loads(reply)["type"] == "session_list"
            assert await _wait_for(host, "close") == {"op": "close", "tab": sid}
        finally:
            await daemon._shutdown()


async def test_deleting_a_chat_with_no_app_still_deletes(tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    try:
        sid = await _open(daemon, tmp_path / "ws")
        reply = await daemon._handle_message(
            json.dumps({"type": "delete_session", "session_id": sid}), None
        )
    finally:
        await daemon._shutdown()
    assert reply is not None and json.loads(reply)["type"] == "session_list"
    assert daemon.session_registry.get(sid) is None
