"""One rule for what an earlier job left: a step is read as a check is.

It counts in the next job when the message says no job by itself, or when the job works on
it. One that the message seems to name is put to the agent, who says whether the message
asks for it. Otherwise the ending names it once, as from before, and the ones after that no
more. The checks have the same tests in ``test_last_ending.py``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, left_before, listed, met, named, say, shell, write
from tests.test_ending_table import BUILD, project
from tstd import task_list
from tstd.goal_end import FORMS, NEEDS_USER_NOTE, asks_for_the_rest
from tstd.last_ending import LastEnding
from tstd.mock import Script
from tstd.protocol import SteerPoint, TaskListItem, TurnComplete, TurnNeed, UserTurn
from tstd.task_list import set_task_list
from tstd.turn_outcome import ending_of

__all__ = ["project"]

FOOTER, LOGIN = "Write the footer", "the login of the shop"
OPEN, WAITS = ("open", FOOTER), ("blocked", LOGIN)
#: Two messages that are jobs of their own, and one that says nothing by itself.
MAP = "Now write the delivery page, with a map and the hours."
JOBS = "Then write the page with our jobs, one line for each."
SHORT = "Draw an icon."
MET = say("Goal: met")
NOTE = f'That message seems to name "{FOOTER}".'
#: What a model that says nothing leaves of a question.
SILENT = [say("")] * 4


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    """A chat whose last job left a step open, and one that waits for the person."""
    chat = Chat(project)
    login = TaskListItem(content=LOGIN, status="blocked", note="only you have it")
    await set_task_list(chat.session, [TaskListItem(content=FOOTER), login])
    yield chat
    await chat.close()


def _work(path: str, *last: Script) -> list[Script]:
    """A job of its own without a list."""
    return [write(path=path), say("It is there."), shell(BUILD), *(last or (MET,))]


def _ended(ended: TurnComplete) -> tuple[str | None, list, list]:
    return ended.outcome, named(ended), left_before(ended)


# ── Named once ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("restart", [False, True], ids=["", "after a restart"])
async def test_a_step_is_named_once(chat: Chat, restart: bool) -> None:
    ended = await chat.send(MAP, *_work("map.py"))
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])
    assert ending_of(ended) == (
        f"Done and checked. From before: {FOOTER} is still open; "
        f"{LOGIN} is blocked (only you have it)."
    )
    if restart:
        await chat.restart()
    ended = await chat.send(JOBS, *_work("jobs.py"))
    assert _ended(ended) == ("checked", [], [])
    # They are where they were.
    assert chat.steps() == [(FOOTER, "pending"), (LOGIN, "blocked")]


async def test_a_short_order_does_not_name_them_again(chat: Chat) -> None:
    """Once is enough until a "continue", also for a message that may be a go-ahead."""
    ended = await chat.send(SHORT, *_work("icon.svg"))
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])
    for order, file in (("Now make it blue.", "blue.svg"), ("No, green.", "green.svg")):
        ended = await chat.send(order, *_work(file))
        assert _ended(ended) == ("checked", [], [])
    assert chat.steps() == [(FOOTER, "pending"), (LOGIN, "blocked")]


async def test_a_go_ahead_takes_them_up_and_what_stays_is_the_jobs_own(chat: Chat) -> None:
    await chat.send(MAP, *_work("map.py"))
    done = listed((FOOTER, "done"), (LOGIN, "blocked", "only you have it"))
    still = say(f"Goal: needs the user, {LOGIN}")
    ended = await chat.send("continue", write(path="footer.py"), done, *_work("more.py", still))
    assert (ended.outcome, named(ended)) == ("needs_you", [WAITS])
    # The next job names it anew: the last ending had it as its own.
    ended = await chat.send(MAP, *_work("map.py"))
    assert _ended(ended) == ("checked", [], [WAITS])


async def test_a_step_with_another_reason_is_named_again(chat: Chat) -> None:
    await chat.send(MAP, *_work("map.py"))
    items = [i.model_copy(update={"note": "the shop has moved"}) for i in chat.session.task_list]
    await set_task_list(chat.session, [chat.session.task_list[0], items[1]])
    ended = await chat.send(JOBS, *_work("jobs.py"))
    assert left_before(ended) == [WAITS]


async def test_an_answer_that_names_them_is_enough(chat: Chat) -> None:
    """A turn that was no job may be the one that names them."""
    ended = await chat.send(
        "What is a port, and why does each program need one?",
        *[say("A number."), say("Shall I look up more?")],
    )
    assert _ended(ended) == (None, [], [OPEN, WAITS])
    ended = await chat.send(MAP, *_work("map.py"))
    assert _ended(ended) == ("checked", [], [])


async def test_a_step_that_the_message_names_is_named_again(chat: Chat) -> None:
    """An earlier ending had named both. The person speaks of one, and it is left undone."""
    await chat.send(MAP, *_work("map.py"))
    ended = await chat.send(BOTH, *_work("page.py"))
    assert _ended(ended) == ("checked", [], [OPEN])
    # The next message says nothing of it.
    ended = await chat.send(JOBS, *_work("jobs.py"))
    assert _ended(ended) == ("checked", [], [])


@pytest.mark.parametrize("point", [None, SteerPoint(turn_id="t", step=1)], ids=["sent", "typed"])
async def test_what_was_named_is_news_for_a_message_that_speaks_of_it(
    chat: Chat, point: SteerPoint | None
) -> None:
    """Also for one that is typed while the agent works."""
    await chat.send(MAP, *_work("map.py"))
    assert set(LastEnding(chat.session).told_steps()) == {FOOTER, LOGIN}
    sent = UserTurn(session_id="s", turn_id="t", content=BOTH, steer=point, seq=1)
    await chat.session.event_log.add(sent)
    assert set(LastEnding(chat.session).told_steps()) == {LOGIN}


# ── Who ticks them ───────────────────────────────────────────────────────


async def _by_app(chat: Chat) -> None:
    """The two steps are the app's own: an answer about the goal had named them."""
    items = [item.model_copy(update={"by_app": True}) for item in chat.session.task_list]
    await set_task_list(chat.session, items)


@pytest.mark.parametrize(
    "message",
    [
        "Paint it green.",
        "I still don't have the login of the shop. Make the page green in the meantime.",
        "Leave out the login of the shop for now and make the page green.",
        "Don't write the footer yet, I want the page to be green first.",
    ],
)
async def test_the_app_never_ticks_a_step_from_before(chat: Chat, message: str) -> None:
    """The message is short, or has the words of the step: neither says that it is done."""
    await _by_app(chat)
    ended = await chat.send(message, *_work("page.py"))
    assert chat.steps() == [(FOOTER, "pending"), (LOGIN, "blocked")]
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])


@pytest.mark.parametrize("message", ["anna, 1987", "Here is the login of the shop: anna, 1987."])
async def test_the_agent_ticks_what_the_message_gave(chat: Chat, message: str) -> None:
    """The comparison names the step with what it waits for; one question is enough."""
    await _by_app(chat)
    tick = listed((LOGIN, "done"))
    ended = await chat.send(message, *_work("login.py", tick, MET, shell(BUILD), MET))
    note = chat.asked()[0]
    assert f'"{LOGIN}" (blocked: only you have it)' in note
    assert "or gives what a blocked step waits for" in note
    assert "mark it done in your list, also when it is done already" in note
    assert _ended(ended) == ("checked", [], [OPEN])
    assert chat.steps() == [(LOGIN, "done"), (FOOTER, "pending")]


@pytest.mark.parametrize("gave", [True, False])
async def test_after_a_go_ahead_the_agent_is_asked_about_what_waited(
    chat: Chat, gave: bool
) -> None:
    """A go-ahead gives nothing by itself, so "Goal: met" does not close the step."""
    await _by_app(chat)
    await set_task_list(chat.session, chat.session.task_list[1:])
    answer = [listed((LOGIN, "done"))] if gave else []
    ended = await chat.send("continue", *_work("page.py", MET, *answer, MET))
    asked = [n for n in chat.asked() if "blocked, and the user has written since" in n]
    assert len(asked) == 1 and f'1. "{LOGIN}" (blocked: only you have it)' in asked[0]
    assert chat.steps() == [(LOGIN, "done" if gave else "blocked")]
    assert _ended(ended) == ("checked", [], [] if gave else [WAITS])


async def test_the_question_about_what_waited_has_it_marked_done_first(chat: Chat) -> None:
    """The line for a met goal is for what still waits: it leaves the step blocked."""
    await _by_app(chat)
    await set_task_list(chat.session, chat.session.task_list[1:])
    await chat.send("continue", *_work("page.py", MET, listed((LOGIN, "done")), MET))
    note = next(n for n in chat.asked() if "blocked, and the user has written since" in n)
    first, last = note.split("Once each of them is marked done or still waits, and nothing else")
    assert "Mark each step that is done as done with task_list first" in first
    assert "also one that was done already" in first and "Goal: met" not in first
    assert last.endswith("is missing, reply with only this line:\nGoal: met")


async def test_a_step_that_turns_out_done_is_marked_done_without_other_work(chat: Chat) -> None:
    """The message says that the person did it, and the agent only looks: nothing changes."""
    await _by_app(chat)
    tick = listed((LOGIN, "done"), (FOOTER, "pending"))
    looks = [shell("ls"), say("You are logged in now."), tick, say("Not asked for")]
    await chat.send("I logged in to the shop myself, have a look.", *looks)
    assert "gives what a blocked step waits for" in chat.asked()[0]
    assert "Mark a step that is done already as done in your list first" in chat.asked()[0]
    assert (LOGIN, "done") in chat.steps() and (FOOTER, "pending") in chat.steps()


# ── Said to need the person ──────────────────────────────────────────────

PHONE = "the new phone number \u2014 it arrives Monday and only you can supply it"
PHONE_WAITS = ("blocked", PHONE)
LOGO = "which of the two logos you want"


@pytest.fixture
async def phone(chat: Chat) -> Chat:
    """The same chat, and what waits is what a reply had named."""
    phone = TaskListItem(content=PHONE, status="blocked", note="you get it on Monday", by_app=True)
    await set_task_list(chat.session, [chat.session.task_list[0], phone])
    return chat


@pytest.mark.parametrize(
    "rest",
    ["", " \u2014 it arrives Monday and only you can supply it", " (you get it on Monday)"],
    ids=["no reason", "the reason in its text", "the reason beside it"],
)
async def test_what_waits_from_before_is_no_need_of_this_job(phone: Chat, rest: str) -> None:
    """The line says nothing that the person was not told: the step, and why it waited."""
    needs = say(f"It is there.\n\nGoal: needs the user, the new phone number{rest}")
    ended = await phone.send(MAP, *_work("map.py", needs, needs))
    assert len(phone.asked()) == 1
    assert _ended(ended) == ("checked", [], [OPEN, PHONE_WAITS])
    assert phone.steps() == [(FOOTER, "pending"), (PHONE, "blocked")]


@pytest.mark.parametrize(
    ("rest", "why"),
    [
        (" \u2014 {}", "send it Monday and I'll add it to the footer"),
        (" \u2014 {}", "it arrives Monday and only you can supply it; I won't invent one"),
        (" ({})", "to be sent on Monday"),
        (", {}", "which you said you'll send on Monday"),
        (" \u2014 {}", "0123 45 is one digit short"),
    ],
)
@pytest.mark.parametrize("again", [False, True], ids=["then met", "said again"])
async def test_a_reason_that_is_new_is_asked_about_and_then_told(
    phone: Chat, rest: str, why: str, again: bool
) -> None:
    """It may be the old reason in other words, or what is wrong now: the agent decides."""
    line = f"Goal: needs the user, the new phone number{rest.format(why)}"
    needs = say(f"It is there.\n\n{line}")
    ended = await phone.send(MAP, *_work("map.py", needs, needs if again else MET))
    assert f'"{PHONE}" (blocked: you get it on Monday)' in phone.asked()[1]
    if again:
        assert _ended(ended) == ("needs_you", [PHONE_WAITS], [OPEN])
        assert ended.needs[0].reason == why
    else:
        assert _ended(ended) == ("checked", [], [OPEN, PHONE_WAITS])
    # The step that waits has the reason; there is no second one.
    assert phone.steps() == [(FOOTER, "pending"), (PHONE, "blocked")]


ACCESS, DENIED = "Access to the server", "it still says permission denied"
#: The agent sends the step again with what is wrong now.
SENT = listed((ACCESS, "blocked", DENIED))


@pytest.mark.parametrize("message", ["I've added you now, try again.", "continue"])
@pytest.mark.parametrize(
    ("sent", "line"),
    [([], f" \u2014 {DENIED}"), ([SENT], f" \u2014 {DENIED}"), ([SENT], "")],
    ids=["says it", "sends it and says it", "sends it"],
)
async def test_what_the_person_gave_and_does_not_work_is_told(
    chat: Chat, message: str, sent: list[Script], line: str
) -> None:
    access = TaskListItem(content=ACCESS, status="blocked", note="permission denied")
    await set_task_list(chat.session, [access])
    needs = [say(f"I tried it.\n\nGoal: needs the user, access to the server{line}")] * 4
    work = [write(path="log.txt"), *sent, shell(BUILD), needs[0], shell(BUILD), *needs]
    ended = await chat.send(message, *work)
    assert _ended(ended) == ("needs_you", [("blocked", ACCESS)], [])
    assert ended.needs[0].reason == DENIED
    assert chat.steps() == [(ACCESS, "blocked")]


PHOTO, GONE = "Photo of the shop", "it is not in the folder"
AGAIN = "Strange. I copied it once more, look again. And draw the map."


async def test_a_reason_stays_known_when_the_step_is_worded_anew(chat: Chat) -> None:
    """The agent's list names the step in another order: it waits for the same."""
    name, why = "The shop login", "only you have it"
    lists = listed(("Write map.py", "done"), (name, "blocked", why), goal=GOAL)
    needs = say(f"It is there.\n\nGoal: needs the user, {name} \u2014 {why}")
    work = [write(path="map.py"), lists, say("It is there."), shell(BUILD), needs, needs]
    ended = await chat.send(MAP, *work)
    assert _ended(ended) == ("checked", [], [("blocked", name), OPEN])


async def test_what_the_agent_wrote_on_a_step_stays_its_reason(phone: Chat) -> None:
    """In the goal line it only says it in other words."""
    why = "one digit is missing in what you sent"
    lists = listed(("Write map.py", "done"), (PHONE, "blocked", why), goal=GOAL)
    line = "Goal: needs the user, the new phone number \u2014 I need all the digits"
    needs = say(f"It is there.\n\n{line}")
    work = [write(path="map.py"), lists, say("It is there."), shell(BUILD), *[needs] * 3]
    ended = await phone.send(MAP, *work)
    assert (ended.outcome, left_before(ended)) == ("needs_you", [OPEN])
    assert [(need.text, need.reason) for need in ended.needs] == [(PHONE, why)]


@pytest.mark.parametrize(
    "message",
    [
        "The photo is in the folder now, put it on the page. And write a map.",
        "I've put three photos there. And please write a map.",
    ],
    ids=["its word", "more of them"],
)
@pytest.mark.parametrize("why", ["", f" \u2014 {GONE}"], ids=["no reason", "the reason it had"])
async def test_what_the_message_brings_and_is_still_missing_is_told(
    chat: Chat, message: str, why: str
) -> None:
    """The same words as before are news now. Later the ending names it as from before, as
    long as the agent says that it needs it."""
    old = TaskListItem(content=PHOTO, status="blocked", note=GONE)
    await set_task_list(chat.session, [old])
    needs = [say(f"The map is there.\n\nGoal: needs the user, the photo of the shop{why}")] * 2
    ended = await chat.send(message, *_work("map.py", *needs))
    assert _ended(ended) == ("needs_you", [("blocked", PHOTO)], [])
    for file in ("more.py", "last.py"):
        ended = await chat.send(AGAIN, *_work(file, *needs))
        assert _ended(ended) == ("checked", [], [("blocked", PHOTO)])
    ended = await chat.send(JOBS, *_work("jobs.py"))
    assert _ended(ended) == ("checked", [], [])
    assert chat.session.task_list == [old]


async def test_a_step_the_message_brings_nothing_for_stays_from_before(chat: Chat) -> None:
    """The app wrote the reason into the step's text: its words name nothing."""
    waits = f"{PHOTO} \u2014 {GONE}"
    old = TaskListItem(content=waits, status="blocked", note="you send it", by_app=True)
    await set_task_list(chat.session, [old])
    needs = say(f"It is there.\n\nGoal: needs the user, {waits}")
    ended = await chat.send("Write a map of the folder.", *_work("map.py", needs, needs))
    assert _ended(ended) == ("checked", [], [("blocked", waits)])


async def test_an_open_step_the_message_speaks_of_needs_the_person(chat: Chat) -> None:
    """The agent gives no reason, and the step on the list has one all the same."""
    line = "Goal: needs the user, the contact page with opening hours"
    await set_task_list(chat.session, [TaskListItem(content="Contact page with opening hours")])
    needs = say(f"The map is there.\n\n{line}")
    ended = await chat.send("Write a map, and do the contact page.", *_work("map.py", needs, needs))
    assert (ended.outcome, left_before(ended)) == ("needs_you", [])
    assert [need.reason for need in ended.needs] == [NEEDS_USER_NOTE]


@pytest.mark.parametrize(
    ("waits", "need"),
    [
        ("The new address for the contact page", "the address \u2014 only you know Mrs Meier's"),
        ("the login of the shop's supplier", "the login of the shop"),
        ("The login at http://shop.example:80", "the login at http://shop.example:81"),
    ],
)
async def test_a_need_with_some_words_of_what_waits_is_another(
    chat: Chat, waits: str, need: str
) -> None:
    old = TaskListItem(content=waits, status="blocked", note="you send it on Monday")
    await set_task_list(chat.session, [old])
    needs = say(f"It is there.\n\nGoal: needs the user, {need}")
    ended = await chat.send(MAP, *_work("map.py", needs, needs))
    assert _ended(ended) == ("needs_you", [("blocked", need)], [("blocked", waits)])
    assert chat.session.task_list[0] == old


async def test_an_open_step_that_turns_out_to_need_the_person_is_told_once(chat: Chat) -> None:
    """An earlier job put it on the list. It is one trouble, so it stays one step."""
    lint = "`npm run lint` does not pass"
    await set_task_list(chat.session, [TaskListItem(content=lint)])
    needs = say(f"It is there.\n\nGoal: needs the user, {lint} and I can't put it right from here")
    ended = await chat.send(MAP, *_work("map.py", needs, needs))
    assert _ended(ended) == ("needs_you", [("blocked", lint)], [])
    assert ended.needs[0].reason == "I can't put it right from here"
    assert chat.steps() == [(lint, "blocked")]


@pytest.mark.parametrize("joint", [", and ", " and ", "; ", ", ", " \u2014 and "])
async def test_a_new_need_beside_it_reaches_the_person(phone: Chat, joint: str) -> None:
    needs = say(f"It is there.\n\nGoal: needs the user, the new phone number{joint}{LOGO}")
    ended = await phone.send(MAP, *_work("map.py", needs, needs))
    assert _ended(ended) == ("needs_you", [("blocked", LOGO)], [OPEN, PHONE_WAITS])
    assert phone.steps() == [(FOOTER, "pending"), (PHONE, "blocked"), (LOGO, "blocked")]


#: Two steps whose names begin with the same words.
ALIKE = pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Review: breads page", "Review: contact page"),
        ("Website (breads page)", "Website (contact page)"),
        ("Website \u2014 breads page", "Website \u2014 contact page"),
    ],
    ids=["colon", "bracket", "dash"],
)
PRICE, HOURS, PHONE_NO = "what does a loaf cost?", "when are you open?", "which phone number?"
#: Two jobs without a word of those steps.
DRAW = "Now draw a map for the delivery, in colour."
LINES = "Then add our jobs, one line for each."


async def _needs(chat: Chat, line: str, *steps: tuple[str, str, str | None]) -> TurnComplete:
    """A job beside *steps* from before; it ends with "Goal: needs the user, *line*"."""
    old = [TaskListItem(content=c, status=s, note=n) for c, s, n in steps]  # type: ignore[arg-type]
    await set_task_list(chat.session, old)
    needs = say(f"It is there.\n\nGoal: needs the user, {line}")
    return await chat.send(DRAW, *_work("map.py", needs, needs))


def _reasons(chat: Chat) -> dict[str, str | None]:
    return {item.content: item.note for item in chat.session.task_list}


@ALIKE
async def test_each_need_goes_to_the_step_it_is_about(chat: Chat, one: str, other: str) -> None:
    line = f"{one} \u2014 {PRICE}; {other} \u2014 {HOURS}"
    ended = await _needs(chat, line, (one, "pending", None), (other, "pending", None))
    assert _ended(ended) == ("needs_you", [("blocked", one), ("blocked", other)], [])
    assert _reasons(chat) == {one: PRICE, other: HOURS}


@ALIKE
async def test_a_need_leaves_the_question_of_another_step(chat: Chat, one: str, other: str) -> None:
    steps = (one, "blocked", PRICE), (other, "blocked", HOURS)
    ended = await _needs(chat, f"{other} \u2014 {PHONE_NO}", *steps)
    assert _ended(ended) == ("needs_you", [("blocked", other)], [("blocked", one)])
    assert _reasons(chat) == {one: PRICE, other: PHONE_NO}


@ALIKE
async def test_a_need_of_a_finished_step_does_not_go_to_another(
    chat: Chat, one: str, other: str
) -> None:
    need = f"{other} \u2014 {HOURS}"
    ended = await _needs(chat, need, (one, "blocked", PRICE), (other, "done", None))
    assert _ended(ended) == ("needs_you", [("blocked", need)], [("blocked", one)])
    assert _reasons(chat)[one] == PRICE


async def test_a_label_before_a_colon_is_no_name(chat: Chat) -> None:
    """The step that the need is about is not on the list."""
    photo, price = "Website: photo of the shop", "website: price of the rolls"
    ended = await _needs(chat, price, (photo, "blocked", "you take it on Monday"))
    assert _ended(ended) == ("needs_you", [("blocked", price)], [("blocked", photo)])
    assert _reasons(chat)[photo] == "you take it on Monday"


@pytest.mark.parametrize(
    ("status", "note"),
    [("pending", None), ("blocked", "a photo of the shop"), ("blocked", HOURS)],
    ids=["open", "waits for something else", "waits for one of them"],
)
@pytest.mark.parametrize("turned", [False, True], ids=["", "the other first"])
async def test_a_second_need_of_a_step_gets_its_own_place(
    chat: Chat, status: str, note: str | None, turned: bool
) -> None:
    whys = [PHONE_NO, HOURS] if turned else [HOURS, PHONE_NO]
    page, second = "Contact page", f"the contact page \u2014 {whys[1]}"
    line = f"the contact page \u2014 {whys[0]}; {second}"
    ended = await _needs(chat, line, (page, status, note))
    assert _ended(ended) == ("needs_you", [("blocked", page), ("blocked", second)], [])
    assert _reasons(chat)[page] == whys[0]
    # Said again in a later job, neither gets a third place.
    ended = await chat.send(LINES, *_work("jobs.py", *[say(f"Goal: needs the user, {line}")] * 2))
    assert _ended(ended) == ("checked", [], [("blocked", page), ("blocked", second)])


async def test_a_need_said_twice_has_one_place(chat: Chat) -> None:
    line = f"the contact page \u2014 {HOURS}; contact page; the contact page \u2014 {HOURS}"
    ended = await _needs(chat, line, ("Contact page", "pending", None))
    assert _ended(ended) == ("needs_you", [("blocked", "Contact page")], [])
    assert _reasons(chat) == {"Contact page": HOURS}


@pytest.mark.parametrize(
    ("need", "steps"),
    [
        ("Website: prices", [("Website", "pending", ""), ("Website: prices", "done", "")]),
        ("website (prices)", [("Website (home)", "pending", ""), ("Website (prices)", "done", "")]),
        (
            "website, a photo",
            [("Website", "blocked", "ink"), ("Website, top", "blocked", "a photo")],
        ),
        ("website, a photo", [("Website, top", "done", ""), ("Website, foot", "pending", "")]),
        ("website, a photo", [("Website, top", "pending", ""), ("Website", "pending", "")]),
        ("website, a photo", [("Shop", "pending", ""), ("The website", "pending", "")]),
    ],
    ids=["the same text", "more words", "it says so", "not finished", "nothing else", "its name"],
)
def test_the_step_a_need_is_about(need: str, steps: list[tuple[str, str, str]]) -> None:
    items = [TaskListItem(content=c, status=s, note=n) for c, s, n in steps]  # type: ignore[arg-type]
    for order in (items, items[::-1]):
        assert task_list.step_of(need, order) is items[1]
    assert task_list.step_of("the shop's address", items) is None


async def test_a_second_need_of_a_step_the_agent_blocked_is_told(chat: Chat) -> None:
    await set_task_list(chat.session, [])
    page, second = "Contact page", f"the contact page \u2014 {PHONE_NO}"
    needs = say(f"It is there.\n\nGoal: needs the user, the contact page \u2014 {HOURS}; {second}")
    mine = listed(("Map", "done"), (page, "blocked", HOURS))
    ended = await chat.send(DRAW, write(path="map.py"), shell(BUILD), mine, *[needs] * 4)
    assert (ended.outcome, named(ended)) == ("needs_you", [("blocked", page), ("blocked", second)])
    assert _reasons(chat)[page] == HOURS


async def test_the_marks_of_a_name_stay_and_part_nothing(chat: Chat) -> None:
    key = TaskListItem(content="`SHOP_KEY` in `.env` \u2014 only you have it", status="blocked")
    await set_task_list(chat.session, [key])
    needs = say("It is there.\n\nGoal: needs the user, `SHOP_KEY` in `.env`, and `./logo.svg`")
    ended = await chat.send(MAP, *_work("map.py", needs, needs))
    assert _ended(ended) == (
        "needs_you",
        [("blocked", "`./logo.svg`")],
        [("blocked", key.content)],
    )
    assert chat.steps() == [(key.content, "blocked"), ("`./logo.svg`", "blocked")]


async def test_the_question_names_what_waits_from_before(phone: Chat) -> None:
    """The reply has other words for it, so the agent says whether that is all."""
    needs = say("Goal: needs the user, a number to call you on, from Monday")
    ended = await phone.send(MAP, *_work("map.py", needs, MET))
    asked = phone.asked()[-1]
    assert f'"{FOOTER}"; "{PHONE}" (blocked: you get it on Monday)' in asked
    assert "does not count for this answer" in asked
    first, _, needs_line, waits_line = FORMS.split("\n")
    assert asked.endswith(f"\n{first}\n{needs_line}\n{waits_line}")
    assert _ended(ended) == ("checked", [], [OPEN, PHONE_WAITS])
    assert len(phone.steps()) == 2


async def test_said_again_it_is_a_need_of_this_job(phone: Chat) -> None:
    needs = say("Goal: needs the user, which side the map goes on")
    ended = await phone.send(MAP, *_work("map.py", needs, needs))
    assert (ended.outcome, named(ended)) == (
        "needs_you",
        [("blocked", "which side the map goes on")],
    )


async def test_a_waiting_step_the_message_names_gets_no_copy(phone: Chat) -> None:
    needs = say("Goal: needs the user, the new phone number (to be sent on Monday)")
    ask = "Put the new phone number on the contact page as well as on the first one."
    ended = await phone.send(ask, *_work("page.py", needs, needs))
    assert (ended.outcome, named(ended)) == ("needs_you", [PHONE_WAITS])
    assert phone.steps() == [(FOOTER, "pending"), (PHONE, "blocked")]


@pytest.mark.parametrize(
    ("text", "needs"),
    [
        ("the login, which only you have", 1),
        ("the login (name and password)", 1),
        ("the login \u2014 you said you'll send it, and I can't guess it", 1),
        ("the login, and I also need the logo", 2),
        ("the login, you have to pick the logo too", 2),
        ("the login and the logo", 2),
        ("the login; which logo you want, because I can't choose for you", 2),
        ("", 1),
    ],
)
def test_the_needs_of_a_line(text: str, needs: int) -> None:
    """In doubt a part is one more need: the agent is asked, and the person told."""
    assert len(task_list.needs_in(text)) == needs


# ── Said to be missing ───────────────────────────────────────────────────

MISSING = say(f"It is there.\n\nGoal: not met, {FOOTER}")
#: Whether the agent has a list of its own for this message, or none.
own_list = pytest.mark.parametrize("own", [False, True], ids=["no list", "a list of its own"])


def _paint(own: bool, *last: Script) -> list[Script]:
    """A job of its own up to its comparison, with *last* as what the agent says then."""
    if not own:
        return _work("page.py", *last)
    steps = [listed(("Paint the page", status)) for status in ("in_progress", "done")]
    checked = say("Yes, the check passed. It is painted.")
    return [steps[0], write(path="page.py"), shell(BUILD), steps[1], checked, shell(BUILD), *last]


@own_list
@pytest.mark.parametrize("again", [False, True], ids=["leaves it", "says it again"])
async def test_an_older_step_is_not_missing_from_this_job(
    chat: Chat, own: bool, again: bool
) -> None:
    said = [MISSING, MISSING, MISSING] if again else [MISSING, MET]
    ended = await chat.send(MAP, *_paint(own, *said))
    asked = chat.asked()[-1]
    # The message may ask for it after all, so the choice is put to it a second time.
    assert chat.asked().count(asked) == (2 if again else 1)
    assert f"You said what is still missing: {FOOTER}. Steps from before" in asked
    assert f'"{FOOTER}"; "{LOGIN}" (blocked: only you have it)' in asked
    assert "leave it on the list as it is" in asked and asked.endswith("this line:\nGoal: met")
    assert "sent_back" not in chat.kinds() and "paused" not in chat.kinds()
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])
    assert (FOOTER, "pending") in chat.steps()


@own_list
@pytest.mark.parametrize(
    "message",
    [
        "Paint the page green, and after that finish the rest.",
        "Paint the page green. Then write the footer too.",
    ],
    ids=["the rest", "by name"],
)
async def test_an_older_step_the_message_asks_for_gets_done(
    chat: Chat, own: bool, message: str
) -> None:
    """The agent says itself that it is missing; the note asks for it now, with tools."""
    done = [write(path="footer.py"), listed((FOOTER, "done")), say("Both are there.")]
    ended = await chat.send(message, *_paint(own, MISSING, *done, shell(BUILD), MET, MET))
    assert "do now with tools and finish it before you end, a step from before" in "".join(
        chat.asked()
    )
    assert (chat.root / "footer.py").exists()
    assert _ended(ended) == ("checked", [], [WAITS])


@own_list
async def test_said_again_the_older_step_is_still_done(chat: Chat, own: bool) -> None:
    """The agent says twice that the step is missing before it sets out to do it."""
    done = [write(path="footer.py"), listed((FOOTER, "done")), say("Both are there.")]
    script = [MISSING, MISSING, *done, shell(BUILD), MET, MET]
    message = "Paint the page green, and after that finish the rest."
    ended = await chat.send(message, *_paint(own, *script))
    assert (chat.root / "footer.py").exists()
    assert _ended(ended) == ("checked", [], [WAITS])


async def test_a_step_the_message_names_goes_on_the_list_when_it_is_missing_again(
    chat: Chat,
) -> None:
    """Both the message and the agent speak of it, so the turn does not end there."""
    done = [write(path="footer.py"), listed((FOOTER, "done")), say("Both are there.")]
    script = [MISSING, MISSING, *done, shell(BUILD), MET, MET]
    ended = await chat.send(BOTH, *_work("page.py", *script))
    assert "The goal is not met yet, so what you said is missing" in chat.asked()[-2]
    assert _ended(ended) == ("checked", [], [WAITS])


@own_list
async def test_anything_else_that_is_missing_goes_on_the_list(chat: Chat, own: bool) -> None:
    """After the choice, as without steps from before."""
    hours = say("It is there.\n\nGoal: not met, the opening hours")
    done = [write(path="hours.py"), listed(("the opening hours", "done")), say("They are in.")]
    ended = await chat.send(MAP, *_paint(own, hours, hours, *done, shell(BUILD), MET, MET))
    assert "The goal is not met yet, so what you said is missing" in "".join(chat.asked())
    assert ("the opening hours", "done") in chat.steps()
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])


async def test_a_go_ahead_puts_what_is_missing_on_the_list(chat: Chat) -> None:
    """Nothing is from before then: the old work is this turn's."""
    await set_task_list(chat.session, chat.session.task_list[:1])
    hours = say("The footer is there.\n\nGoal: not met, the opening hours")
    ended = await chat.send(
        "continue",
        *[write(path="footer.py"), listed((FOOTER, "done")), say("Yes, the check passed.")],
        *[shell(BUILD), hours, write(path="hours.py")],
        listed((FOOTER, "done"), ("the opening hours", "done")),
        *[say("Yes, they are in."), shell(BUILD), MET, MET],
    )
    assert not any("Steps from before" in note for note in chat.asked())
    assert any("so what you said is missing is on your todo list" in n for n in chat.asked())
    assert _ended(ended) == ("checked", [], [])


# ── Named by the message ─────────────────────────────────────────────────

BOTH = "Make the page dark green, and then write the footer as I told you."


#: They name the step too, and ask for something else.
OTHERS = [
    "Don't write the footer yet. Make the page dark green first.",
    "Leave out the footer you were to write, and make the page dark green.",
    "Make the page dark green, and write above the footer when we are open.",
]


async def test_the_agent_is_told_of_a_step_the_message_seems_to_name(chat: Chat) -> None:
    await chat.send(BOTH, *_work("page.py"))
    [note] = chat.asked()
    assert f'Still open from before the user\'s message: "{FOOTER}"; "{LOGIN}"' in note
    assert NOTE in note
    # Do it, or leave it: which of the two is not the app's to say.
    assert "start on it now with tools and finish it before you end, and mark it done" in note
    assert "if it says to leave this or to wait, or if it means something else" in note
    await chat.send(MAP, *_work("map.py"))
    assert "seems to name" not in chat.asked()[0]


@pytest.mark.parametrize("own_list", [False, True], ids=["no list", "a list of its own"])
@pytest.mark.parametrize("message", OTHERS)
async def test_a_step_the_message_does_not_ask_for_is_from_before(
    chat: Chat, message: str, own_list: bool
) -> None:
    """The agent was told of it and says that the goal is met: that is its answer."""
    began, done = [listed(("Green page", status)) for status in ("in_progress", "done")]
    work = _work("page.py")
    ended = await chat.send(message, *([began, work[0], done, *work[1:]] if own_list else work))
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])
    assert (FOOTER, "pending") in chat.steps()
    # Named once, like any other.
    ended = await chat.send(MAP, *_work("map.py"))
    assert _ended(ended) == ("checked", [], [])


@pytest.mark.parametrize(
    "answer", [listed((FOOTER, "pending", "Not yet, they said")), listed((FOOTER, "pending"))]
)
async def test_a_step_sent_again_as_still_to_do_is_left_alone(chat: Chat, answer: Script) -> None:
    """That is an answer to the note too: the agent is not sent to a step it was free to leave."""
    ended = await chat.send(OTHERS[0], *_work("page.py", answer, MET, shell(BUILD), MET))
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])
    assert not any("still open (" in note for note in chat.asked())


@pytest.mark.parametrize("message", ["Make it dark green, and then finish the rest.", BOTH])
async def test_what_it_begins_with_after_the_note_is_its_own_with_the_rest(
    chat: Chat, message: str
) -> None:
    """The message asks for it: the agent is held to the steps it takes up."""
    map_ = TaskListItem(content="Draw the map")
    await set_task_list(chat.session, [chat.session.task_list[0], map_])
    begins = listed((FOOTER, "in_progress"), ("Draw the map", "pending"))
    first = [write(path="footer.py"), listed((FOOTER, "done"), ("Draw the map", "pending"))]
    then = [write(path="map.py"), listed((FOOTER, "done"), ("Draw the map", "done"))]
    script = [begins, *first, say("The footer is there."), *then, say("All of it."), shell(BUILD)]
    ended = await chat.send(message, *_work("page.py", *script, MET))
    assert "2. Draw the map" in chat.asked()[1]
    assert _ended(ended) == ("checked", [], [])


@pytest.mark.parametrize(
    ("answers", "unclear"),
    [(SILENT, False), ([say("I left the footer as it was.")] * 3, True)],
    ids=["no answer", "no clear answer"],
)
async def test_without_that_answer_it_counts(
    chat: Chat, answers: list[Script], unclear: bool
) -> None:
    ended = await chat.send(BOTH, *_work("page.py", *answers))
    left = [need for need in named(ended) if need[0] != "unclear"]
    assert (ended.outcome, left, left_before(ended)) == ("unchecked", [("left", FOOTER)], [WAITS])
    assert (len(named(ended)) == 2) is unclear
    # It was this job's: another one names it as from before.
    ended = await chat.send(MAP, *_work("map.py"))
    assert OPEN in left_before(ended)


async def test_once_it_is_done_nothing_is_left_of_it(chat: Chat) -> None:
    script = [write(path="footer.py"), listed((FOOTER, "done")), say("Both are there.")]
    ended = await chat.send(BOTH, *_work("page.py", *script, shell(BUILD), MET))
    assert _ended(ended) == ("checked", [], [WAITS])


async def test_what_the_message_names_is_a_need_of_this_job(chat: Chat) -> None:
    """The person asks for it, and the agent says that it still needs them for it."""
    needs = say(f"Goal: needs the user, {LOGIN}")
    ask = "Put the delivery page behind the login of the shop, for our customers."
    ended = await chat.send(ask, *_work("page.py", needs, needs))
    assert (ended.outcome, named(ended)) == ("needs_you", [WAITS])


async def test_what_it_does_not_name_is_none(chat: Chat) -> None:
    needs = say(f"Goal: needs the user, {LOGIN}")
    ended = await chat.send(MAP, *_work("page.py", needs))
    assert _ended(ended) == ("checked", [], [OPEN, WAITS])


@pytest.mark.parametrize(
    ("message", "step", "names"),
    [
        (BOTH, FOOTER, True),
        ("Is the footer any good?", FOOTER, False),
        ("Use the login of the shop.", LOGIN, True),
        ("The login is: anna", LOGIN, False),
        ("Please write footers.", FOOTER, False),
        # What a dash, a comma or a bracket sets apart only explains the step.
        ("Here is the new phone number.", "the new phone number, which only you have", True),
        ("Here is the new phone number.", "the new phone number — only you have it", True),
        ("Here is the new phone number.", "The new phone number (you get it on Monday)", True),
        ("Here is the new phone.", "the new phone number, which only you have", False),
        ("Test the check-out.", "3. Test the check-out", True),
        ("Do it all.", "- of the", False),
        ("Do it all.", "", False),
    ],
)
def test_the_words_of_a_step_name_it(message: str, step: str, names: bool) -> None:
    assert task_list.names_step(message, step) is names


@pytest.mark.parametrize(
    ("message", "step", "shares"),
    [
        ("I've put the photos there.", "Photo of the shop", True),
        ("Die Nummer ist 0123 45.", "Neue Telefonnummer", True),
        ("La foto ya est\u00e1 en la carpeta.", "Foto de la tienda", True),
        ("I've added you now, try again.", "Access to the server", False),
        ("Schreib die Seite mit dem Weg.", "Die Nummer der Firma", False),
        # Three letters are enough for a name, and small words are none.
        ("The API key is in .env now.", "API key for the map", True),
        ("The PDF is in the folder now.", "PDF of the menu", True),
        ("Der Key steht jetzt in .env.", "API-Key f\u00fcr die Karte", True),
        ("Give the monkey a hat.", "Key for the map", False),
        ("Put the new date in.", "The new phone number", False),
        ("Escribe un folleto para la tienda.", "Contrase\u00f1a para el correo", False),
        ("Schreib einen Text \u00fcber uns.", "Einen Zugang f\u00fcr den Server", False),
        ("Make your headline dark green.", "Logo for your shop", False),
    ],
)
def test_a_message_that_may_bring_what_a_step_waits_for(
    message: str, step: str, shares: bool
) -> None:
    assert task_list.shares_word(message, step) is shares


def test_a_long_line_from_before_is_cut_like_the_rest() -> None:
    before = [TurnNeed(kind="open", text=f"Step {n}") for n in range(7)]
    ended = TurnComplete(
        session_id="s", tokens=0, cost=0, tier="brain", duration=0, outcome="checked", seq=1
    )
    line = ending_of(ended.model_copy(update={"before": before}))
    assert line is not None and line.endswith("Step 4 is still open; and 2 more.")


# ── Named with the rest (TD-5605) ────────────────────────────────────────

THREE = ("Write the header", FOOTER, "Write the menu")


def _header(status: str) -> Script:
    """The whole list, with only the header moved on."""
    return listed(*((name, status if name == THREE[0] else "pending") for name in THREE))


@pytest.mark.parametrize(
    ("message", "outcome", "left"),
    [
        ("Write the header and then finish the rest.", "needs_you", 2),
        ("Write the header, then do everything else on the list too.", "needs_you", 2),
        ("Write the header.", "checked", 0),
        ("Write the header and leave the rest for now.", "checked", 0),
    ],
)
async def test_the_rest_is_asked_for_too(
    project: Path, message: str, outcome: str, left: int
) -> None:
    chat = Chat(project)
    await set_task_list(chat.session, [TaskListItem(content=name) for name in THREE])
    ended = await chat.send(
        message,
        *[_header("in_progress"), write(path="header.py"), shell(BUILD), _header("done")],
        *[say("Yes, the check passed."), shell(BUILD), *met("It is there.", 8)],
    )
    others = [("open", name) for name in THREE[1:]]
    assert (ended.outcome, named(ended)) == (outcome, others[:left])
    assert left_before(ended) == others[left:]
    await chat.close()


@pytest.mark.parametrize(
    ("message", "rest"),
    [
        ("Write the header, and the other steps.", True),
        ("Do the footer first, then the remaining items.", True),
        ("Write the header. Then finish what\u2019s left.", True),
        ("Haz el header y luego todo lo que falta.", True),
        ("Haz el pie y despu\u00e9s el resto.", True),
        ("Write the header, the rest can wait.", False),
        ("Write the header and the rest stays as it is.", False),
        ("Write the header like the rest of the page.", False),
        ("Write the header and the rest of the page.", False),
        ("Write the header, but do not do the rest.", False),
        ("Escribe el pie, lo dem\u00e1s puede esperar.", False),
    ],
)
def test_the_words_for_the_rest(message: str, rest: bool) -> None:
    assert asks_for_the_rest(message) is rest
