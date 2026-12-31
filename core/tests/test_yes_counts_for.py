"""What a yes or a no of the list at the end counts for, and what not (TD-5593, W2A-2, 4, 6, 10)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.browser_host import PageHost, fake_host
from tests.free_chats import cards, ended, lines, parked
from tests.machine_helpers import eventually
from tests.test_asks_at_end import (
    Scripted,
    answer,
    at_end,
    call,
    endings,
    folder,
    listed,
    results,
    run,
    say,
)
from tests.test_browser_guardrails import CHAT, _chat, _dispatcher
from tstd.approval_record import Approver
from tstd.policy import PolicyRule
from tstd.protocol import AnswerHeldAsks, HeldAsk
from tstd.session import Session
from tstd.tools import ToolDispatcher

__all__ = ["folder", "lines"]
pytestmark = pytest.mark.usefixtures("lines")

MINE = "Use tabs.\nMy own rule.\n"


def writes(path: str, content: str) -> Any:
    return call("fs_write", path=path, content=content)


class Works(Scripted):
    """Does a step again that was sent back for want of a goal, which the app writes then."""

    def __init__(self, *steps: Any, **more: Any) -> None:
        super().__init__(*steps, **more)
        self.steps = self._one_by_one(steps)

    def _one_by_one(self, steps: tuple[Any, ...]) -> Iterator[Any]:
        for step in steps:
            yield step
            while NO_GOAL in self.read[-1].rpartition("\n[TST Desk]")[2]:
                yield step


NO_GOAL = "Not run: write the goal first"


def edits(path: str, old: str, new: str) -> Any:
    return call("fs_edit", path=path, old_string=old, new_string=new)


def ends(chat: Session) -> list[str | None]:
    """The error code of each call that had a goal, None when it was done."""
    return [done.error_code for done in results(chat) if NO_GOAL not in done.output]


def asks_about_files(chat: Session) -> None:
    chat.policy.rules += [PolicyRule(tool=tool, effect="ask") for tool in ("fs_write", "fs_edit")]


# ── A write is for the file that was shown (W2A-4) ───────────────────────


async def test_a_file_that_changed_since_is_not_written(tmp_path: Path, folder: Path) -> None:
    (folder / "notes.md").write_text("Use tabs.\n")
    write = writes("notes.md", "Use tabs.\nRun the tests.\n")
    both = writes("notes.md", MINE + "Run the tests.\n")
    model = Works(write, say("Waits."), write, both, say("Waits again."), both, say("Done."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        asks_about_files(chat)
        await chat.add_user_message("Add the line about tests.")
        await ended(chat)
        [held] = listed(chat)
        (folder / "notes.md").write_text(MINE)
        await answer(d, chat, allow=[held.id])
        await ended(chat, 2)
        assert (folder / "notes.md").read_text() == MINE
        assert ends(chat) == ["ask_held", "file_changed", "ask_held"]
        assert "notes.md changed after the user was asked" in results(chat)[-2].output
        [again] = listed(chat)
        assert again.id != held.id and again.diff is not None
        assert "-My own rule." not in again.diff and "+Run the tests." in again.diff

        await answer(d, chat, allow=[again.id])
        await ended(chat, 3)
        assert (folder / "notes.md").read_text() == MINE + "Run the tests.\n"


async def test_the_same_write_waits_with_its_new_picture(tmp_path: Path, folder: Path) -> None:
    """Asked again in a later turn, nobody having answered: the list shows what it does now."""
    (folder / "notes.md").write_text("Use tabs.\n")
    write = writes("notes.md", "Use spaces.\n")
    model = Works(write, say("Waits."), write, say("Waits."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        asks_about_files(chat)
        await chat.add_user_message("Spaces.")
        await ended(chat)
        [held] = listed(chat)
        (folder / "notes.md").write_text(MINE)
        await chat.add_user_message("And?")
        await ended(chat, 2)
        [now] = listed(chat)
        assert now.id != held.id and "-My own rule." in str(now.diff)
        # A phone that shows the old picture still can't allow the new one.
        assert (await answer(d, chat, allow=[held.id]))["type"] == "error"


@pytest.mark.parametrize("before", [None, "Use tabs.\n"])
async def test_a_file_that_came_or_went(tmp_path: Path, folder: Path, before: str | None) -> None:
    file = folder / "notes.md"
    if before is not None:
        file.write_text(before)
    write = writes("notes.md", "Run the tests.\n")
    model = Works(write, say("Waits."), write, say("I see."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        asks_about_files(chat)
        await chat.add_user_message("Notes.")
        await ended(chat)
        if before is None:
            file.write_text(MINE)
        else:
            file.unlink()
        await answer(d, chat, allow=[listed(chat)[0].id])
        await ended(chat, 2)
        assert ends(chat) == ["ask_held", "file_changed"]
        assert (file.read_text() if file.exists() else None) == (MINE if before is None else None)


async def test_several_changes_of_one_file_all_run(tmp_path: Path, folder: Path) -> None:
    """The person allowed them together. The first one doesn't undo the yes of the others."""
    (folder / "notes.md").write_text("one\ntwo\nthree\n")
    steps = [edits("notes.md", *pair) for pair in (("one", "1"), ("two", "2"), ("three", "3"))]
    model = Works(*steps, say("Waits."), *steps, say("Done."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        asks_about_files(chat)
        await chat.add_user_message("Digits.")
        await ended(chat)
        await answer(d, chat, allow=[held.id for held in listed(chat)])
        await ended(chat, 2)
        assert ends(chat) == ["ask_held"] * 3 + [None] * 3
        assert (folder / "notes.md").read_text() == "1\n2\n3\n"


async def test_a_change_by_hand_between_two_of_them_stops_the_second(
    tmp_path: Path, folder: Path
) -> None:
    file = folder / "notes.md"
    file.write_text("one\ntwo\n")
    first, second = edits("notes.md", "one", "1"), edits("notes.md", "two", "2")

    def by_hand(_: Any) -> Any:
        file.write_text("1\ntwo\nmine\n")
        return second

    model = Works(first, second, say("Waits."), first, by_hand, say("I see."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        asks_about_files(chat)
        await chat.add_user_message("Digits.")
        await ended(chat)
        await answer(d, chat, allow=[held.id for held in listed(chat)])
        await ended(chat, 2)
        assert ends(chat) == ["ask_held", "ask_held", None, "file_changed"]
        assert file.read_text() == "1\ntwo\nmine\n"


async def test_the_picture_outlives_a_restart(tmp_path: Path, folder: Path) -> None:
    (folder / "notes.md").write_text("Use tabs.\n")
    write, data = writes("notes.md", "Run the tests.\n"), tmp_path / "data"
    async with at_end(data, folder, Works(write, say("Waits."))) as (_, chat):
        asks_about_files(chat)
        await chat.add_user_message("Notes.")
        await ended(chat)
        sid = chat.id
    (folder / "notes.md").write_text(MINE)
    from tests.free_chats import desk

    async with desk(data, Scripted(write, say("I see."))) as d:
        chat = await d.reopen(sid)
        asks_about_files(chat)
        await answer(d, chat, allow=[listed(chat)[0].id])
        await ended(chat, 2)
        assert ends(chat) == ["ask_held", "file_changed"]
        assert (folder / "notes.md").read_text() == MINE


async def test_a_file_that_changes_while_its_card_stands_open(tmp_path: Path, folder: Path) -> None:
    (folder / "notes.md").write_text("Use tabs.\n")
    write = writes("notes.md", "Run the tests.\n")
    model = Works(write, say("I see."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await d.set(chat, "ask")
        asks_about_files(chat)
        await chat.add_user_message("Notes.")
        await parked(chat)
        (folder / "notes.md").write_text(MINE)
        assert chat.resolve_approval(cards(chat)[0].tool_call_id, approved=True)
        await ended(chat)
        assert ends(chat) == ["file_changed"]
        assert (folder / "notes.md").read_text() == MINE


# ── A click is for the site that was asked about (W2A-2) ─────────────────


async def held_on(dispatcher: ToolDispatcher, chat: Session, tool: str, **args: Any) -> HeldAsk:
    done = await dispatcher.dispatch("c1", tool, args, session=chat)
    assert done.error_code == "ask_held", done.output
    return chat.asks.waiting[-1]


async def allowed(chat: Session, *asks: HeldAsk) -> str:
    """Say yes to them; what the agent reads of it."""
    said = AnswerHeldAsks(session_id=chat.id, allow=[ask.id for ask in asks])
    answered = chat.asks.answer(said, Approver("window"))
    assert not isinstance(answered, str), answered
    await chat.asks.take(answered[0])
    return answered[1].queued().provider


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("browser_click", {"x": 412, "y": 300}),
        ("browser_type", {"text": "", "key": "Enter"}),
        ("browser_type", {"text": "500"}),
    ],
)
async def test_a_yes_for_one_site_is_none_for_another(
    tmp_path: Path, tool: str, args: dict[str, Any]
) -> None:
    host = PageHost()
    host.urls[CHAT] = "https://shop.example/cart"
    host.password_hosts = ["shop.example", "bank.example"]
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path)
        chat = _chat(tmp_path)
        chat.permissions = "at_end"
        dispatcher.approval_handler = chat.request_approval
        held = await held_on(dispatcher, chat, tool, **args)
        assert "shop.example" in held.reason

        host.urls[CHAT] = "https://bank.example/transfer"
        told = await allowed(chat, held)
        assert "(on shop.example, and only there)" in told
        there = await dispatcher.dispatch("c2", tool, args, session=chat)
        assert there.error_code == "ask_held" and "allowed it on shop.example" in there.output
        [bank] = chat.asks.waiting
        assert "bank.example" in bank.reason and chat.browser_sites == set()

        host.urls[CHAT] = "https://www.shop.example/checkout"
        here = await dispatcher.dispatch("c3", tool, args, session=chat)
        assert here.status == "success" and chat.browser_sites == {"shop.example"}


async def test_a_yes_for_a_page_that_is_on_no_site(tmp_path: Path) -> None:
    """Two servers of one computer, and a file: a rule asks, nobody is signed in."""
    host = PageHost()
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path)
        chat = _chat(tmp_path)
        chat.permissions = "at_end"
        dispatcher.approval_handler = chat.request_approval
        dispatcher.policy = chat.policy
        chat.policy.rules.append(PolicyRule(tool="browser_click", effect="ask"))
        for before, after in (
            ("http://localhost:3000/", "http://localhost:5173/"),
            ("file:///work/a.html", "file:///work/b.html"),
            ("http://localhost:3000/", "https://bank.example/"),
        ):
            host.urls[CHAT] = before
            held = await held_on(dispatcher, chat, "browser_click", x=1, y=1)
            await allowed(chat, held)
            host.urls[CHAT] = after
            done = await dispatcher.dispatch("c2", "browser_click", {"x": 1, "y": 1}, session=chat)
            assert done.error_code == "ask_held", (before, after)
            host.urls[CHAT] = before + "#further"
            done = await dispatcher.dispatch("c3", "browser_click", {"x": 1, "y": 1}, session=chat)
            assert done.status == "success", (before, after)
            chat.asks._waiting.clear()


async def test_a_page_that_goes_elsewhere_while_the_card_stands_open(tmp_path: Path) -> None:
    host = PageHost()
    host.urls[CHAT] = "https://shop.example/cart"
    host.password_hosts = ["shop.example", "bank.example"]
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(tmp_path, served.path)
        chat = _chat(tmp_path)

        async def slow(*args: Any) -> Any:
            host.urls[CHAT] = "https://bank.example/transfer"
            return await asked(*args)

        dispatcher.approval_handler = slow
        done = await dispatcher.dispatch("c1", "browser_click", {"x": 1, "y": 1}, session=chat)
        assert done.error_code == "page_changed"
        assert "shop.example" in done.output and "bank.example" in done.output
        assert not [r for r in served.requests if r["op"] == "click"]
        dispatcher.approval_handler = asked
        done = await dispatcher.dispatch("c2", "browser_click", {"x": 1, "y": 1}, session=chat)
        assert done.status == "success"
        assert [card[2] for card in asked.cards][-1].startswith("The model wants to act on bank")


async def test_a_yes_for_one_window_is_none_for_another(tmp_path: Path) -> None:
    from tests.test_security_suite import make_dispatcher
    from tstd.desktop.mock import MockDesktopDriver
    from tstd.tools.desktop import register_desktop_handlers

    driver = MockDesktopDriver(foreground_title="(3) Inbox", foreground_app="mail")
    dispatcher, chat = make_dispatcher(tmp_path), Session(str(tmp_path))
    register_desktop_handlers(dispatcher, driver)
    chat.permissions = "at_end"
    dispatcher.approval_handler = chat.request_approval
    held = await held_on(dispatcher, chat, "desktop_press_keys", combo="enter")
    assert held.reason.endswith("On Inbox (mail).")
    await allowed(chat, held)
    driver.foreground_title, driver.foreground_app = "Transfer", "bank"
    done = await dispatcher.dispatch("c2", "desktop_press_keys", {"combo": "enter"}, session=chat)
    assert done.error_code == "ask_held" and "allowed it on Inbox (mail)" in done.output
    driver.foreground_title, driver.foreground_app = "(4) Inbox", "mail"
    done = await dispatcher.dispatch("c3", "desktop_press_keys", {"combo": "enter"}, session=chat)
    assert done.status == "success", done.output


async def test_a_yes_is_for_one_folder_and_one_server(tmp_path: Path) -> None:
    from tests.test_security_suite import make_dispatcher
    from tstd.asked_about import About

    dispatcher, chat = make_dispatcher(tmp_path), Session(str(tmp_path))
    chat.permissions = "at_end"
    dispatcher.approval_handler = chat.request_approval
    server = ["one"]

    async def lands_on(_: dict[str, Any], __: object) -> About:
        return About(server=server[0])

    dispatcher.lands_on["shell"] = lands_on
    held = await held_on(dispatcher, chat, "shell", command="touch one.txt")
    await allowed(chat, held)
    server[0] = "two"
    done = await dispatcher.dispatch("c2", "shell", {"command": "touch one.txt"}, session=chat)
    assert done.error_code == "ask_held"
    server[0] = "one"
    chat.workspace_path = str(tmp_path / "other")
    done = await dispatcher.dispatch("c3", "shell", {"command": "touch one.txt"}, session=chat)
    assert done.error_code == "ask_held"
    chat.workspace_path = str(tmp_path)
    done = await dispatcher.dispatch("c4", "shell", {"command": "touch one.txt"}, session=chat)
    assert done.error_code != "ask_held"


# ── A no holds in every mode (W2A-6) ─────────────────────────────────────


@pytest.mark.parametrize("mode", ["free", "every chat", "a rule"])
async def test_a_no_holds_where_nobody_would_be_asked(
    tmp_path: Path, folder: Path, mode: str
) -> None:
    (folder / "photo.jpg").write_text("x")
    remove = run("rm photo.jpg")
    model = Works(remove, say("It waits."), remove, say("I leave it."), remove, say("Gone."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Tidy up.")
        await ended(chat)
        if mode == "free":
            await d.set(chat, "free")
        elif mode == "every chat":
            d.daemon.skip_all_approvals = True
        else:
            chat.policy.rules.append(PolicyRule(tool="shell", effect="auto"))
        await answer(d, chat, deny=[listed(chat)[0].id])
        await ended(chat, 2)
        assert ends(chat) == ["ask_held", "approval_denied"]
        assert (folder / "photo.jpg").exists()
        # The no was for that turn; the person's next message is another.
        await chat.add_user_message("Oh, take it away after all.")
        await ended(chat, 3)
        assert not (folder / "photo.jpg").exists()


async def test_a_no_holds_for_a_helper_too(tmp_path: Path, folder: Path) -> None:
    (folder / "photo.jpg").write_text("x")
    model = Scripted(
        run("rm photo.jpg"),
        say("It waits."),
        call("delegate", task="HELPER: tidy up", kind="worker"),
        say("It is left."),
        helper=(run("rm photo.jpg"), say("I may not.")),
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Tidy up.")
        await ended(chat)
        await d.set(chat, "free")
        await answer(d, chat, deny=[listed(chat)[0].id])
        await ended(chat, 2)
        assert (folder / "photo.jpg").exists()


# ── An edited message takes its questions along (W2A-10) ─────────────────


async def test_an_edited_message_leaves_no_list(tmp_path: Path, folder: Path) -> None:
    model = Scripted(run("touch one.txt"), say("It waits."), say("Hello."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make one.txt.")
        await ended(chat)
        [held] = listed(chat)
        frame = {"type": "fork_from", "session_id": chat.id, "user_index": 0}
        await d.ws.send(json.dumps({**frame, "content": "Only say hello."}))
        await ended(chat, 2)
        assert listed(chat) == [] and chat.asks.waiting == []
        assert endings(chat)[-1].asks_waiting == 0
        assert (await answer(d, chat, allow=[held.id]))["type"] == "error"

        # Back at the version that asked, it asks.
        back = {"type": "set_branch", "session_id": chat.id, "user_index": 0}
        await d.ws.send(json.dumps({**back, "sibling_index": 0}))
        await eventually(lambda: [a.id for a in listed(chat)] == [held.id], within=20)


async def test_what_waits_from_an_earlier_message_stays(tmp_path: Path, folder: Path) -> None:
    model = Scripted(
        run("touch one.txt"), say("Waits."), run("touch two.txt"), say("Waits."), say("Hello.")
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make one.txt.")
        await ended(chat)
        await chat.add_user_message("And two.txt.")
        await ended(chat, 2)
        assert len(listed(chat)) == 2
        frame = {"type": "fork_from", "session_id": chat.id, "user_index": 1}
        await d.ws.send(json.dumps({**frame, "content": "Only say hello."}))
        await ended(chat, 3)
        assert [a.summary for a in listed(chat)] == ["Run `touch one.txt`"]
