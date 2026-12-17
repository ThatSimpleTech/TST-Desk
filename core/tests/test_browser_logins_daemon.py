"""The daemon's side of saved logins and signed-in sites (TD-5471, TD-5472).

The four Settings messages, the site card's own Always allow, and the
proof that a sign-in never puts the password in the session log, the
model's requests or a log line.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from tests.browser_host import MemoryKeychain, PageHost, fake_host
from tests.test_loop import make_config, mock_factory, wait_for_turn
from tests.test_security_suite import make_dispatcher
from tstd.autonomy import DecisionClass
from tstd.browser import PanelBrowserDriver
from tstd.browser.logins import LoginStore
from tstd.browser.sites import SiteGrants
from tstd.daemon import Daemon
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.protocol import ApprovalRequest, BrowserLoginsImport, parse_client_message
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.tools import create_registry
from tstd.tools.browser import register_browser_handlers

SECRET = "Tr0ub4dor&3-never-shown"


@pytest.fixture
def memory_keychain(monkeypatch: pytest.MonkeyPatch) -> MemoryKeychain:
    return MemoryKeychain().install(monkeypatch)


async def _send(daemon: Daemon, message: dict[str, Any]) -> dict[str, Any]:
    raw = await daemon._handle_message(json.dumps(message), None)
    assert raw is not None
    reply: dict[str, Any] = json.loads(raw)
    return reply


async def _open(daemon: Daemon, workspace: Path) -> str:
    await asyncio.to_thread(workspace.mkdir)
    return str(
        (await _send(daemon, {"type": "open_workspace", "path": str(workspace)}))["session_id"]
    )


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


# ── The four Settings messages ───────────────────────────────────────────


async def test_import_list_remove_and_delete_the_export(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    export = tmp_path / "Passwords.csv"
    await asyncio.to_thread(
        _write, export, f"url,username,password\nhttps://a.test/,me,{SECRET}\n,x,y\n"
    )
    daemon = Daemon(data_dir=tmp_path / "data")
    try:
        imported = await _send(daemon, {"type": "browser_logins_import", "path": str(export)})
        listed = await _send(daemon, {"type": "browser_logins_list"})
        deleted = await _send(daemon, {"type": "browser_import_file_delete", "path": str(export)})
        removed = await _send(
            daemon, {"type": "browser_login_remove", "site": "a.test", "username": "me"}
        )
    finally:
        await daemon._shutdown()
    rows = [{"site": "a.test", "url": "https://a.test/", "username": "me"}]
    assert imported["type"] == "browser_logins"
    assert (imported["imported"], imported["skipped"]) == (1, 1)
    assert imported["import_path"] == str(export) and imported["logins"] == rows
    assert listed["logins"] == rows
    assert (deleted["type"], deleted["path"], deleted["ok"]) == (
        "browser_import_file_deleted",
        str(export),
        True,
    )
    assert not await asyncio.to_thread(export.exists)
    assert removed["logins"] == [] and memory_keychain.items == {}
    for reply in (imported, listed, deleted, removed):
        assert SECRET not in json.dumps(reply)


async def test_refusals_name_the_message_they_answer(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    other = tmp_path / "notes.txt"
    await asyncio.to_thread(_write, other, "keep me")
    daemon = Daemon(data_dir=tmp_path / "data")
    try:
        relative = await _send(daemon, {"type": "browser_logins_import", "path": "p.csv"})
        missing = await _send(
            daemon, {"type": "browser_logins_import", "path": str(tmp_path / "none.csv")}
        )
        not_ours = await _send(daemon, {"type": "browser_import_file_delete", "path": str(other)})
        unknown = await _send(
            daemon, {"type": "browser_login_remove", "site": "x.test", "username": "u"}
        )
    finally:
        await daemon._shutdown()
    assert (relative["type"], relative["in_reply_to"]) == ("error", "browser_logins_import")
    assert (missing["code"], missing["in_reply_to"]) == ("import_failed", "browser_logins_import")
    assert (not_ours["code"], not_ours["in_reply_to"]) == (
        "not_an_import",
        "browser_import_file_delete",
    )
    assert await asyncio.to_thread(other.exists)
    assert unknown["in_reply_to"] == "browser_login_remove"


async def test_another_computer_or_a_phone_is_refused(tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    daemon.ws_server.peer_is_remote = lambda _connection: True  # type: ignore[method-assign]
    try:
        msg = parse_client_message(json.dumps({"type": "browser_logins_list"}))
        raw = await daemon._handle_browser_login(msg, object())  # type: ignore[arg-type]
    finally:
        await daemon._shutdown()
    reply = json.loads(raw)
    assert (reply["code"], reply["in_reply_to"]) == ("loopback_only", "browser_logins_list")
    assert isinstance(
        parse_client_message(json.dumps({"type": "browser_logins_import", "path": "/x"})),
        BrowserLoginsImport,
    )


# ── The signed-in site card ──────────────────────────────────────────────


async def test_the_site_card_offers_always_allow_on_the_site_and_saves_it(
    tmp_path: Path,
) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    try:
        sid = await _open(daemon, tmp_path / "ws")
        sess = daemon.session_registry.get(sid)
        assert sess is not None
        # The chat's runner has it running already, as a turn would.
        tool = create_registry().get("browser_click")
        assert tool is not None
        sess.browser_site_cards["tc1"] = "google.com"
        parked = asyncio.create_task(
            sess.request_approval("tc1", tool, {"x": 1, "y": 1}, DecisionClass.B, "Click", "why")
        )
        for _ in range(100):
            cards = [e for e in sess.event_log.events_from(1) if isinstance(e, ApprovalRequest)]
            if cards:
                break
            await asyncio.sleep(0.01)
        [card] = cards
        assert card.always_allow_label == "Always allow on google.com"
        assert card.proposed_always_allow is None
        raw = await daemon._handle_message(
            json.dumps({"type": "always_allow", "session_id": sid, "tool_call_id": "tc1"}), None
        )
        outcome = await asyncio.wait_for(parked, 5)
    finally:
        await daemon._shutdown()
    assert raw is None and outcome.approved
    assert sess.browser_sites == {"google.com"}
    assert await SiteGrants(tmp_path / "data" / "browser-sites.json").allowed_always("google.com")
    # Not a workspace rule: the workspace's config names no browser tool.
    config = tmp_path / "ws" / ".tst" / "config.yaml"
    text = await asyncio.to_thread(config.read_text) if config.exists() else ""
    assert "browser_click" not in text and "google.com" not in text


# ── The password never reaches the model or a log ───────────────────────


async def test_a_sign_in_never_puts_the_password_in_the_session_log(
    tmp_path: Path, memory_keychain: MemoryKeychain, caplog: pytest.LogCaptureFixture
) -> None:
    export = tmp_path / "export.csv"
    await asyncio.to_thread(
        _write, export, f"url,username,password\nhttps://accounts.example.org/,me,{SECRET}\n"
    )
    logins = LoginStore(tmp_path / "data")
    await logins.import_csv(export)
    host = PageHost()
    host.urls["placeholder"] = "about:blank"
    mock = MockProvider(
        sequences={
            "test-brain": [
                Script(kind="tool_call", tool_name="browser_sign_in", tool_arguments="{}"),
                Script(kind="stream", content="Signed in."),
            ]
        },
        default=Script(kind="stream", content="done"),
    )
    session = Session(str(tmp_path))
    async with fake_host(tmp_path, host) as served:
        host.urls[session.id] = "https://www.example.org/login"
        dispatcher = make_dispatcher(tmp_path)
        register_browser_handlers(
            dispatcher,
            PanelBrowserDriver(served.path),
            logins=logins,
            grants=SiteGrants(tmp_path / "sites.json"),
        )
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
        with caplog.at_level(logging.DEBUG):
            await runner.start()
            try:
                await session.add_user_message("sign in please")
                await wait_for_turn(session, 1, 10.0)
            finally:
                await runner.cancel()
    # The fill happened: the host got the password, so the checks below can fail.
    assert host.filled == [("me", SECRET)]
    logged = "\n".join(e.model_dump_json() for e in session.event_log.all_events)
    assert "Signed in as me" in logged
    assert SECRET not in logged
    sent = json.dumps([[repr(m) for m in call.messages] for call in mock.calls])
    assert SECRET not in sent
    assert SECRET not in caplog.text
