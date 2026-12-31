"""What goes wrong between Telegram and TST Desk (TD-5599), against a stand-in for it: a lost
connection, a computer that slept, two engines with one bot, somebody else's press."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from tests.machine_helpers import eventually
from tests.telegram_desk import Desk, quick, quiet, shown, standing
from tests.test_telegram_notify import _config
from tstd import telegram_alerts
from tstd.logging import setup_logging
from tstd.managed_policy import ManagedPolicy
from tstd.notify import telegram as telegram_api
from tstd.notify.telegram import Bot, BotError
from wholejobs.telegram import BOT, CHAT, TOKEN, Telegram

LATE = "The press on Approve came late and did nothing."


@pytest.fixture
async def server() -> AsyncIterator[Telegram]:
    async with standing() as telegram:
        yield telegram


@pytest.fixture
async def desk(
    tmp_path: Path, server: Telegram, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Desk]:
    quick(monkeypatch, server)
    made = Desk(tmp_path / "data")
    made.looked.set()
    yield made
    await made.telegram.close()


# ── The connection ────────────────────────────────────────────────────


async def test_a_question_that_found_no_connection_is_told_once_there_is_one(
    desk: Desk, server: Telegram
) -> None:
    await server.stop()
    desk.says(desk.asks())
    desk.says(desk.asks("npm test", call="c2"))
    await asyncio.sleep(0.2)
    desk.answered("c2")  # nobody needs to hear of this one any more
    await server.start()
    await shown(server)
    await asyncio.sleep(0.2)
    assert [message.labels for message in server.messages.values()] == [["Approve", "Deny", "Open"]]
    assert "npm publish" in server.last().text


async def test_the_end_is_told_once_the_connection_is_back(desk: Desk, server: Telegram) -> None:
    desk.says(desk.asks())
    await shown(server)
    await server.stop()
    desk.answered()
    await asyncio.sleep(0.2)
    assert server.last().buttons
    await server.start()
    await quiet(server)
    assert server.last().text.endswith("\n\nApproved on the computer.")


async def test_the_end_is_told_after_a_restart_if_need_be(desk: Desk, server: Telegram) -> None:
    desk.says(desk.asks())
    await shown(server)
    await server.stop()
    desk.answered()
    await desk.again()
    await server.start()
    await quiet(server)
    assert server.last().text.endswith("\n\nApproved on the computer.")
    kept = json.loads((desk.data / "telegram-alerts.json").read_text(encoding="utf-8"))
    assert kept["asked"] == []


async def test_a_press_from_while_the_connection_was_gone_does_nothing(
    desk: Desk, server: Telegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telegram_alerts, "FRESH_SECONDS", 0.3)
    desk.says(desk.asks())
    await shown(server)
    await server.stop()
    server.press("Approve")
    await asyncio.sleep(0.6)
    await server.start()
    await eventually(lambda: LATE in server.last().text)
    assert desk.took == [] and server.last().labels == ["Approve", "Deny", "Open"]
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)]


async def test_a_press_that_comes_out_of_the_computers_sleep_does_nothing(
    desk: Desk, server: Telegram
) -> None:
    """The connection can outlive the sleep, and then the old press is read at once."""
    desk.says(desk.asks())
    await shown(server)
    desk.slept = 3600.0
    server.press("Approve")
    await eventually(lambda: LATE in server.last().text)
    assert desk.took == []
    await shown(server)
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)]


async def test_a_message_whose_receipt_was_lost_works_and_loses_its_buttons_too(
    desk: Desk, server: Telegram
) -> None:
    server.loses.add("sendMessage")
    desk.says(desk.asks())
    await shown(server, 2)
    server.press("Approve", 1)
    await quiet(server)
    assert desk.took == [("c1", True)]
    assert all(m.text.endswith("Approved in Telegram.") for m in server.messages.values())


async def test_telegram_is_asked_again_when_it_says(desk: Desk, server: Telegram) -> None:
    server.refuses["sendMessage"] = (429, {"retry_after": 1})
    began = asyncio.get_running_loop().time()
    desk.says(desk.asks())
    await shown(server)
    assert asyncio.get_running_loop().time() - began >= 1


async def test_the_key_store_is_read_once_a_question_and_when_telegram_knows_the_bot_no_more(
    desk: Desk, server: Telegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[None] = []

    async def url() -> str:
        read.append(None)
        return server.url

    monkeypatch.setattr("tstd.notify.telegram.get_telegram_bot_url", url)
    monkeypatch.setattr(telegram_alerts, "POLL_SECONDS", 0.05)
    desk.says(desk.asks())
    await shown(server)
    await eventually(lambda: server.asked > 5)
    assert len(read) == 1
    server.refuses["getUpdates"] = (401, {})
    await eventually(lambda: len(read) == 2)
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)] and len(read) == 2


@pytest.mark.parametrize("code", [400, 401, 403, 404])
async def test_a_message_telegram_does_not_take_is_given_up(
    desk: Desk, server: Telegram, code: int
) -> None:
    server.refuses["sendMessage"] = (code, {})
    desk.says(desk.asks())
    await eventually(lambda: bool(server.calls) and server.calls[-1][0] == "sendMessage")
    await quiet(server)
    assert server.messages == {} and server.asked == 0


async def test_a_message_that_was_deleted_in_the_chat_is_let_go(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks())
    await shown(server)
    server.messages.clear()
    desk.answered()
    await quiet(server)


# ── Two TST Desks, or another program, with the same bot ──────────────


@pytest.mark.parametrize("conflict", ["ends the old one", "refuses the new one"])
async def test_two_computers_with_one_bot_each_get_their_own_answer(
    desk: Desk, server: Telegram, tmp_path: Path, conflict: str
) -> None:
    server.conflict = conflict  # type: ignore[assignment]
    other = Desk(tmp_path / "other")
    other.looked.set()
    try:
        desk.says(desk.asks("npm run one"))
        await shown(server)
        other.says(other.asks("npm run two", call="x1"))
        await eventually(lambda: len(server.messages) == 2)
        await asyncio.sleep(0.3)
        # The one that asked last is not the one that is answered first.
        server.press("Approve", 1)
        await eventually(lambda: bool(desk.took), 10.0)
        server.press("Deny", 2)
        await eventually(lambda: bool(other.took), 10.0)
        await quiet(server)
        assert (desk.took, other.took) == ([("c1", True)], [("x1", False)])
        endings = [message.text.splitlines()[-1] for message in server.messages.values()]
        assert endings == ["Approved in Telegram.", "Denied in Telegram."]
    finally:
        await other.telegram.close()


async def test_a_press_for_a_computer_that_is_off_is_told_so(
    desk: Desk, server: Telegram, tmp_path: Path
) -> None:
    other = Desk(tmp_path / "other")
    other.looked.set()
    other.says(other.asks("npm run two", call="x1"))
    await shown(server)
    await other.telegram.close()
    desk.says(desk.asks())
    await shown(server, 2)
    server.press("Approve", 1)
    await eventually(lambda: bool(server.toasts))
    assert server.toasts[0][1].startswith("The TST Desk that asked this isn't listening.")
    # Its question may still wait there: its buttons are for that computer to take away.
    assert server.messages[1].labels == ["Approve", "Deny", "Open"]
    server.press("Approve", 1)
    server.press("Deny", 2)
    await eventually(lambda: bool(desk.took))  # which doesn't wait for the other computer
    await eventually(lambda: not server.messages[2].buttons and server.standing == 0)
    assert desk.took == [("c1", False)] and other.took == []
    # The second press is still there for the other one, which says that it came late.
    await other.again()
    await eventually(lambda: server.messages[1].text.endswith(LATE))
    await other.telegram.close()
    assert other.took == [] and not server.messages[1].buttons
    # And Telegram still has the one that counted, behind it. It isn't told as late.
    assert server.waiting == 1
    await desk.again(desk.asks("npm test", call="c2"))
    await shown(server, 3)
    assert server.waiting == 0
    assert server.messages[2].text.endswith("Release 2.0\n\nDenied in Telegram.")


async def test_a_bot_with_a_webhook_sends_the_plain_text(desk: Desk, server: Telegram) -> None:
    server.webhook = "https://example.com/bot"
    desk.says(desk.asks())
    await eventually(lambda: bool(server.messages))
    await asyncio.sleep(0.1)
    assert server.last().text == "Approval needed: Run `npm publish`"
    assert server.last().buttons == [] and server.asked == 0


async def test_a_webhook_that_is_set_later_takes_the_buttons(desk: Desk, server: Telegram) -> None:
    desk.says(desk.asks())
    await shown(server)
    server.webhook = "https://example.com/bot"
    await quiet(server)
    assert server.last().text.endswith("no button works here. Answer in TST Desk.")


async def test_what_another_program_hears_of_stays_so(desk: Desk, server: Telegram) -> None:
    server.kinds = ["message"]
    desk.says(desk.asks())
    await shown(server)
    assert server.kinds == ["message", "callback_query"]
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)]


# ── Who may press ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "stranger",
    [
        {"chat": 99},
        {"chat": 99, "user": CHAT},
        {"user": 99},
        {"chat": -4711},
        {"chat": -4711, "user": CHAT},
    ],
)
async def test_a_press_from_another_chat_does_nothing(
    desk: Desk, server: Telegram, stranger: dict[str, int]
) -> None:
    desk.says(desk.asks())
    await shown(server)
    before = list(server.calls)
    server.press("Approve", **stranger)
    server.write("/start")
    await eventually(lambda: server.waiting == 0)
    await shown(server)
    assert desk.took == [] and server.toasts == []
    said = {method for method, _ in server.calls[len(before) :]}
    assert said == {"getUpdates"}


async def test_a_button_that_did_not_stand_there_does_nothing(desk: Desk, server: Telegram) -> None:
    desk.says(desk.asks("x" * 150))
    await shown(server)
    deny = dict(server.last().buttons)["Deny"]
    server.press("Approve", data="a" + deny[1:])
    await eventually(lambda: bool(server.toasts))
    assert desk.took == [] and server.toasts[0][1] == "Answer this one in TST Desk."
    for data in ("", "a", "a:b", ":::", "z" + deny[1:], "a:" * 9, deny + ":x"):
        server.press("Deny", data=data)
    await eventually(lambda: server.waiting == 0)
    assert desk.took == [] and len(server.toasts) == 1


@pytest.mark.parametrize("chat", [-1001234, "@releases"])
async def test_a_group_or_a_channel_gets_the_plain_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chat: int | str
) -> None:
    async with standing(chat) as server:
        quick(monkeypatch, server)
        desk = Desk(tmp_path / "data")
        desk.looked.set()
        desk.says(desk.asks())
        await eventually(lambda: bool(server.messages))
        desk.answered()
        await asyncio.sleep(0.2)
        await desk.telegram.close()
        assert [message.text for message in server.messages.values()] == [
            "Approval needed: Run `npm publish`"
        ]
        assert [method for method, _ in server.calls] == ["sendMessage"]


async def test_a_policy_that_allows_no_answer_from_elsewhere_allows_none_here(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks())
    await shown(server)
    lock = {"remote": {"bind": ""}}
    desk.config._managed = ManagedPolicy(desk.data / "policy.yaml", "active", lock=lock)
    server.press("Approve")
    await eventually(lambda: bool(server.toasts))
    assert desk.took == [] and "policy" in server.toasts[0][1]
    desk.says(desk.asks(call="c2"))
    await eventually(lambda: len(server.messages) == 2)
    assert server.last().text == "Approval needed: Run `npm publish`"


async def test_switched_off_nothing_goes_out(desk: Desk, server: Telegram) -> None:
    desk.config = _config(enabled=False, host="127.0.0.1")
    desk.says(desk.asks())
    await asyncio.sleep(0.2)
    assert server.calls == [] and not (desk.data / "telegram-alerts.json").exists()
    # And switched off while one waits, nobody asks any more.
    desk.config = _config(enabled=True, host="127.0.0.1")
    desk.says(desk.asks(call="c2"))
    await shown(server)
    desk.config = _config(enabled=False, host="127.0.0.1")
    await eventually(lambda: server.standing == 0)
    calls = len(server.calls)
    desk.answered("c2")
    await asyncio.sleep(0.3)
    assert len(server.calls) == calls


# ── The token, and the file ───────────────────────────────────────────


@pytest.fixture
def written(tmp_path: Path) -> Iterator[Path]:
    """The app's log as it is with the most said in it."""
    loggers = [logging.getLogger(name) for name in ("", "httpx", "httpcore", "websockets")]
    root, levels, handlers = loggers[0], [each.level for each in loggers], loggers[0].handlers[:]
    setup_logging(level="DEBUG", log_dir=tmp_path / "logs", log_to_stdout=False)
    try:
        yield tmp_path / "logs"
    finally:
        for handler in root.handlers:
            if handler not in handlers:
                handler.close()
        root.handlers[:] = handlers
        for each, level in zip(loggers, levels, strict=True):
            each.setLevel(level)


async def test_the_token_is_nowhere(
    written: Path, desk: Desk, server: Telegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    def log() -> str:
        return "".join(path.read_text("utf-8") for path in written.iterdir())

    server.refuses["answerCallbackQuery"] = (500, {})
    desk.says(desk.asks())
    await shown(server)
    await server.stop()
    server.press("Deny")
    await eventually(lambda: "trying again" in log())
    desk.answered()
    await server.start()
    await quiet(server)

    async def breaks(bot: Bot, method: str, **_: object) -> None:
        raise RuntimeError(f"{bot.address}/{method}")

    monkeypatch.setattr(telegram_api, "call", breaks)
    desk.says(desk.asks(call="c2"))
    await eventually(lambda: "RuntimeError" in log())
    kept = "".join(path.read_text("utf-8") for path in desk.data.iterdir() if path.is_file())
    secret = TOKEN.partition(":")[2]
    assert secret not in log()
    assert kept and secret not in kept and BOT not in kept


async def test_a_call_that_fails_says_only_how(server: Telegram) -> None:
    bot = Bot(f"{server.url.partition('/sendMessage')[0]}", str(CHAT), 1.0)
    assert TOKEN not in repr(bot)
    for address, code in ((bot.address, 404), (bot.address + "x", 401), ("http://[", 0)):
        with pytest.raises(BotError) as failed:
            await telegram_api.call(Bot(address, str(CHAT), 1.0), "nothing")
        error = failed.value
        assert error.code == code and TOKEN not in str(error) and error.__cause__ is None
    await server.stop()
    with pytest.raises(BotError) as failed:
        await telegram_api.call(bot, "getUpdates")
    assert failed.value.code == 0 and not failed.value.final


@pytest.mark.parametrize(
    "text", ["", "{", "[]", '{"tag": "x"}', '{"tag": 1, "asked": [{}]}', "\xff"]
)
async def test_a_file_nobody_can_read_is_no_reason_to_fall_silent(
    tmp_path: Path, server: Telegram, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    quick(monkeypatch, server)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "telegram-alerts.json").write_bytes(text.encode("latin-1"))
    desk = Desk(tmp_path / "data")
    desk.looked.set()
    desk.says(desk.asks())
    await shown(server)
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)]
    assert (desk.data / "telegram-alerts.json").stat().st_mode & 0o77 == 0
    await desk.telegram.close()


# ── Freshness on 409, managed policy across restart, and alert races ──


async def test_a_409_conflict_does_not_execute_stale_pre_restart_press(
    desk: Desk, server: Telegram, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W5A-1: 409 Conflict from another poller must never stamp _heard as fresh."""
    monkeypatch.setattr(telegram_alerts, "_LEFT_SECONDS", 5.0)
    server.conflict = "refuses the new one"
    asked = desk.asks("rm -rf ./prod")
    desk.says(asked)
    await shown(server)
    await desk.telegram.close()

    # User taps Approve while Engine A is offline; 300s later Engine A restarts into a 409 Conflict.
    server.press("Approve", 1)
    desk.slept = 300.0
    server.refuses["getUpdates"] = (409, {})
    other = Desk(tmp_path / "other")
    other.looked.set()
    try:
        other.says(other.asks("echo b", call="x1"))
        await eventually(lambda: len(server.messages) == 2)
        # Engine A restarts: its first getUpdates hits 409, then its next drain gets the old press.
        desk.begin()
        desk.alerts.still_asks(desk.chat, asked)
        desk.looked.set()
        await eventually(lambda: LATE in server.messages[1].text, 10.0)
        assert desk.took == []
        assert server.messages[1].text.endswith(f"{LATE} Press again.")
        assert server.messages[1].labels == ["Approve", "Deny", "Open"]
        # A fresh press made AFTER the drain counts normally.
        server.press("Approve", 1)
        await eventually(lambda: desk.took == [("c1", True)], 10.0)
    finally:
        await other.telegram.close()


async def test_remote_off_across_restart_retires_buttons_without_polling_or_opening(
    desk: Desk, server: Telegram
) -> None:
    """W5A-5: managed remote.bind='' across restart retires old buttons and stops polling."""
    asked = desk.asks("echo sensitive_args")
    desk.says(asked)
    await shown(server)
    await desk.telegram.close()
    polls_before = server.asked
    msgs_before = len(server.messages)

    lock = {"remote": {"bind": ""}}
    desk.config._managed = ManagedPolicy(desk.data / "policy.yaml", "active", lock=lock)
    desk.begin()
    desk.alerts.still_asks(desk.chat, asked)
    desk.looked.set()
    await eventually(lambda: not server.messages[1].buttons)
    await asyncio.sleep(0.2)
    assert server.asked == polls_before
    assert len(server.messages) == msgs_before
    assert server.messages[1].text.endswith(
        "\n\nThis computer's policy allows no answer from here."
    )


async def test_remote_off_blocks_open_and_retires_buttons(desk: Desk, server: Telegram) -> None:
    """W5A-5: Open is blocked just like Approve/Deny when remote.bind='' is active."""
    desk.says(desk.asks("echo sensitive_args"))
    await shown(server)
    lock = {"remote": {"bind": ""}}
    desk.config._managed = ManagedPolicy(desk.data / "policy.yaml", "active", lock=lock)
    server.press("Open")
    await eventually(lambda: bool(server.toasts))
    assert "policy" in server.toasts[0][1]
    await eventually(lambda: not server.messages[1].buttons and server.standing == 0)
    polls_after = server.asked
    await asyncio.sleep(0.2)
    assert server.asked == polls_after
    assert len(server.messages) == 1
    assert server.messages[1].text.endswith(
        "\n\nThis computer's policy allows no answer from here."
    )


async def test_late_press_racing_with_over_keeps_end_reason_and_late_note(
    desk: Desk, server: Telegram
) -> None:
    """Read-not-shown #1: _late acquiring asked.line before _tell_end must not lose the note."""
    desk.says(desk.asks())
    await shown(server)
    [asked] = list(desk.telegram._asked.values())
    bot = await desk.telegram._bot()
    assert bot is not None
    deny_data = dict(server.messages[1].buttons)["Deny"]
    press = telegram_alerts._Press(
        id="q-race",
        verb="d",
        tag=desk.telegram._tag,
        alert=asked.id,
        message=1,
        text=server.messages[1].text,
        buttons=True,
    )
    assert deny_data.startswith("d:")
    asked.over = "Approved on the computer."
    # Run _late before _tell_end (exact race window after over() sets asked.over).
    await desk.telegram._late(bot, press, asked)
    await desk.telegram._tell_end(asked)
    expected = "\n\nApproved on the computer.\n\nThe press on Deny came late and did nothing."
    assert server.messages[1].text.endswith(expected)
    assert server.messages[1].buttons == []


async def test_open_persists_offset_so_restart_does_not_replay_it_as_late(
    desk: Desk, server: Telegram
) -> None:
    """Read-not-shown #2: _take persists _offset/_done after Open across restart."""
    asked = desk.asks("echo detail")
    desk.says(asked)
    await shown(server)
    server.press("Open")
    await shown(server, 2)
    kept = json.loads((desk.data / "telegram-alerts.json").read_text(encoding="utf-8"))
    assert kept["read"]["next"] is not None
    # Re-inject the same update_id as if Telegram hadn't seen offset confirmation before restart.
    last_id = int(kept["read"]["next"]) - 1
    assert last_id in kept["read"]["done"]
    await desk.again(asked)
    await shown(server, 2)
    await asyncio.sleep(0.2)
    assert "came late" not in server.messages[1].text


async def test_listening_exit_clears_left_updates(desk: Desk, server: Telegram) -> None:
    """Read-not-shown #3: _left is cleared when _listening exits."""
    desk.says(desk.asks())
    await shown(server)
    desk.telegram._left[42] = (1.0, 1.0)
    desk.answered()
    await quiet(server)
    assert desk.telegram._left == {}


async def test_tell_end_stops_retrying_when_telegram_toggled_off(
    desk: Desk, server: Telegram
) -> None:
    """Read-not-shown #4: _tell_end exits retries when notify.telegram.enabled is False."""
    desk.says(desk.asks())
    await shown(server)
    await server.stop()
    desk.answered()
    await asyncio.sleep(0.15)
    desk.config = _config(enabled=False, host="127.0.0.1")
    await eventually(lambda: not desk.telegram._asked)
    calls_before = len(server.calls)
    await server.start()
    await asyncio.sleep(0.25)
    assert len(server.calls) == calls_before
