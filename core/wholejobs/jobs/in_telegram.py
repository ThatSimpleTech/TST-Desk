"""Somebody with an iPhone: Approve, Deny and Open under an alert in Telegram."""

import json
from collections.abc import Callable

from wholejobs import Job, Window, box, call, ending, equal, holds, job, leaks, say, todo
from wholejobs.telegram import TOKEN, Telegram

STEP = "Copy the plan"
CHECK = "diff plan.txt first.txt"
BUTTONS = ["Approve", "Deny", "Open"]


async def _set_up(j: Job, window: Window, telegram: Telegram) -> None:
    """As the guide says it: the bot's address in the key store, and the channel switched on."""
    name = "service com.thatsimpletech.tstdesk account tst-telegram-bot"
    box.KEYS.write_text(json.dumps({**j.keys(), name: telegram.url}))
    for key, value in (("host", "127.0.0.1"), ("enabled", True)):
        shown = await window.ask("get_config_editor", "config_editor")
        path = ["notify", "telegram", key]
        await window.ask(
            "set_config_value", "config_editor", path=path, value=value, version=shown["version"]
        )


async def _answers(window: Window) -> list[tuple[str, str]]:
    """Who answered a question and how, as the audit page shows it."""
    filters = {"kinds": ["approval"]}
    rows = (await window.ask("get_audit_rows", "audit_rows", filters=filters))["rows"]
    return sorted((row["approver_kind"], row["approval_outcome"]) for row in rows)


def _open(telegram: Telegram) -> int:
    """The message with buttons, or 0."""
    return next((number for number, shown in telegram.messages.items() if shown.buttons), 0)


def _asked(telegram: Telegram) -> int:
    return sum(shown.text.startswith("Approve?") for shown in telegram.messages.values())


@job(
    "A yes in Telegram runs the command. A press from while TST Desk was off does nothing and says "
    "so, and the next one counts."
)
async def answered_in_telegram(j: Job) -> None:
    j.put("plan.txt", "a plan\n")
    j.model.will(
        todo((STEP, "in_progress"), goal="A copy of the plan"),
        call("shell", command="cp plan.txt first.txt"),
        call("shell", command=CHECK, asked="exit code: 0"),
        *ending(STEP, CHECK, "Copied."),
        call("shell", command=CHECK),
        say("Then I don't look again.", asked="Denied by user"),
    )
    telegram = Telegram()
    await telegram.start()
    window = await j.open_chat()

    async def until(is_so: Callable[[], object], what: str) -> None:
        await window.until(lambda: is_so() or None, what)

    try:
        await _set_up(j, window, telegram)
        await window.write("Copy the plan.")
        await until(lambda: telegram.standing == 1, "the message in Telegram")
        asked = telegram.last()
        equal(asked.labels, BUTTONS, "the buttons")
        holds(asked.text, "cp plan.txt first.txt", "the message")
        equal(sorted(j.files()), ["plan.txt"], "the files before the person said yes")
        telegram.press("Approve", _open(telegram))
        # Its check of the copy asks for leave as well.
        await until(lambda: _asked(telegram) == 2 and _open(telegram), "the second question")
        telegram.press("Approve", _open(telegram))
        await window.end()
        equal(j.read("first.txt"), "a plan\n", "the copy")
        await until(lambda: not _open(telegram), "the end of the buttons")
        equal(asked.text.splitlines()[-1], "Approved in Telegram.", "how the message ends")

        # The computer goes off with a question open. The person presses, and nobody hears it.
        await window.write("Look again.")
        await until(lambda: _open(telegram) and telegram.standing == 1, "the message for that")
        asked = telegram.messages[number := _open(telegram)]
        await j.engine.end()
        await window.leave()
        equal(asked.labels, BUTTONS, "the buttons while the computer is off")
        telegram.press("Approve", number)
        await j.engine.start()
        await window.connect()
        await window.greet()
        await window.show(window.chat)
        await until(lambda: "came late" in asked.text, "what the message says of the old press")
        late = "The press on Approve came late and did nothing. Press again."
        equal(asked.text.splitlines()[-1], late, "what it says")
        equal(len(await _answers(window)), 2, "how many answers count after the old press")
        equal(asked.labels, BUTTONS, "the buttons after it")
        telegram.press("Deny", number)
        await until(lambda: not asked.buttons, "the end of the buttons")
        equal(asked.text.splitlines()[-1], "Denied in Telegram.", "how that message ends")
        await window.end()

        told = await _answers(window)
        said = [("telegram", "approved")] * 2 + [("telegram", "denied")]
        equal(told, said, "what the audit log says")
        equal(leaks.kept(TOKEN), [], "the files with the bot's key")
        equal(leaks.shown(j, TOKEN), [], "the messages to the window with the bot's key")
    finally:
        await telegram.stop()
