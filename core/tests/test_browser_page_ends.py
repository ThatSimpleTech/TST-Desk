"""The daemon and the agent's Chrome (TD-5591).

The page goes with its turn, the person is told once that their browser is used, and
Settings names it.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_chrome_driver import Bench, until
from tests.test_chrome_driver import bench as bench
from tstd.browser import ChromeBrowser, MockBrowserDriver
from tstd.browser.chrome_find import Found
from tstd.daemon import Daemon
from tstd.protocol import SessionState as SessionStateEvent
from tstd.protocol import ToolResult, TurnComplete
from tstd.session import Session

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the stand-in takes its pipes at the descriptors 3 and 4"
)

WEB = "http://a.test/"


@pytest.fixture
async def daemon(tmp_path: Path) -> Any:
    daemon = Daemon(data_dir=tmp_path / "engine")
    yield daemon
    await daemon._shutdown()


async def _chat(daemon: Daemon, folder: Path) -> Session:
    await asyncio.to_thread(folder.mkdir)
    raw = await daemon._handle_message(
        json.dumps({"type": "open_workspace", "path": str(folder)}), None
    )
    session = daemon.session_registry.get(json.loads(raw or "")["session_id"])
    assert session is not None
    return session


def _ended(session: Session) -> TurnComplete:
    return TurnComplete(session_id=session.id, tokens=0, cost=0, tier="brain", duration=0, seq=1)


async def test_the_page_closes_when_the_turn_ends_and_only_that_chats(
    daemon: Daemon, bench: Bench, tmp_path: Path
) -> None:
    daemon.browser_driver = chrome = bench.browser()
    one, two = await _chat(daemon, tmp_path / "one"), await _chat(daemon, tmp_path / "two")
    for session in (one, two):
        await chrome.tab(session.id).check(WEB)
    await one.event_log.add(_ended(one))
    await until(lambda: not chrome.has_page(one.id))
    assert chrome.has_page(two.id)
    await until(lambda: len(bench.asked("Target.disposeBrowserContext")) == 1)


async def test_the_page_closes_when_the_chat_stops(
    daemon: Daemon, bench: Bench, tmp_path: Path
) -> None:
    daemon.browser_driver = chrome = bench.browser()
    session = await _chat(daemon, tmp_path / "one")
    await chrome.tab(session.id).check(WEB)
    paused = SessionStateEvent(session_id=session.id, state="paused", seq=1)
    await session.event_log.add(paused)
    await asyncio.sleep(0.1)
    # A question to the person doesn't end the turn: the page is still needed.
    assert chrome.has_page(session.id)
    stopped = SessionStateEvent(session_id=session.id, state="cancelled", seq=1)
    await session.event_log.add(stopped)
    await until(lambda: not chrome.has_page(session.id))


async def test_a_turn_without_a_page_starts_nothing(daemon: Daemon, tmp_path: Path) -> None:
    session = await _chat(daemon, tmp_path / "one")
    for backend in (ChromeBrowser(tmp_path / "data"), MockBrowserDriver()):
        daemon.browser_driver = backend
        await session.event_log.add(_ended(session))
    assert "browser-page-close" not in {task.get_name() for task in daemon._tasks}


async def test_the_person_is_told_once_that_the_agent_uses_their_browser(
    daemon: Daemon, bench: Bench, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[str, dict[str, Any]]] = []

    async def broadcast(payload: str, *, audience: str = "all", **_: Any) -> None:
        if json.loads(payload)["type"] == "agent_browser_first_use":
            told.append((audience, json.loads(payload)))

    monkeypatch.setattr(daemon.ws_server, "broadcast", broadcast)
    session = await _chat(daemon, tmp_path / "one")

    async def result(engine: Daemon = daemon) -> None:
        await engine._on_session_event(
            ToolResult(session_id=session.id, tool_call_id="1", status="success", output="", seq=1),
            session.event_log,
        )

    daemon.browser_driver = chrome = bench.browser()
    await result()
    assert told == []  # another tool's: no page was opened yet
    await chrome.tab(session.id).check(WEB)
    await result()
    assert told == []  # nobody has the chat open; it waits
    daemon._attached_clients[session.id] = {object()}  # type: ignore[assignment]
    await result()
    await result()
    line = {"type": "agent_browser_first_use", "seq": 1, "name": "Google Chrome"}
    assert told == [("loopback", line)]
    # The next start of the engine knows it, too.
    daemon._browser_told = False
    await result()
    assert len(told) == 1
    daemon._attached_clients.clear()


async def _shown(daemon: Daemon) -> Any:
    raw = await daemon._handle_message('{"type": "check_cu_permissions"}', None)
    return json.loads(raw or "")["agent_browser"]


async def test_settings_is_told_which_browser_the_agent_has(
    daemon: Daemon, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def there(found: Found) -> None:
        monkeypatch.setattr("tstd.browser.chrome.find_browser", lambda _program="": found)
        daemon.browser_driver = ChromeBrowser(tmp_path / "data")

    there(Found("Google Chrome", "/opt/chrome"))
    assert await _shown(daemon) == {"name": "Google Chrome", "version": "", "why": ""}
    there(Found(why="No Chrome was found."))
    assert await _shown(daemon) == {"name": "", "version": "", "why": "No Chrome was found."}
    # Somebody chose another browser in the config file: nothing to say about Chrome.
    daemon.browser_driver = MockBrowserDriver()
    assert await _shown(daemon) is None
