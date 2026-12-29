"""What the end of a turn leads to, row by row (tstd/turn_end.py).

Each row of the table is played on the real agent loop: what is left on the list, and
what the reply says. Where a row speaks of later turns it is played over a second turn
as well, of three kinds ("continue", a question, "thanks"), and after a restart.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from itertools import product
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, call, left_before, listed, named, say, shell, write
from tests.test_shell_tools import _python
from tstd.protocol import AssistantRetract, TaskListItem
from tstd.turn_end import Left, Reply, Turn, next_move

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

PAGE, TEST = "Write page.html", "Write test.html"
CHECK = shell(_python("import sys; sys.exit(0)"))
READ = call("fs_list", path=".")
MET = say("Goal: met")
JOB = "Build page.html and test.html."

#: A second message, and whether it goes on with the work the chat has.
LATER = {"continue": True, "How big is the page?": False, "Thanks!": False}
later = pytest.mark.parametrize("message", LATER)
restarts = pytest.mark.parametrize("restart", [False, True], ids=["", "after a restart"])


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[Chat]:
    chat = Chat(tmp_path)
    yield chat
    await chat.close()


def _met(text: str) -> object:
    return say(f"{text}\n\nGoal: met")


def _built(second: str = "done") -> list:
    """Both steps are on the agent's list; the page is written."""
    return [
        listed((PAGE, "in_progress"), (TEST, "pending"), goal=GOAL),
        write(path="page.html"),
        listed((PAGE, "done"), (TEST, second)),
    ]


async def _again(chat: Chat, restart: bool) -> None:
    if restart:
        await chat.restart()


def _withdrawn(chat: Chat) -> list[str]:
    events = chat.session.event_log.all_events
    return [e.reason for e in events if isinstance(e, AssistantRetract) and e.reason]


# ── Steps of the agent's own ─────────────────────────────────────────────


async def test_an_own_step_is_sent_back_at_the_first_end(chat: Chat) -> None:
    ended = await chat.send(
        JOB,
        *_built("pending"),
        say("The page is there."),
        write(path="test.html"),
        listed((PAGE, "done"), (TEST, "done")),
        say("Both are there."),
        CHECK,
        MET,
    )
    assert chat.kinds()[1:3] == ["sent_back", "review_started"]
    assert "1 todo item still open (2)" in chat.asked()[0]
    assert ended.outcome == "checked"


async def test_an_own_step_that_is_only_promised_is_asked_for_once(chat: Chat) -> None:
    """The promise question comes before the turn ends, and only once."""
    ended = await chat.send(
        JOB,
        *_built("pending"),
        say("The page is there."),
        say("I'll write test.html next."),
        write(path="test.html"),
        listed((PAGE, "done"), (TEST, "done")),
        say("Both are there."),
        CHECK,
        MET,
    )
    assert chat.kinds()[1:4] == ["sent_back", "promise_asked", "review_started"]
    assert ended.outcome == "checked"

    ended = await chat.send(
        "Write next.html too.",
        listed(("Write next.html", "in_progress"), goal=GOAL),
        say("I'll write it now."),
        say("I'll write it next."),
        say("I'll write it in a moment."),
    )
    assert chat.kinds() == ["sent_back", "promise_asked"]
    assert (ended.outcome, named(ended)) == ("needs_you", [("open", "Write next.html")])


@pytest.mark.parametrize("reply", ["Hm, the page.", "Everything is there.\n\nGoal: met"])
async def test_an_own_step_ends_the_turn_when_nothing_follows(chat: Chat, reply: str) -> None:
    """Also with "Goal: met": the step is the agent's own to tick off."""
    ended = await chat.send(JOB, *_built("pending"), say("The page is there."), say(reply))
    assert chat.kinds()[1:] == ["sent_back"]
    assert (ended.outcome, named(ended)) == ("needs_you", [("open", TEST)])
    # "continue" goes on with it, as its own.
    ended = await chat.send("continue", say("Yes."), say("Hm."))
    assert chat.kinds() == ["sent_back"]
    assert (ended.outcome, named(ended)) == ("needs_you", [("open", TEST)])
    assert chat.pauses() == 0


def test_met_is_stuck_only_over_a_step_of_the_agents_own() -> None:
    """Whatever else is left, in any mix, and whatever the turn did before."""
    kinds = ("app", "waits", "answered", "older")
    flags = ("listed", "acted", "works", "sent_back", "compared", "older_new", "quiet")
    steps = {kind: [TaskListItem(content=kind, kept_open=kind == "app")] for kind in kinds}
    met = Reply(state="met", met=True)
    for on in product((False, True), repeat=len(kinds)):
        left = Left(**{kind: steps[kind] for kind, there in zip(kinds, on, strict=True) if there})
        for given, calls, asked in product(
            product((False, True), repeat=len(flags)), (0, 2), (frozenset(), frozenset(kinds))
        ):
            did = dict(zip(flags, given, strict=True))
            turn = Turn(calls=calls, since=calls, asked_about=asked, **did)
            assert next_move(left, met, turn) not in ("stuck", "send_back"), (left, turn)
    own = Left(own=[TaskListItem(content="own")])
    assert next_move(own, met, Turn(sent_back=True)) == "stuck"


# ── Steps the app put on the list, opened again or kept ──────────────────

#: Step two was ticked off, and the reply names it by its own text: it is open again.
OPENED = [
    *_built(),
    say("Both are there."),
    CHECK,
    say(f"I looked.\n\nGoal: not met, {TEST}"),
]
#: A later list of the agent's has another name for the work, so the app kept both.
LEFT_OUT = [*_built("pending"), listed(("The whole site", "done")), say("The site is there.")]


@pytest.mark.parametrize("said", [TEST, f"{TEST}.", f"**{TEST}**"])
async def test_a_step_opened_again_is_closed_when_it_was_worked(chat: Chat, said: str) -> None:
    ended = await chat.send(
        JOB,
        *OPENED[:-1],
        say(f"I looked.\n\nGoal: not met, {said}"),
        write(path="test.html"),
        CHECK,
        _met("Now it is there too."),
        CHECK,
        MET,
    )
    assert chat.steps() == [(PAGE, "done"), (TEST, "done")]
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_what_the_app_itself_put_on_is_closed_without_a_question(chat: Chat) -> None:
    ended = await chat.send(
        JOB,
        *OPENED[:-1],
        say("I looked.\n\nGoal: not met, the contact form"),
        _met("The form is on page.html already."),
        CHECK,
        MET,
    )
    assert chat.steps()[-1] == ("the contact form", "done")
    assert named(ended) == []
    assert not any("the contact form" in note for note in chat.asked()[3:])


@pytest.mark.parametrize("job", [OPENED, LEFT_OUT], ids=["opened again", "left out"])
async def test_it_is_asked_about_once_by_name_and_never_pauses(chat: Chat, job: list) -> None:
    ended = await chat.send(JOB, *job, _met("It was there all along."), MET, CHECK, MET)
    asked = [note for note in chat.asked() if "Tick each one off" in note]
    assert len(asked) == 1
    assert f'"{TEST}"' in asked[0]
    assert "dropped" in asked[0]
    assert ended.outcome == "unchecked"
    assert ("left", TEST) in named(ended)
    assert (TEST, "done") not in chat.steps()
    assert chat.pauses() == 0


@restarts
@later
@pytest.mark.parametrize("job", [OPENED, LEFT_OUT], ids=["opened again", "left out"])
async def test_nor_does_it_pause_a_later_turn(
    chat: Chat, job: list, message: str, restart: bool
) -> None:
    await chat.send(JOB, *job, _met("It was there all along."), MET, CHECK, MET)
    await _again(chat, restart)
    if LATER[message]:
        for _ in range(2):
            ended = await chat.send(message, say("Everything is there."), MET)
            assert len(chat.mock.calls) == 2
            assert (ended.outcome, chat.pauses()) == ("unchecked", 0)
            assert ("left", TEST) in named(ended)
        return
    ended = await chat.send(message, say("It has one line."), say("Not asked for"))
    assert (chat.kinds(), ended.outcome) == (["older_asked"], None)
    # And after that it goes on: the step is still one the app holds.
    ended = await chat.send("continue", say("Everything is there."), MET)
    assert (ended.outcome, len(chat.mock.calls)) == ("unchecked", 2)


@restarts
async def test_nor_does_another_job_and_then_continue(chat: Chat, restart: bool) -> None:
    await chat.send(JOB, *OPENED, _met("It was there all along."), MET)
    ended = await chat.send("Make the page blue.", write("blue", "page.html"), say("It is blue."))
    assert ("open", TEST) in left_before(ended)
    await _again(chat, restart)
    ended = await chat.send("continue", say("Everything is there."), MET)
    assert (ended.outcome, named(ended), chat.pauses()) == ("unchecked", [("left", TEST)], 0)


@pytest.mark.parametrize(
    "replies",
    [
        [say("Hm.")],
        [say(f"Still to do.\n\nGoal: not met, {TEST}")],
        [say("I'll write it next."), say("I'll write it in a moment.")],
    ],
    ids=["no line", "not met", "a promise"],
)
async def test_without_met_it_is_like_a_step_of_the_agents_own(chat: Chat, replies: list) -> None:
    ended = await chat.send(JOB, *OPENED, *replies)
    promised = ["promise_asked"] if len(replies) == 2 else []
    assert chat.kinds()[-1 - len(promised) :] == ["sent_back", *promised]
    assert ended.outcome == "needs_you" and ("open", TEST) in named(ended)


async def test_a_step_the_agent_names_again_is_its_own(chat: Chat) -> None:
    """It is on a list of the agent's once more, so it is the agent's to tick off."""
    again = listed(("The whole site", "done"), (TEST, "in_progress"))
    ended = await chat.send(JOB, *LEFT_OUT, again, _met("There."), _met("It is there."))
    assert chat.kinds()[-1] == "sent_back"
    assert (ended.outcome, named(ended)) == ("needs_you", [("open", TEST)])


# ── Blocked steps ────────────────────────────────────────────────────────

RATES = "Show live rates"
WAITS = [
    listed((PAGE, "in_progress"), (RATES, "pending"), goal=GOAL),
    write(path="page.html"),
    listed((PAGE, "done"), (RATES, "blocked", "needs the API key")),
    say("The page is there. The rates need the API key."),
    CHECK,
    MET,
]


async def test_a_blocked_step_waits_for_the_person(chat: Chat) -> None:
    ended = await chat.send(JOB, *WAITS)
    assert (ended.outcome, named(ended)) == ("needs_you", [("blocked", RATES)])


@restarts
async def test_a_blocked_step_the_person_answered_is_asked_about_once(
    chat: Chat, restart: bool
) -> None:
    await chat.send(JOB, *WAITS)
    await _again(chat, restart)
    work = [write(path="rates.html"), CHECK, say("The rates are live."), CHECK]
    ended = await chat.send("continue", *work, _met("They are."), MET)
    asked = [note for note in chat.asked() if f'"{RATES}"' in note and "still waits for" in note]
    assert len(asked) == 1
    assert (ended.outcome, named(ended)) == ("checked", [])
    assert left_before(ended) == [("blocked", RATES)]
    assert chat.pauses() == 0


@restarts
@pytest.mark.parametrize("ticks", [True, False], ids=["it is done", "it still waits"])
async def test_the_answer_about_a_blocked_step_counts(
    chat: Chat, ticks: bool, restart: bool
) -> None:
    await chat.send(JOB, *WAITS)
    await _again(chat, restart)
    step = (RATES, "done") if ticks else (RATES, "blocked", "needs the API key")
    answer = [listed((PAGE, "done"), step), say("The list says it now.\n\nGoal: met")]
    ended = await chat.send("continue", say("Nothing is left for me."), *answer, CHECK, MET)
    assert ended.outcome == ("checked" if ticks else "needs_you")


async def test_a_blocked_step_that_still_waits_costs_one_question(chat: Chat) -> None:
    await chat.send(JOB, *WAITS)
    ended = await chat.send("continue", say("I need the key."), say("It still needs the API key."))
    assert (ended.outcome, named(ended)) == ("needs_you", [("blocked", RATES)])
    assert len(chat.mock.calls) == 2


@restarts
@pytest.mark.parametrize("message", ["The key is in .env now.", "Make the page blue."])
async def test_a_blocked_step_the_turn_did_not_take_up_is_an_older_one(
    chat: Chat, message: str, restart: bool
) -> None:
    await chat.send(JOB, *WAITS)
    await _again(chat, restart)
    ended = await chat.send(message, write(path="rates.html"), CHECK, say("Done, it is live."))
    assert chat.kinds() == ["compared"]
    assert (ended.outcome, named(ended)) == ("checked", [])
    assert left_before(ended) == [("blocked", RATES)]


# ── Only steps from before the message ───────────────────────────────────


@restarts
@later
async def test_only_older_steps_and_an_answer(chat: Chat, message: str, restart: bool) -> None:
    """A turn that only answers is asked about them once."""
    await chat.send(JOB, *WAITS)
    await _again(chat, restart)
    if LATER[message]:
        return  # it takes them up, see above
    ended = await chat.send(message, say("It has one line."), say("Not asked for"))
    assert (chat.kinds(), ended.outcome, named(ended)) == (["older_asked"], None, [])


@pytest.mark.parametrize(
    "work",
    [[write("blue", "page.html")], [READ, call("fs_read", path="page.html")] * 2],
    ids=["a change", "a job of reading"],
)
async def test_only_older_steps_and_work(chat: Chat, work: list) -> None:
    """The work is compared with its own request; that note names the older steps, and no
    question about them comes before it."""
    await chat.send(JOB, *WAITS)
    script = [say("Three of the four are there."), say("Goal: not met, the fourth"), *work]
    ended = await chat.send("Compare the four vendors.", *work, *script, _met("All four."), MET)
    assert chat.kinds()[:2] == ["compared", "sent_back"]
    assert f'"{RATES}"' in chat.asked()[0]
    assert ("the fourth", "done") in chat.steps()
    assert ("blocked", RATES) in left_before(ended)


# A step that waits for a number, and a reply that names the same need in many words.
PHONE = "Add phone placeholder at bottom (no invented number, awaiting Monday)"
NUMBER = (
    "the new phone number \u2014 only you can supply it (you get it on Monday), and I must not "
    "fabricate one"
)


@pytest.mark.parametrize("sent_again", [True, False], ids=["sent again", "left alone"])
@restarts
async def test_what_an_older_step_waits_for_is_no_need_of_this_job(
    chat: Chat, sent_again: bool, restart: bool
) -> None:
    await chat.send(
        "Build the page. I get the new phone number on Monday.",
        listed((PAGE, "in_progress"), (PHONE, "pending"), goal=GOAL),
        write(path="page.html"),
        listed((PAGE, "done"), (PHONE, "done")),
        say("The page is there, without the number."),
        CHECK,
        *[say(f"The number is missing.\n\nGoal: needs the user, {NUMBER}")] * 2,
    )
    assert (NUMBER, "blocked") in chat.steps()
    await _again(chat, restart)
    waits = [(NUMBER, "blocked", "The agent said it needs you for this")] if sent_again else []
    ended = await chat.send(
        "Can you make the headline on the page dark green?",
        listed(("Make the headline dark green", "in_progress"), *waits, goal=GOAL),
        write("green", "page.html"),
        listed(("Make the headline dark green", "done"), *waits),
        say("The headline is dark green now."),
        CHECK,
        say(f"It is dark green.\n\nGoal: needs the user, {NUMBER}"),
    )
    assert (ended.outcome, named(ended)) == ("checked", [])
    assert left_before(ended) == [("blocked", NUMBER)]
    assert "do not count for this answer" in chat.asked()[0]


async def test_a_need_beside_an_older_one_is_told(chat: Chat) -> None:
    await chat.send(JOB, *WAITS)
    needs = say(f"Goal: needs the user, {RATES}; the login of the shop")
    ended = await chat.send(
        "Put the shop on it.", write(path="shop.html"), say("Built."), needs, needs
    )
    assert ended.outcome == "needs_you"


# ── The message after a turn that got stuck ──────────────────────────────

STUCK = [*_built("pending"), say("The page is there."), say("Hm.")]


async def _stuck(chat: Chat) -> None:
    ended = await chat.send(JOB, *STUCK)
    assert (ended.outcome, named(ended)) == ("needs_you", [("open", TEST)])


@pytest.mark.parametrize("message", ["Thanks, that is enough.", "Why did you stop?"])
async def test_a_message_after_it_is_answered_and_the_turn_ends(chat: Chat, message: str) -> None:
    await _stuck(chat)
    ended = await chat.send(message, say("One page is still to write."), say("Not asked for"))
    assert chat.kinds() == ["older_asked"]
    # It only answered. The ending before it named the step, and so does that of the next job.
    assert (ended.outcome, named(ended), left_before(ended)) == (None, [], [])
    assert chat.steps() == [(PAGE, "done"), (TEST, "pending")]
    ended = await chat.send("Make the page blue.", write("blue", "page.html"), say("It is blue."))
    assert ("open", TEST) in left_before(ended)


async def test_other_work_asked_for_after_it_is_the_job(chat: Chat) -> None:
    await _stuck(chat)
    ended = await chat.send(
        "Forget the page. Write hello.txt instead.", write("hi", "hello.txt"), say("Written.")
    )
    assert chat.kinds() == ["compared"]
    assert (ended.outcome, named(ended)) == ("unchecked", [])
    assert left_before(ended) == [("open", TEST)]


@restarts
async def test_go_on_after_it_goes_on_with_the_steps(chat: Chat, restart: bool) -> None:
    await _stuck(chat)
    await chat.send("continue", say("Yes."), say("Hm."))
    assert chat.kinds() == ["sent_back"]
    await chat.send("Thanks, that is enough.", say("Fine."), say("Not asked for"))
    assert chat.steps()[1] == (TEST, "pending")
    await _again(chat, restart)
    done = listed((PAGE, "done"), (TEST, "done"))
    ended = await chat.send("continue", write(path="test.html"), done, say("It is."), CHECK, MET)
    assert (ended.outcome, chat.steps()[1]) == ("checked", (TEST, "done"))
