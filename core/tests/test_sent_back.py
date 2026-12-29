"""Words after a call that came back for want of a goal (TD-5524).

A scheduled job whose model asked "Does that sound right?" ended as fine with
nothing done, and so did a nightly backup that was one command. In a chat nobody
was told that the page the model spoke of was never written. The turns run on
the real agent loop, against the scripted provider and the real shell.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, named, say, shell, write
from tstd.app_goal import APP_CHECK
from tstd.goal_steps import GATE_CODE
from tstd.mock import Script
from tstd.protocol import AssistantDelta, RunPermissions, ToolResult, TurnComplete
from tstd.sent_back import asks_the_person, only_checks
from tstd.todo_loop import TurnTodoLoop

pytestmark = pytest.mark.goal_gate
posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

SITE = "Make a one-page site for the chess club, with the club's name on top."
PAGE = "site/index.html"
CLAIMS = "I've created the site. Want me to add a page for the tournaments?"
ASKS = "Before I write it: which style do you want, classic or colourful?"
BACKUP = "Make a backup of the folder notes, notes.tar.gz."
TAR = "tar czf notes.tar.gz notes"
NOW = "I'll make the backup of notes now."
NOTHING = "Nothing was changed: 1 change was sent back because no goal was written"


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[Chat]:
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "a.md").write_text("a\n")
    chat = Chat(tmp_path)
    yield chat
    await chat.close()


def _page(content: str = "<h1>Chess</h1>") -> Script:
    return write(content, PAGE)


def _offered(chat: Chat) -> list[str]:
    names = [{t.function.name for t in c.tools or [] if t.function} for c in chat.mock.calls]
    return ["list" if offered == {"task_list"} else "all" for offered in names]


def _refused(chat: Chat) -> int:
    events = chat.session.event_log.all_events
    return sum(isinstance(e, ToolResult) and e.error_code == GATE_CODE for e in events)


def _shown(chat: Chat, text: str) -> int:
    events = chat.session.event_log.all_events
    return "".join(e.delta for e in events if isinstance(e, AssistantDelta)).count(text)


# ── Nobody can answer ────────────────────────────────────────────────────

UNATTENDED = [
    pytest.param("scheduled", id="scheduled"),
    pytest.param("deny", id="deny-and-continue"),
]


async def _alone(chat: Chat, how: str, message: str, *script: Script) -> TurnComplete:
    if how == "scheduled":
        chat.session.scheduled_run = True
        return await chat.send(message, *script)
    rules = RunPermissions(on_ask="deny_and_continue", skip_all=True)
    return await chat.send(message, *script, run_permissions=rules)


@pytest.mark.parametrize("how", UNATTENDED)
@pytest.mark.parametrize("words", [CLAIMS, ASKS, "I'll write the page now."])
async def test_words_never_end_a_run_nobody_can_answer(chat: Chat, how: str, words: str) -> None:
    script = [_page(), say(words), say(words), _page(), say("Done.")]
    ended = await _alone(chat, how, SITE, *script)
    assert (chat.root / PAGE).read_text() == "<h1>Chess</h1>"
    assert _offered(chat)[:4] == ["all", "all", "list", "all"]
    assert ended.outcome is not None
    assert ended.not_run is None


@posix
@pytest.mark.parametrize("how", UNATTENDED)
@pytest.mark.parametrize("refusals", [1, 2])
async def test_a_job_that_is_one_command_is_done(chat: Chat, how: str, refusals: int) -> None:
    script = [*[shell(TAR)] * refusals, *[say(NOW)] * (3 - refusals), shell(TAR), say("Done.")]
    ended = await _alone(chat, how, f"Every night: {BACKUP}", *script)
    assert (chat.root / "notes.tar.gz").exists()
    assert ended.not_run is None


@posix
async def test_a_job_that_is_one_check_is_done_too(chat: Chat) -> None:
    """In a chat words may follow a check that came back; here nobody reads them."""
    (chat.root / "test_notes.sh").write_text("echo ran > ran.txt\n")
    check = shell("sh test_notes.sh")
    script = [check, say("I'll run them."), say("I'll run them."), check, say("They pass.")]
    await _alone(chat, "scheduled", "Every morning run test_notes.sh for me.", *script)
    assert (chat.root / "ran.txt").exists()


# ── A command, in a chat ─────────────────────────────────────────────────


async def test_words_after_a_command_are_sent_back_once(chat: Chat) -> None:
    ended = await chat.send(BACKUP, shell(TAR), say(NOW), say("The backup is made."), say("No."))
    # Two calls of its own, then the four questions it answered with words alone.
    assert _offered(chat) == ["all"] * 6
    told = f"[TST Desk] Not run, because no goal is written: {TAR}. If the user's message asks"
    assert chat.said().count(told) == 1
    assert "If your answer stands without it, say so in one line." in chat.said()
    # The next words end it, once they were compared with the message.
    assert sum("came back unrun and was not made" in note for note in chat.asked()) == 1
    assert (ended.outcome, named(ended)) == ("unchecked", [("left", "notes.tar.gz")])
    assert ended.not_run == f"Not run: {TAR}"


@posix
async def test_the_model_that_meant_it_writes_its_goal(chat: Chat) -> None:
    step = "Make the backup"
    work = [listed((step, "pending"), goal=GOAL), shell(TAR), shell("tar tzf notes.tar.gz")]
    done = [listed((step, "done")), say("Yes: the note is in it.")]
    ended = await chat.send(BACKUP, shell(TAR), say(NOW), *work, *done)
    assert (chat.root / "notes.tar.gz").exists()
    assert ended.not_run is None


async def test_a_question_whose_look_came_back_costs_one_more_call(chat: Chat) -> None:
    look = shell("nc -z localhost 25")
    closed = say("The mail port is closed.")
    ended = await chat.send("Is the mail port open on this computer?", look, *[closed] * 6)
    assert len(chat.mock.calls) == 3
    assert (ended.outcome, ended.not_run) == (None, "Not run: nc -z localhost 25")
    assert chat.goals() == []


SOON = "I'll look now."
LOOK = "nc -z localhost 25"


@pytest.mark.parametrize(
    ("script", "calls"),
    [
        ([shell(LOOK), say(SOON), say(SOON)], 3),
        ([say(SOON), shell(LOOK), say(SOON)], 3),
        ([say(SOON), say(SOON)], 2),
        ([shell(LOOK), say(SOON), shell(LOOK), say(SOON)], 4),
    ],
    ids=["the command first", "the words first", "words alone", "the command twice"],
)
async def test_words_without_work_are_asked_about_once(
    chat: Chat, script: list[Script], calls: int
) -> None:
    """Words that only promise, and words after a command that came back, are one question."""
    ended = await chat.send("Is the mail port open?", *script, *[say("It is closed.")] * 2)
    assert (chat.kinds(), len(chat.mock.calls)) == (["promise_asked"], calls)
    assert ended.outcome is None
    assert ended.not_run == (f"Not run: {LOOK}" if calls > 2 else None)


@pytest.mark.parametrize("line", ["npm test", "cd app && npm run lint 2>&1 | tail -5"])
async def test_words_end_the_turn_when_only_checks_came_back(chat: Chat, line: str) -> None:
    ended = await chat.send("Why does it fail?", shell(line), say("The total is off."), say("No."))
    assert len(chat.mock.calls) == 2
    assert (ended.outcome, ended.not_run) == (None, f"Not run: {line}")


# ── A change to a file, in a chat ────────────────────────────────────────

QUESTIONS = {
    "last": "I can do it in black and white or in colour. Which do you want?",
    "bold": "**Which style do you want?**",
    "numbers": "Which style do you want?\n\n1. Classic, black and white\n2. With the club's logo",
    "bullets": "**Which style?**\n\n- **Classic**: black and white.\n- **Colourful**: the logo.",
    "wrapped": "Which style?\n\n* Classic\n  Black and white. No pictures.\n* Colourful",
    "letters": "Which style do you want?\na) Classic\nb) Colourful",
    "and a sentence": "One page or several? Just reply with a number and I'll start.",
    "both": "Which style?\n\n1. Classic\n2. Colourful\n\nJust reply with a number.",
    "spanish": "¿Qué estilo prefieres?\n\n- Clásico\n- Con colores",
    "spanish, a sentence": "¿Una página o varias? Dime un número y empiezo.",
    "about code": "Should the page use `<h1>` or `<h2>`?",
    "with code after it": "Is this the style you want?\n\n```css\nh1 { color: red; }\n```",
    "wide": "\u8272\u306f\uff1f",
    "after code left open": "```js\nconst dark = page?.dark\n\nShould I change it?",
    "after a loose backtick": "It is `dark ? 1 : 0 today.\n\nChange it? It is in `page.js`.",
    "examples": "Which style do you want? It can have the club's logo, i.e. be in colour.",
    # TD-5580: the same without its mark.
    "tell me": "I looked at the folder. Please tell me which color you want.",
    "let me know": "Let me know whether the name goes on top. Then I'll write the page.",
    "options": "Please choose one:\n\n- classic\n- colourful",
    "need to know": "Before I write it, I need to know the club's full name.",
    "in Spanish": "Dime qu\u00e9 color quieres.",
    # TD-5605: it waits for the yes, whatever it says it does then.
    "ready, and a yes": "It replaces your page. Ready? I start as soon as you say yes.",
    "ok, and a yes": "It replaces your page. OK? I build it once you confirm.",
    "listo, y un s\u00ed": "\u00bfListo? Empiezo en cuanto me digas que s\u00ed.",
    "a choice for the page": "Choose a picture to put at the top of the page.",
    "a choice from above": "Please pick a style from the menu above.",
    "avisame": "Av\u00edsame si sigo con el pie.",
}


@pytest.mark.parametrize("words", QUESTIONS.values(), ids=list(QUESTIONS))
async def test_a_question_to_the_person_is_shown_once(chat: Chat, words: str) -> None:
    ended = await chat.send(SITE, _page(), say(words), *[say("No answer.")] * 3)
    assert _shown(chat, words) == 1
    assert len(chat.mock.calls) == 2
    assert not (chat.root / PAGE).exists()
    assert (ended.outcome, ended.not_run) == (None, NOTHING)


@pytest.mark.parametrize(
    "words",
    [
        "The page is written.",
        "Should it be blue? I think so. I'll write it now.",
        "What does it need? A name.\n\nI'll write the page now.",
        "I looked at https://example.com/?page=2 and took its colours.",
        "I'll change `site?.name` to `site.name`.",
        "It becomes `dark ? black : white` in the page.",
        "```js\ndark ? black : white\n```\nThat goes into the page.",
        # It goes on by itself (TD-5580).
        "Ready? Then I go on.",
        "The folder is there. All set? Let's go!",
        "\u00bfListo? Empiezo con la p\u00e1gina.",
        "The page is written. Let me know what you think.",
        "Tell me if you need anything else.",
        "",
        # How to use the page, or how it works (TD-5605).
        "The page is ready. Choose a plan in the menu to try it.",
        "The page is ready. Pick a colour at the top and the whole page follows.",
        "Select one row, then press Enter.",
        "The page is ready. The menu lets people specify how many rows to show.",
        "You can specify how long it waits in config.yaml.",
        "I ran the tests to confirm which one failed.",
        "The log will tell me which request failed.",
        "The page is done. Let me know which other pages need the same change.",
        "La p\u00e1gina est\u00e1 lista. Elige un plan en el men\u00fa para probarlo.",
        "Elige tu idioma arriba.",
        "La p\u00e1gina est\u00e1 lista. Av\u00edsame si algo falla.",
        "La p\u00e1gina est\u00e1 lista. Dime si quieres otro color.",
    ],
)
def test_what_is_no_question(words: str) -> None:
    assert not asks_the_person(words)


async def test_the_ending_counts_each_change_once(chat: Chat) -> None:
    script = [write("1", "a.html"), write("2", "a.html"), say("Is that right?")]
    assert (await chat.send(SITE, *script)).not_run == NOTHING
    script = [write("1", "a.html"), write("2", "b.html"), say("Is that right?")]
    ended = await chat.send("What about it, then, in two pages?", *script)
    assert ended.not_run is None  # it was not turned away a second time
    assert (chat.root / "b.html").exists()


@pytest.mark.parametrize(
    "words",
    ["Which color? Then I'll write it.", "Ready?", "Shall we? Then I go on.", "Is that okay?"],
)
def test_what_is_still_a_question(words: str) -> None:
    assert asks_the_person(words)


@pytest.mark.parametrize(
    ("tool", "status", "said"),
    [
        ("desktop_click", "success", "Nothing was changed in the files: "),
        ("browser_type", "success", "Nothing was changed in the files: "),
        ("desktop_screenshot", "success", "Nothing was changed: "),
        ("desktop_click", "error", "Nothing was changed: "),
    ],
)
async def test_the_ending_does_not_deny_a_click(
    chat: Chat, tool: str, status: str, said: str
) -> None:
    """It clicked in a program, so something may well have changed there (TD-5580)."""
    after = TurnTodoLoop.after_batch

    async def clicked(loop: TurnTodoLoop, messages: Any, calls: Any, results: Any) -> None:
        """The look at the folder stands for a click: no test has a screen."""
        calls = [(tool if name == "fs_list" else name, a) for name, a in calls]
        results = [replace(r, status=status) if r.name == "fs_list" else r for r in results]
        await after(loop, messages, calls, results)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(TurnTodoLoop, "after_batch", clicked)
        script = [call("fs_list", path="."), _page(), say("Is that right?")]
        ended = await chat.send(SITE, *script)
    assert ended.not_run == f"{said}1 change was sent back because no goal was written"


async def test_changes_and_commands_are_both_named(chat: Chat) -> None:
    script = [_page(), shell(TAR), say("Is that right?")]
    ended = await chat.send(SITE, *script)
    assert ended.not_run == f"{NOTHING}. Not run: {TAR}"


async def test_a_goal_nobody_could_write_is_named_by_the_outcome(chat: Chat) -> None:
    ended = await chat.send("continue", _page(), *[say("On it.")] * 6)
    assert (ended.outcome, ended.not_run) == ("needs_you", None)


# ── The message after it ─────────────────────────────────────────────────


@pytest.mark.parametrize("answer", ["Yes", "Yes, go ahead", "yes!!", "Sí"])
async def test_a_yes_gets_the_page(chat: Chat, answer: str) -> None:
    assert (await chat.send(SITE, _page(), say(CLAIMS))).not_run == NOTHING
    ended = await chat.send(answer, _page(), say(CLAIMS), say(CLAIMS))
    assert (chat.root / PAGE).exists()
    assert _refused(chat) == 1  # the one of the turn before
    assert chat.goals() == [(f"{SITE} {answer}", True)]
    assert chat.session.work_goal is not None and chat.session.work_goal.check == APP_CHECK
    assert (ended.outcome, ended.not_run) == ("unchecked", None)


async def test_a_goal_the_model_writes_then_is_kept(chat: Chat) -> None:
    await chat.send(SITE, _page(), say(CLAIMS))
    await chat.send("Yes", listed(("Write it", "done"), goal=GOAL), _page(), say("Done."))
    assert chat.goals() == [(GOAL["request"], False)]


async def test_a_read_needs_no_goal(chat: Chat) -> None:
    await chat.send(SITE, _page(), say(CLAIMS))
    ended = await chat.send("What is in the notes?", call("fs_read", path="notes/a.md"), say("a"))
    assert (chat.goals(), ended.not_run) == ([], None)


async def test_it_holds_for_one_message(chat: Chat) -> None:
    await chat.send(SITE, _page(), say(CLAIMS))
    await chat.send("What is the club called?", say("Chess."))
    await chat.send("Then make the page, please.", _page(), say("Is that right?"))
    assert not (chat.root / PAGE).exists()
    assert _refused(chat) == 2


async def test_it_survives_a_restart(chat: Chat) -> None:
    await chat.send(SITE, _page(), say(CLAIMS))
    await chat.restart()
    await chat.send("Yes", _page(), say("Done."))
    assert (chat.root / PAGE).exists()


async def test_an_edited_message_follows_the_turn_before_it(chat: Chat) -> None:
    await chat.send(SITE, _page(), say(CLAIMS))
    await chat.send("What is the club called?", say("Chess."))
    await chat.edit(1, "Yes", _page(), say("Done."))
    assert (chat.root / PAGE).exists()
    # The first message again: nothing was turned away before it.
    (chat.root / PAGE).unlink()
    await chat.edit(0, SITE, _page(), say("Is that right?"))
    assert not (chat.root / PAGE).exists()


# ── What is plainly a check ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "npm test",
        "npm run build && npm test",
        "cd app && pytest -q",
        "pytest -q 2>&1 | tail -20",
        "npm test; echo $?",
        "set -e; npm run lint; npm run typecheck",
        "npm test || exit 1",
        "npm test > test.log 2>&1; tail -20 test.log",
        "sh -c 'npm test'",
    ],
)
def test_a_line_that_only_checks(command: str) -> None:
    assert only_checks(command)


@pytest.mark.parametrize(
    "command",
    [
        "tar czf notes.tar.gz notes",
        "python3 make_report.py",
        "mkdir -p site",
        "npm install && npm test",
        "cp .env.example .env && npm test",
        "npm test && git commit -am done",
        "curl -s localhost/health",
        "echo 'unclosed",
        "",
    ],
)
def test_a_line_that_does_more(command: str) -> None:
    assert not only_checks(command)
