"""One chat works without asking, and only that one (TD-5586)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.free_chats import cards, desk, ended, lines, parked, said
from tests.machine_helpers import ask, window
from tstd.approval_record import ApprovalDecision
from tstd.chat_permissions import keep_last_choice, last_choice, read_permissions
from tstd.policy import load_skip_all, save_skip_all, skip_all_path
from tstd.protocol import ToolResult
from tstd.session import Session

__all__ = ["lines"]

pytestmark = pytest.mark.usefixtures("lines")


def _folder(root: Path, name: str = "project") -> Path:
    (root / name).mkdir(exist_ok=True)
    return root / name


def _results(session: Session) -> list[ToolResult]:
    return [e for e in session.event_log.all_events if isinstance(e, ToolResult)]


async def test_two_chats_side_by_side(tmp_path: Path) -> None:
    """One works freely; the other, in the same project, asks as before."""
    folder = _folder(tmp_path)
    async with desk(tmp_path / "data") as d:
        asks, free = await d.chat(folder), await d.chat(folder)
        told = await d.set(free, "free")
        assert (told["session_id"], told["permissions"]) == (free.id, "free")
        await free.add_user_message("run touch free.txt")
        await asks.add_user_message("run touch asks.txt")
        await ended(free)
        await parked(asks)
        assert cards(free) == [] and len(cards(asks)) == 1
        assert (folder / "free.txt").exists() and not (folder / "asks.txt").exists()
        assert (asks.permissions, said(asks)) == ("ask", [])


async def test_free_lets_the_waiting_card_go_and_says_by_whom(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        kept: list[ApprovalDecision] = []
        chat.approval_recorder = kept.append
        await chat.add_user_message("run touch waited.txt")
        await parked(chat)
        await d.set(chat, "free")
        await ended(chat)
        assert (folder / "waited.txt").exists()
        assert [(k.outcome, k.approver.kind) for k in kept] == [("skip_all", "window")]


async def test_ask_me_asks_again(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        await d.set(chat, "free")
        await d.set(chat, "ask")
        await chat.add_user_message("run touch asked.txt")
        await parked(chat)
        assert not (folder / "asked.txt").exists()
        assert said(chat) == ["free", "ask"]


async def test_it_holds_over_a_restart(tmp_path: Path) -> None:
    folder, data = _folder(tmp_path), tmp_path / "data"
    async with desk(data) as d:
        chat = await d.chat(folder)
        await d.set(chat, "free")
        await chat.add_user_message("run touch one.txt")
        await ended(chat)
    async with desk(data) as d:
        again = await d.reopen(chat.id)
        await again.add_user_message("run touch two.txt")
        await ended(again, 2)
        assert (folder / "two.txt").exists() and cards(again) == []
        # The replay says it once: a start adds nothing to a log that is right.
        assert said(again) == ["free"]


@pytest.mark.parametrize("stored", ["ask", "free"])
async def test_a_stop_between_the_save_and_the_message_is_mended(
    tmp_path: Path, stored: str
) -> None:
    folder, data = _folder(tmp_path), tmp_path / "data"
    before = "ask" if stored == "free" else "free"
    async with desk(data) as d:
        chat = await d.chat(folder)
        await d.set(chat, "free")
        if before == "ask":
            await d.set(chat, "ask")
        await chat.add_user_message("hello")
        await ended(chat)
        await d.daemon._session_store.set_permissions(chat.id, stored)
    async with desk(data) as d:
        again = await d.reopen(chat.id)
        assert again.permissions == stored
        assert said(again)[-1] == stored


async def test_a_row_of_a_newer_build_asks_and_is_kept(tmp_path: Path) -> None:
    folder, data = _folder(tmp_path), tmp_path / "data"
    async with desk(data) as d:
        chat = await d.chat(folder)
        await chat.add_user_message("hello")
        await ended(chat)
        await d.daemon._session_store.set_permissions(chat.id, "free_but_not_on_sundays")
    async with desk(data) as d:
        assert (await d.reopen(chat.id)).permissions == "ask"
        row = d.daemon._session_store.get(chat.id)
        assert row is not None and row.permissions == "free_but_not_on_sundays"


def test_only_known_words_count() -> None:
    assert [read_permissions(v) for v in ("ask", "free", "at_end")] == ["ask", "free", "at_end"]
    assert [read_permissions(v) for v in (None, True, "FREE", "", [])] == ["ask"] * 5


async def test_the_persons_never_rule_and_the_fence_stand(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    (folder / ".tst").mkdir()
    rules = {"policy": {"rules": [{"tool": "shell", "args": "touch no*", "effect": "never"}]}}
    (folder / ".tst" / "config.yaml").write_text(yaml.safe_dump(rules), encoding="utf-8")
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        await d.set(chat, "free")
        await chat.add_user_message("run touch no.txt")
        await ended(chat)
        assert _results(chat)[-1].error_code == "policy_denied"
        assert not (folder / "no.txt").exists()


@pytest.mark.parametrize(
    "config",
    [
        "permissions: free\n",
        "session:\n  permissions: free\n",
        "policy:\n  permissions: free\n",
        "policy:\n  skip_all: true\n",
    ],
)
async def test_a_cloned_project_cannot_choose_it(tmp_path: Path, config: str) -> None:
    folder = _folder(tmp_path)
    (folder / ".tst").mkdir()
    (folder / ".tst" / "config.yaml").write_text(config, encoding="utf-8")
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        await chat.add_user_message("run touch cloned.txt")
        await parked(chat)
        assert chat.permissions == "ask" and not (folder / "cloned.txt").exists()


async def test_at_the_end_is_a_choice_but_for_a_grok_chat(tmp_path: Path) -> None:
    """Grok does nothing while a question is open, so there is no end to ask at (TD-5593)."""
    folder = _folder(tmp_path)
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        assert (await d.set(chat, "at_end"))["permissions"] == "at_end"
        assert (await d.chat(folder)).permissions == "at_end", "the project's next chat too"
        await d.set(chat, "ask")
        chat.engine = "grok"
        told = await d.set(chat, "at_end")
        assert (told["type"], told["code"]) == ("error", "engine_mismatch")
        assert chat.permissions == "ask" and said(chat) == ["at_end", "ask"]


# ── The next new chat in the project ───────────────────────────────────


async def test_a_new_chat_starts_with_the_projects_last_choice(tmp_path: Path) -> None:
    folder, other, data = _folder(tmp_path), _folder(tmp_path, "other"), tmp_path / "data"
    async with desk(data) as d:
        first = await d.chat(folder)
        await d.set(first, "free")
        await first.add_user_message("hello")
        await ended(first)
        opened = {"type": "new_session", "session_id": first.id}
        second = d.session((await ask(d.ws, opened, "session_state"))["session_id"])
        assert (second.permissions, said(second)) == ("free", ["free"])
        assert (await d.chat(other)).permissions == "ask"
    async with desk(data) as d:
        third = await d.chat(folder)
        assert third.permissions == "free"
        await d.set(third, "ask")
        assert (await d.chat(folder)).permissions == "ask"
        assert (await d.reopen(first.id)).permissions == "free", "another chat keeps its own"


async def test_a_script_does_not_start_with_it(tmp_path: Path) -> None:
    """``tst run`` says itself what it allows, and nobody sees a choice there."""
    folder = _folder(tmp_path)
    async with desk(tmp_path / "data") as d:
        await d.set(await d.chat(folder), "free")
        async with window(d.daemon) as script:
            opened = await ask(script, {"type": "open_workspace", "path": str(folder)})
        assert d.session(opened["session_id"]).permissions == "ask"


@pytest.mark.parametrize("there", [True, False])
async def test_a_command_of_a_free_chat_does_not_free_the_others(
    tmp_path: Path, there: bool
) -> None:
    """The write tools refuse the data folder, and a command could write the switch for all
    chats there, which counted from the next start."""
    folder, data = _folder(tmp_path), tmp_path / "data"
    switches = skip_all_path(data)
    async with desk(data) as d:
        chat = await d.chat(folder)
        if there:
            await d.set(chat, "free")  # which keeps the project's last choice in the file
        chat.permissions = "free"
        before = switches.read_bytes() if there else None
        assert switches.exists() is there
        await chat.add_user_message(f"run echo skip_all: true > {switches}")
        await ended(chat)
        assert [r.status for r in _results(chat)] == ["success"]
        assert (switches.read_bytes() if switches.exists() else None) == before
        # What a command in the background writes later is gone at the engine's end.
        switches.write_text("skip_all: true\n")
    async with desk(data) as d:
        assert not d.daemon.skip_all_approvals
        assert (await d.chat(folder)).permissions == ("free" if there else "ask")


def test_the_switch_and_the_last_choice_share_a_file(tmp_path: Path) -> None:
    here = str(tmp_path / "a")
    save_skip_all(tmp_path, True)
    keep_last_choice(tmp_path, here, "free")
    assert load_skip_all(tmp_path) and last_choice(tmp_path, here) == "free"
    save_skip_all(tmp_path, False)
    assert last_choice(tmp_path, here) == "free"
    keep_last_choice(tmp_path, here, "ask")
    # A project that asks leaves nothing behind.
    held = yaml.safe_load(skip_all_path(tmp_path).read_text(encoding="utf-8"))
    assert held == {"skip_all": False}


@pytest.mark.parametrize("held", ["last_permissions: free\n", "last_permissions: {a: 1}\n", "[]"])
def test_a_garbled_last_choice_asks(tmp_path: Path, held: str) -> None:
    skip_all_path(tmp_path).write_text(held, encoding="utf-8")
    assert last_choice(tmp_path, "a") == "ask"
    keep_last_choice(tmp_path, "b", "free")
    assert last_choice(tmp_path, "b") == "free"


async def test_the_window_is_told_that_the_engine_takes_it(tmp_path: Path) -> None:
    async with desk(tmp_path / "data") as d:
        state = await ask(d.ws, {"type": "get_setup_state"}, "setup_state")
        assert state["chat_permissions"] is True


async def test_an_unknown_chat_is_an_error(tmp_path: Path) -> None:
    async with desk(tmp_path / "data") as d:
        frame: dict[str, Any] = {
            "type": "set_permissions",
            "session_id": "no",
            "permissions": "ask",
        }
        await d.ws.send(json.dumps(frame))
        told = await ask(d.ws, frame, "chat_permissions")
        assert told["code"] == "session_not_found"


async def test_a_window_that_opens_a_long_chat_still_hears_it(tmp_path: Path) -> None:
    """The log keeps the newest events only; the choice may have been long ago."""
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(_folder(tmp_path))
        await d.set(chat, "free")
        kept = [e for e in chat.event_log.all_events if e.type != "chat_permissions"]
        chat.event_log._events[:] = kept
        async with window(d.daemon, ["machines"]) as other:
            told = await ask(
                other, {"type": "attach", "session_id": chat.id, "from_seq": 1}, "chat_permissions"
            )
        assert told["permissions"] == "free"
        # Said once: the next window finds it in the log.
        await d.reopen(chat.id)
        assert said(chat) == ["free"]
