"""Approve, Deny and Open under an alert in Telegram (TD-5599), against a stand-in for it.

``tests/test_telegram_unsure.py`` has what goes wrong on the way.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.machine_helpers import eventually
from tests.telegram_desk import Desk, quick, quiet, shown, standing
from tstd.logging import REDACTED
from tstd.phone_alerts import NOBODY_WAITS
from tstd.protocol import ApprovalSandbox, ApprovalWorker
from wholejobs.telegram import Telegram

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "alert_buttons.json").read_text(encoding="utf-8")
)
SECRET = "ghp_" + "Zz9" * 12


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


# ── What stands there ─────────────────────────────────────────────────


async def test_a_call_that_waits_is_in_the_chat_with_its_buttons(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks())
    await shown(server)
    message = server.last()
    assert message.text == "Approve?\nnpm publish\n\nChat: Release 2.0"
    assert message.labels == ["Approve", "Deny", "Open"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
async def test_the_buttons_are_those_of_the_phones_own_alert(
    desk: Desk, server: Telegram, case: dict[str, object]
) -> None:
    more = {
        key: case[key]
        for key in (
            "arguments",
            "summary",
            "diff",
            "decision_class",
            "reason",
            "always_allow_label",
        )
        if key in case
    }
    if "sandbox" in case:
        more["sandbox"] = ApprovalSandbox.model_validate(case["sandbox"])
    desk.says(desk.asks(**more))  # type: ignore[arg-type]
    await shown(server)
    wanted = ["Approve"] * bool(case["approve"]) + ["Deny"] * bool(case["deny"]) + ["Open"]
    assert server.last().labels == wanted
    if "text" in case:
        assert server.last().text == f"Approve?\n{case['text']}\n\nChat: Release 2.0"


async def test_a_question_and_a_plan_can_only_be_opened(desk: Desk, server: Telegram) -> None:
    desk.says(desk.wonders())
    await shown(server)
    assert server.last().text.startswith("Question from the agent\nWhich branch? (+1 more)")
    assert server.last().labels == ["Open"]
    server.press("Open")
    await shown(server, 2)
    whole = server.last()
    assert whole.reply_to == 1 and whole.buttons == []
    assert whole.text == (
        "Which branch?\n- main: What people have now\n- next\n\n"
        "And then?\n- main: What people have now\n- next\n\nAnswer in TST Desk."
    )
    desk.says(desk.chose())
    await quiet(server)
    assert server.messages[1].text.endswith("\n\nAnswered.")
    desk.says(desk.plans("1. Look\n2. Leap"))
    await shown(server, 3)
    server.press("Open")
    await shown(server, 4)
    assert server.last().text == "1. Look\n2. Leap\n\nAnswer in TST Desk."


async def test_open_shows_all_that_the_call_does_and_no_approve_with_it(
    desk: Desk, server: Telegram
) -> None:
    command = "npm publish --registry https://example.com " + "--tag next " * 60 + "&& rm -r dist"
    worker = ApprovalWorker(
        id="w1", parent_call_id="c0", via="delegate", kind="worker", label="Release helper"
    )
    outside = ApprovalSandbox(level="none", backend="", outside=True, line="Runs on your computer.")
    desk.says(desk.asks(command, worker=worker, sandbox=outside))
    await shown(server)
    assert server.last().labels == ["Deny", "Open"]
    assert "rm -r dist" not in server.last().text
    server.press("Open")
    server.press("Open")
    await shown(server, 2)
    await eventually(lambda: len(server.toasts) == 2)
    assert len(server.messages) == 2
    whole = server.last()
    assert whole.buttons == [] and whole.text == (
        f"Run `{command}`\n\nWhy it asks: decision class B requires approval\n\n"
        "Runs on your computer.\n\nAsked by a helper: Release helper"
    )
    assert desk.took == []


async def test_open_says_what_the_line_left_out_and_never_what_a_file_holds(
    desk: Desk, server: Telegram
) -> None:
    given = {"to": "all@example.com", "body": "Hello", "copies": 2}
    desk.says(desk.asks(summary="Use send of mail", arguments=given, tool_name="mail__send"))
    await shown(server)
    server.press("Open")
    await shown(server, 2)
    assert "to: all@example.com\nbody: Hello\ncopies: 2" in server.last().text
    written = {"path": "plan.txt", "content": "Nobody else may read this."}
    for count, diff in ((3, "+Nobody else may read this."), (5, None)):
        named = {"tool_name": "fs_write", "summary": "Write plan.txt", "arguments": written}
        desk.says(desk.asks(call=f"w{count}", diff=diff, **named))
        await shown(server, count)
        assert server.last().labels == ["Deny", "Open"]
        server.press("Open")
        await shown(server, count + 1)
        assert "What it changes is shown in TST Desk." in server.last().text
    assert not any("Nobody else" in message.text for message in server.messages.values())


async def test_secrets_go_before_the_cut(desk: Desk, server: Telegram) -> None:
    # The 200th letter of the alert, and the last one Telegram takes, lie inside the key.
    desk.name = f"Keys {SECRET}"
    for number, before in enumerate((180, 3_880)):
        desk.says(desk.asks("x" * before + f" {SECRET} " + "y" * 9_000, call=f"c{number}"))
        await shown(server, 2 * number + 1)
        server.press("Open")
        await shown(server, 2 * number + 2)
    said = [message.text for message in server.messages.values()]
    assert not any("ghp_" in text for text in said)
    assert REDACTED in said[0] and REDACTED in said[1]
    assert said[1].endswith("…\nThe rest is in TST Desk.")
    kept = (desk.data / "telegram-alerts.json").read_text(encoding="utf-8")
    assert "ghp_" not in kept


async def test_named_secrets_and_typed_text_never_leave_through_telegram_or_open(
    desk: Desk, server: Telegram
) -> None:
    """Flag/var/field/arg-name secrets and typed text are scrubbed in banner, Open, fallback,
    and state file; an ordinary variable stays and keeps Approve (TD-5612, TD-5599)."""
    secret = "madeuphorse"
    desk.name = f"Deploy API_KEY={secret}"
    cases = [
        desk.asks(f"deploy --password {secret}", call="n0"),
        desk.asks(f"API_KEY={secret} npm start", call="n1"),
        desk.asks(
            summary=f'Call shop__sign_in({{"password":"{secret}","user":"ann"}})',
            arguments={"user": "ann", "password": secret, "api_key": secret},
            tool_name="shop__sign_in",
            call="n2",
        ),
        desk.asks(
            summary=f'Call desktop_type({{"text":"{secret}"}})',
            arguments={"text": secret},
            tool_name="desktop_type",
            call="n3",
        ),
    ]
    for index, event in enumerate(cases):
        desk.says(event)
        await shown(server, 2 * index + 1)
        assert server.last().labels == ["Deny", "Open"]
        server.press("Open")
        await shown(server, 2 * index + 2)
    desk.says(desk.plans(f"1. Run API_KEY={secret} make"))
    await shown(server, 9)
    server.press("Open")
    await shown(server, 10)

    said = [message.text for message in server.messages.values()]
    assert not any(secret in text for text in said)
    assert REDACTED in said[0] and REDACTED in said[1]
    assert f"password: {REDACTED}" in said[5] and f"api_key: {REDACTED}" in said[5]
    assert "characters typed" in said[7]
    assert REDACTED in said[8] and REDACTED in said[9]
    kept = (desk.data / "telegram-alerts.json").read_text(encoding="utf-8")
    assert secret not in kept

    # Ordinary non-secret variable stays whole and keeps Approve.
    desk.name = "Release 2.0"
    desk.says(desk.asks("NODE_ENV=production npm start", call="ok1"))
    await shown(server, 11)
    assert server.last().labels == ["Approve", "Deny", "Open"]
    assert "NODE_ENV=production npm start" in server.last().text


async def test_answered_before_plain_fallback_sends_nothing(
    desk: Desk, server: Telegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A question answered while checking the bot emits no stale plain-text fallback."""
    server.webhook = "https://example.com/bot"
    reached, go = asyncio.Event(), asyncio.Event()

    async def slow_url() -> str:
        reached.set()
        await go.wait()
        return server.url

    monkeypatch.setattr("tstd.notify.telegram.get_telegram_bot_url", slow_url)
    desk.says(desk.asks())
    await reached.wait()
    desk.answered()
    go.set()
    await asyncio.sleep(0.15)
    assert server.messages == {}


async def test_a_text_of_wide_letters_is_as_long_as_telegram_takes_it(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks("\U0001f680" * 5_000))  # two of Telegram's units each
    await shown(server)
    server.press("Open")
    await shown(server, 2)
    assert server.last().text.endswith("The rest is in TST Desk.")


# ── An answer ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(("label", "said"), [("Approve", "Approved"), ("Deny", "Denied")])
async def test_an_answer_counts_and_takes_the_buttons_away(
    desk: Desk, server: Telegram, label: str, said: str
) -> None:
    desk.says(desk.asks())
    await shown(server)
    server.press(label)
    await quiet(server)
    assert desk.took == [("c1", label == "Approve")]
    assert server.last().text == (
        f"Approve?\nnpm publish\n\nChat: Release 2.0\n\n{said} in Telegram."
    )
    assert [text for _, text in server.toasts] == [f"{said}."]
    assert len(server.messages) == 1


async def test_an_answer_belongs_to_the_call_it_stood_under(desk: Desk, server: Telegram) -> None:
    for number in range(3):
        desk.says(desk.asks(f"npm run step-{number}", call=f"c{number}"))
        await shown(server, number + 1)
    middle = next(n for n, message in server.messages.items() if "step-1" in message.text)
    server.press("Approve", middle)
    await eventually(lambda: not server.messages[middle].buttons)
    assert desk.took == [("c1", True)]
    others = [message for number, message in server.messages.items() if number != middle]
    assert all(message.labels == ["Approve", "Deny", "Open"] for message in others)
    assert server.standing == 1


async def test_answered_elsewhere_the_buttons_go_and_nobody_listens(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks())
    await shown(server)
    desk.answered()
    await quiet(server)
    assert server.last().text.endswith("\n\nApproved on the computer.")
    assert desk.took == []


async def test_nobody_listens_while_nothing_asks(desk: Desk, server: Telegram) -> None:
    await asyncio.sleep(0.2)
    assert server.calls == []
    desk.says(desk.asks())
    await shown(server)
    desk.answered()
    await quiet(server)
    # A later question is heard as well, also after a quiet week: Telegram counts anew then.
    server._number = 5
    desk.says(desk.asks(call="c2"))
    await shown(server, 2)
    server.press("Deny")
    await quiet(server)
    assert desk.took == [("c2", False)]


async def test_pressed_twice_the_first_one_counts(desk: Desk, server: Telegram) -> None:
    desk.gate.clear()
    desk.says(desk.asks())
    await shown(server)
    server.press("Approve")
    server.press("Approve")
    server.press("Deny")
    await eventually(lambda: len(server.toasts) == 3)
    assert sorted(text for _, text in server.toasts) == [
        "It counts as soon as the chat goes on.",
        "You answered this already.",
        "You answered this already.",
    ]
    assert server.last().labels == ["Approve", "Deny", "Open"] and desk.took == []
    desk.gate.set()
    await quiet(server)
    assert desk.took == [("c1", True)]
    assert server.last().text.endswith("\n\nApproved in Telegram.")


async def test_a_press_after_the_answer_says_that_it_did_nothing(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks())
    desk.says(desk.asks(call="c2"))  # so that somebody listens on
    await shown(server, 2)
    data = dict(server.messages[1].buttons)["Deny"]
    desk.answered()
    await eventually(lambda: not server.messages[1].buttons)
    for _ in range(2):  # the thumb was faster than the picture on the phone
        server.press("Deny", 1, data=data)
    await eventually(lambda: len(server.toasts) == 2)
    said = "\n\nApproved on the computer.\n\nThe press on Deny came late and did nothing."
    await eventually(lambda: server.messages[1].text.endswith(said))
    assert server.messages[1].buttons == [] and desk.took == []


async def test_an_answer_that_the_chat_did_not_take_says_why(desk: Desk, server: Telegram) -> None:
    desk.refuses = "Look at its new card."
    desk.says(desk.asks())
    await shown(server)
    server.press("Approve")
    await eventually(lambda: "did nothing" in server.last().text)
    assert server.last().text.endswith(
        "\n\nThe press on Approve did nothing. Look at its new card."
    )
    assert server.last().labels == ["Approve", "Deny", "Open"]
    desk.refuses = None
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)]


# ── Over a restart ────────────────────────────────────────────────────


async def test_a_question_that_goes_on_keeps_its_message(desk: Desk, server: Telegram) -> None:
    asked = desk.asks()
    desk.says(asked)
    await shown(server)
    await desk.again(asked)
    await shown(server)
    desk.says(asked)  # and the chat has come to it again
    await asyncio.sleep(0.2)
    assert len(server.messages) == 1
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)]


async def test_a_question_that_does_not_go_on_loses_its_buttons(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks())
    await shown(server)
    await desk.again()
    await quiet(server)
    assert server.last().text.endswith(f"\n\n{NOBODY_WAITS}")


@pytest.mark.parametrize("goes_on", [True, False])
async def test_an_old_press_after_a_restart_does_nothing(
    desk: Desk, server: Telegram, goes_on: bool
) -> None:
    asked = desk.asks()
    desk.says(asked)
    await shown(server)
    await desk.again(*[asked] * goes_on, away=lambda: server.press("Approve"))
    late = "The press on Approve came late and did nothing."
    await eventually(lambda: late in server.last().text)
    assert desk.took == [] and [text for _, text in server.toasts] == [late]
    if not goes_on:
        await quiet(server)
        assert server.last().text.endswith(f"{NOBODY_WAITS}\n\n{late}")
        return
    assert server.last().text.endswith(f"{late} Press again.")
    server.press("Approve")
    await quiet(server)
    assert desk.took == [("c1", True)]
    assert server.last().text.endswith("Release 2.0\n\nApproved in Telegram.")


async def test_a_press_that_counted_is_not_told_as_late_after_a_restart(
    desk: Desk, server: Telegram
) -> None:
    desk.says(desk.asks())
    await shown(server)
    server.press("Approve")
    await eventually(lambda: bool(desk.took))
    # Quit in that moment: Telegram may never have heard that the press was read.
    await desk.again(desk.asks("npm test", call="c2"))
    await shown(server, 2)
    await eventually(lambda: not server.messages[1].buttons)
    await asyncio.sleep(0.2)
    assert server.messages[1].text.endswith("Release 2.0\n\nApproved in Telegram.")
