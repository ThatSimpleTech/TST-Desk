"""The app's own question at the end of a turn never costs the turn its ending.

When no answer comes (the replies are empty, the model's server refuses, or a cap that
the person set is reached by the question), the turn ends as it would have without it. Only
the review of a finished list counts: nobody compared the work with the request then, so the
job is "Done, not checked", and the ending says why.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import pytest

from tests.chat_turns import GOAL, Chat, left_before, listed, named, say, shell, write
from tests.test_goal_end import _until
from tests.test_shell_tools import _python
from tstd.goal_end import NO_ANSWER
from tstd.mock import MockProvider, Script
from tstd.protocol import (
    AssistantDelta,
    AssistantReasoning,
    AssistantRetract,
    CostUpdate,
    TurnComplete,
)
from tstd.provider import ProviderError, StreamChunk, content_as_text
from tstd.turn_card import card_line_of

pytestmark = [
    pytest.mark.goal_gate,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines"),
]

CHECK = shell(_python("import sys; sys.exit(0)"))
MET, YES = say("Goal: met"), say("yes, it does its part.")
PAGE, LETTER = "Write page.html", "Send the newsletter"
EMPTY = say("")
REFUSED = Script(kind="error", content="no such key", status_code=401, error_code="auth_error")

how = pytest.mark.parametrize("how", ["empty", "refused", "cap"])
#: What the person reads of each.
WHY = {
    "empty": "the model sent nothing",
    "refused": "no such key",
    "cap": "a limit you set was reached: iteration cap exceeded",
}
NOT_REVIEWED = [("unclear", NO_ANSWER)]


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[Chat]:
    chat = Chat(tmp_path)
    yield chat
    await chat.close()


async def _no_answer(chat: Chat, how: str, message: str, *script: Script) -> TurnComplete:
    """The end of a turn whose question after *script* gets no answer."""
    before = chat.calls_before + len(chat.mock.calls)
    caps = chat.session.boundary_config.caps
    if how == "cap":
        caps.max_iterations = before + len(script)
    ended = await chat.send(message, *script, *[REFUSED if how == "refused" else EMPTY] * 9)
    caps.max_iterations = None
    assert not ended.failed and ended.failure is None
    return ended


def _last(chat: Chat) -> str:
    """The last message of the conversation: the reply that stands."""
    last = chat.session.conversation[-1]
    assert last.role == "assistant"
    return content_as_text(last.content)


async def _job(chat: Chat) -> None:
    """A finished job, so the chat has a goal and small follow-ups are free."""
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], YES, CHECK, say("Built.")]
    assert (await chat.send("Build page.html.", *script)).outcome == "checked"


async def _thanks(chat: Chat) -> None:
    """The next turn finds nothing amiss."""
    ended = await chat.send("Thanks!", say("You are welcome."))
    assert not ended.failed and ended.outcome is None and ended.needs == []


def _looked_over(ended: TurnComplete, why: str) -> bool:
    """The card asks the person to look, and the ending keeps why nobody compared the work."""
    card = "Done, not checked: Something may be missing, so please look it over."
    return card_line_of(ended) == card and why in (ended.needs[-1].reason or "")


@how
async def test_the_comparison(chat: Chat, how: str) -> None:
    await _job(chat)
    ended = await _no_answer(
        chat, how, "Make it blue.", write("blue", "page.html"), say("It is blue now.")
    )
    assert ended.outcome == "unchecked" and named(ended) == []
    assert _last(chat) == "It is blue now."
    await _thanks(chat)


@how
async def test_the_question_about_older_work(chat: Chat, how: str) -> None:
    await chat.send("Build it.", listed((LETTER, "in_progress"), goal=GOAL), say("So."), say("."))
    ended = await _no_answer(chat, how, "What is a port?", say("A number."))
    assert ended.outcome is None and named(ended) == []
    assert left_before(ended) == [("open", LETTER)]
    assert _last(chat) == "A number." and chat.kinds() == ["older_asked"]


@how
async def test_the_question_about_a_promise(chat: Chat, how: str) -> None:
    ended = await _no_answer(chat, how, "Can you add a menu?", say("I'll add the menu next."))
    assert ended.outcome is None and named(ended) == []
    assert _last(chat) == "I'll add the menu next."


@how
async def test_the_review_of_a_finished_list(chat: Chat, how: str) -> None:
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], say("Yes, checked. Built.")]
    ended = await _no_answer(chat, how, "Build page.html.", *script)
    assert ended.outcome == "unchecked" and named(ended) == NOT_REVIEWED
    assert _looked_over(ended, WHY[how])
    assert _last(chat) == "Yes, checked. Built."
    await _thanks(chat)


@how
async def test_continue_goes_on_from_the_review(chat: Chat, how: str) -> None:
    """The agent is told that nobody compared the work with the request, and finds the rest."""
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], say("Yes, checked. Built.")]
    await _no_answer(chat, how, "Build page.html and write a README.", *script)
    readme = [write(path="README.md"), CHECK, say("The README was missing. It is there now.")]
    ended = await chat.send("continue", *readme, CHECK, MET, MET)
    asked = "".join(content_as_text(m.content) for m in chat.mock.calls[0].messages)
    assert "Its last reply did not say whether the goal is met" in asked
    assert (chat.root / "README.md").exists()
    assert (ended.outcome, named(ended), left_before(ended)) == ("checked", [], [])


@how
async def test_what_the_reply_before_the_review_named(chat: Chat, how: str) -> None:
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    built = say("Yes, checked. Built.\n\nNot done: the README")
    script = [steps[0], write(path="page.html"), CHECK, steps[1], built]
    ended = await _no_answer(chat, how, "Build page.html and write a README.", *script)
    assert ended.outcome == "unchecked"
    assert named(ended) == [("unclear", "the README"), *NOT_REVIEWED]
    assert chat.steps() == [(PAGE, "done")]


@how
async def test_the_round_after_one_that_changed_the_work(chat: Chat, how: str) -> None:
    """Nobody looked at the last change."""
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], say("Yes, checked. Built.")]
    fixed = [write("better", "page.html"), CHECK, say("I closed a tag.\n\nGoal: met")]
    ended = await _no_answer(chat, how, "Build page.html.", *script, *fixed)
    assert ended.outcome == "unchecked" and named(ended) == NOT_REVIEWED
    assert _last(chat).startswith("I closed a tag.")


@how
async def test_a_need_said_in_the_round_before_is_told(chat: Chat, how: str) -> None:
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], say("Yes, checked. Built.")]
    needs = say("I closed a tag.\n\nGoal: needs the user, the brand colour")
    fixed = [write("better", "page.html"), CHECK, needs]
    ended = await _no_answer(chat, how, "Build page.html.", *script, *fixed)
    assert ended.outcome == "needs_you" and named(ended) == [("blocked", "the brand colour")]


async def test_an_empty_account_is_named(chat: Chat) -> None:
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], say("Yes, checked. Built.")]
    said = "Balance too low."
    empty = Script(kind="error", content=said, status_code=402, error_code="insufficient_credits")
    ended = await chat.send("Build page.html.", *script, *[empty] * 9)
    assert _looked_over(ended, "the account at the provider has no credit left: Balance too low")


@how
@pytest.mark.parametrize("mode", ["basic", "end_check"])
async def test_the_other_reviews(tmp_path: Path, how: str, mode: str) -> None:
    chat = Chat(tmp_path)
    update = {"review": "basic"} if mode == "basic" else {"enforcement": "end_check"}
    chat.loop = chat.loop.model_copy(update=update)
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], say("Yes, checked. Built.")]
    ended = await _no_answer(chat, how, "Build page.html.", *script)
    assert ended.outcome == "unchecked" and named(ended) == NOT_REVIEWED
    assert _looked_over(ended, WHY[how])
    await chat.close()


@how
async def test_the_question_about_a_step(chat: Chat, how: str) -> None:
    """The reply did not answer it, and what it is asked again gets no answer."""
    steps = [listed((PAGE, status), goal=GOAL) for status in ("in_progress", "done")]
    script = [steps[0], write(path="page.html"), CHECK, steps[1], say("The page is built.")]
    ended = await _no_answer(chat, how, "Build page.html.", *script)
    assert ended.outcome == "unchecked" and _last(chat) == "The page is built."


@how
async def test_a_step_that_only_the_app_keeps(chat: Chat, how: str) -> None:
    """The agent's second list left it out, and the agent says that the goal is met."""
    steps = [
        listed((PAGE, "in_progress"), (LETTER, "pending"), goal=GOAL),
        write(path="page.html"),
        CHECK,
        listed(("The whole page", "done"), goal=GOAL),
        say("Yes, checked. Built."),
        MET,
    ]
    ended = await _no_answer(chat, how, "Build page.html.", *steps)
    assert ended.outcome == "unchecked" and ("left", LETTER) in named(ended)


@how
async def test_what_the_reply_named_stays_named(chat: Chat, how: str) -> None:
    await _job(chat)
    script = [write("blue", "page.html"), say("It is blue now.")]
    said = say("It is blue.\n\nNot done: the footer\n\nGoal: met")
    ended = await _no_answer(chat, how, "Make it blue.", *script, said)
    assert ended.outcome == "unchecked" and named(ended) == [("unclear", "the footer")]


@how
async def test_what_needs_the_person_is_told(chat: Chat, how: str) -> None:
    await _job(chat)
    script = [write("blue", "page.html"), say("It is blue now.")]
    said = say("It is blue.\n\nGoal: needs the user, the brand colour")
    ended = await _no_answer(chat, how, "Make it blue.", *script, said)
    assert ended.outcome == "needs_you" and named(ended) == [("blocked", "the brand colour")]


@how
async def test_a_look_after_the_question_changes_nothing(chat: Chat, how: str) -> None:
    await _job(chat)
    script = [write("blue", "page.html"), say("It is blue now."), CHECK]
    ended = await _no_answer(chat, how, "Make it blue.", *script)
    assert ended.outcome == "checked" and named(ended) == []


@how
async def test_the_question_for_a_goal(tmp_path: Path, how: str) -> None:
    """The first change came back for want of a goal, and the reply says that it was made."""
    chat = Chat(tmp_path)
    ended = await _no_answer(
        chat, how, "Write page.html.", write(path="page.html"), say("page.html is written.")
    )
    assert ended.outcome == "unchecked" and named(ended) == [("left", "page.html")]
    assert _last(chat) == "page.html is written."
    await chat.close()


class _BreaksOff(MockProvider):
    """The server fails for good in the middle of an answer that starts with "Let me"."""

    async def _render_stream(self, script: Script, model: str) -> AsyncIterator[StreamChunk]:
        async for chunk in super()._render_stream(script, model):
            yield chunk
            if script.content.startswith("Let me"):
                error = ProviderError(code="auth_error", message="no", status_code=401)
                yield cast(StreamChunk, error)
                return


async def test_an_answer_that_broke_off_is_withdrawn(tmp_path: Path) -> None:
    """It was for the app, so the person never saw the start of it; the reply before it stands."""
    chat = Chat(tmp_path)
    chat.mock = _BreaksOff(default=say("Goal: met"))
    await _job(chat)
    cut = say("Let me compare the page with what you asked for.")
    ended = await chat.send(
        "Make it blue.", write("blue", "page.html"), say("It is blue now."), *[cut] * 9
    )
    assert not ended.failed and ended.outcome == "unchecked"
    assert _last(chat) == "It is blue now."
    events = chat.session.event_log.all_events
    assert not [e for e in events if isinstance(e, AssistantDelta) and "Let" in e.delta]
    kept = {e.response_id for e in events if isinstance(e, AssistantReasoning) and "Let" in e.delta}
    assert kept and kept <= {e.response_id for e in events if isinstance(e, AssistantRetract)}
    await chat.close()


async def test_beside_a_step_of_its_own_the_turn_names_it(chat: Chat) -> None:
    """As it does when the question about the promise is answered with another promise."""
    promise = [say("I'll write the page next."), say("Next I'll write the page.")]
    script = [listed((PAGE, "in_progress"), goal=GOAL), *promise]
    ended = await chat.send("Build it.", *script, *[EMPTY] * 9)
    assert chat.kinds()[-2:] == ["sent_back", "promise_asked"]
    assert (ended.outcome, named(ended)) == ("needs_you", [("open", PAGE)])


async def test_a_spend_cap_reached_by_the_question(chat: Chat) -> None:
    """The change and its reply fit under the cap, and the question does not."""

    def spent() -> float:
        events = chat.session.event_log.all_events
        return [e.session_cost for e in events if isinstance(e, CostUpdate)][-1]

    await _job(chat)
    before = spent()
    blue = [write("blue", "page.html"), say("It is blue now.")]
    await chat.send("Make it blue.", *blue)
    caps = chat.session.boundary_config.caps
    caps.spend_usd, caps.max_iterations = spent() + (spent() - before) / 2, None
    ended = await chat.send("Make it red.", *blue)
    assert ended.outcome == "unchecked" and len(chat.mock.calls) == 2


async def test_a_message_after_the_question_is_not_left_without_an_answer(chat: Chat) -> None:
    await _job(chat)
    look = shell(_python("import time; time.sleep(0.5)"))
    script = [write("blue", "page.html"), say("It is blue now."), look, *[EMPTY] * 9]
    turn = asyncio.create_task(chat.send("Make it blue.", *script))
    await _until(lambda: chat.kinds() == ["compared"])
    await chat.session.add_user_message("And bold.", steer=True)
    assert (await turn).failed


async def test_a_change_after_the_question_is_work_that_did_not_end(chat: Chat) -> None:
    await _job(chat)
    script = [write("blue", "page.html"), say("It is blue now."), write("bl", "page.html")]
    ended = await chat.send("Make it blue.", *script, *[EMPTY] * 9)
    assert ended.failed


async def test_a_step_of_the_agents_own_is_no_question(chat: Chat) -> None:
    ended = await chat.send(
        "Build it.", listed((PAGE, "in_progress"), goal=GOAL), say("So far."), *[EMPTY] * 9
    )
    assert ended.failed


async def test_a_cap_still_pauses_the_work(chat: Chat) -> None:
    chat.session.boundary_config.caps.max_iterations = 2
    await chat.pause("Build it.", listed((PAGE, "in_progress"), goal=GOAL), write(), write("y"))
