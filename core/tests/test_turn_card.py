"""The card that ends a turn: one title and at most one plain sentence (TD-5607).

Every row of the table, the sentence that is made of the agent's own words, and what the
card must never show: a step's name, the goal, or a reason of the app's own.
"""

# ruff: noqa: RUF001

from __future__ import annotations

from typing import Any

import pytest

from tstd.alert_text import message_for
from tstd.goal_end import NEVER_MADE, NO_ANSWER, WRITE_WHEN_READY
from tstd.protocol import (
    GoalCheck,
    HeldAsk,
    Question,
    QuestionOption,
    TaskListItem,
    TurnCard,
    TurnComplete,
    TurnNeed,
)
from tstd.turn_card import PLAN_READY, TITLES, below_title, card_line, make_card, one_sentence
from tstd.unmerged import UNMERGED

ASK = "Which phone number should be on the page?"
NAME = "Refactor the parser"  # a step's name: no card ever has it
RED = "exited with code 1"
LEFT = 'Some of it is left. Write "continue" to go on.'
MISSING = "The agent said it is not there"


def need(kind: Any, text: str = NAME, reason: str | None = None) -> TurnNeed:
    return TurnNeed(kind=kind, text=text, reason=reason)


def said(card: TurnCard | None) -> str:
    """The card as a person reads it."""
    if card is None:
        return "no card"
    more = {0: None, 1: "1 more thing"}.get(card.more, f"{card.more} more things")
    return " | ".join(filter(None, (TITLES[card.state], card.line, more)))


def blocked(*steps: dict[str, str]) -> tuple[list[TurnNeed], list[TaskListItem]]:
    """Blocked steps as the ending names them, and as they stand on the list."""
    items = [
        TaskListItem(content=f"{NAME} {n}", status="blocked", note=MISSING, **step)
        for n, step in enumerate(steps, 1)
    ]
    return [need("blocked", item.content, MISSING) for item in items], items


def goal(answer: Any, reason: str | None = None, *, waits: bool = False) -> GoalCheck:
    return GoalCheck(session_id="s", scope="goal", answer=answer, reason=reason, waits=waits, seq=1)


#: The table: what ended how, and what the person reads. In the order in which it wins.
ROWS: list[tuple[str, str | None, list[TurnNeed], list[TurnNeed], GoalCheck | None, str]] = [
    (
        "a question in the goal line only",
        "needs_you",
        [need("blocked")],
        [],
        goal("needs_user", "which phone number should be on the page?"),
        f"Needs you | {ASK}",
    ),
    (
        "no goal",
        "needs_you",
        [need("goal")],
        [],
        None,
        "Needs you | What should be ready at the end?",
    ),
    (
        "not met, in the agent's words",
        "needs_you",
        [need("open")],
        [],
        goal("not_closer", "the prices are missing on the drinks page"),
        "Not finished | The prices are missing on the drinks page.",
    ),
    (
        "met, and something named as not done",
        "unchecked",
        [need("unclear", "the prices")],
        [],
        goal("not_sure", "the prices"),
        "Not finished | The prices.",
    ),
    (
        "what was named is longer than its short form",
        "unchecked",
        [need("unclear", "the prices of a…", "the prices of all the drinks")],
        [],
        None,
        "Not finished | The prices of all the drinks.",
    ),
    (
        "a test fails",
        "needs_you",
        [need("check", "make test", RED)],
        [],
        None,
        "Not finished | A test still fails, so it may not work.",
    ),
    (
        "a test fails, and only another one passed since",
        "unchecked",
        [need("unsettled", "make test", RED)],
        [],
        goal("closer"),
        "Not finished | A test still fails, so it may not work.",
    ),
    (
        "an item in words that the done-check refused",
        "needs_you",
        [need("check", "The page has prices", "There are none")],
        [],
        None,
        "Not finished | A test still fails, so it may not work.",
    ),
    (
        '"Continue", and the old test fails again',
        None,
        [],
        [need("check", "make test", RED)],
        None,
        "Not finished | An older test still fails.",
    ),
    (
        "a conflict",
        "unchecked",
        [need("left", "notes.md", UNMERGED)],
        [],
        None,
        "Not finished | notes.md exists in two versions that must become one.",
    ),
    (
        "conflicts in several files",
        "unchecked",
        [need("left", "notes.md, menu.html and 2 more", UNMERGED)],
        [],
        None,
        "Not finished | Some files exist in two versions that must become one.",
    ),
    (
        "a conflict from before, beside a job that is done",
        "checked",
        [],
        [need("left", "notes.md", UNMERGED)],
        None,
        "Not finished | notes.md exists in two versions that must become one.",
    ),
    (
        '"Continue", and the conflict is still there',
        None,
        [],
        [need("left", "notes.md", UNMERGED)],
        None,
        "Not finished | notes.md exists in two versions that must become one.",
    ),
    (
        "a file never written",
        "unchecked",
        [need("left", "menu.html", NEVER_MADE)],
        [],
        goal("not_sure", f"{NEVER_MADE}: menu.html"),
        "Not finished | menu.html was never written.",
    ),
    (
        "steps are open",
        "needs_you",
        [need("open"), need("open")],
        [],
        None,
        f"Not finished | {LEFT}",
    ),
    ("a step was left out", "unchecked", [need("left")], [], None, f"Not finished | {LEFT}"),
    (
        "a step fell short",
        "unchecked",
        [need("short", reason="Not sure: no")],
        [],
        None,
        f"Not finished | {LEFT}",
    ),
    (
        "not met without a word of what is missing",
        "needs_you",
        [need("open")],
        [],
        goal("not_closer"),
        f"Not finished | {LEFT}",
    ),
    (
        "blocked, and no words",
        "needs_you",
        [need("blocked", reason=MISSING)],
        [],
        None,
        "Not finished | One part could not be done here.",
    ),
    (
        "it waits, in the goal line only",
        "needs_you",
        [need("blocked")],
        [],
        goal("needs_user", "the third measurement ends at about 3 AM", waits=True),
        "Waiting | The third measurement ends at about 3 AM.",
    ),
    (
        "it waits, and does not say for what",
        "needs_you",
        [need("blocked")],
        [],
        goal("needs_user", "", waits=True),
        f"Waiting | {WRITE_WHEN_READY}",
    ),
    (
        "a file changed after the test",
        "unchecked",
        [need("changed", "rents.xlsx")],
        [],
        None,
        "Done, not checked | rents.xlsx was changed after the last test.",
    ),
    (
        "several changed after the test",
        "unchecked",
        [need("changed", "a.py, b.py and 3 more")],
        [],
        None,
        "Done, not checked | Files were changed after the last test.",
    ),
    (
        "a file with an and in its name",
        "unchecked",
        [need("changed", "bread and butter.md")],
        [],
        None,
        "Done, not checked | bread and butter.md was changed after the last test.",
    ),
    (
        "a test without a result",
        "unchecked",
        [need("unsettled", "make test", "was stopped before it ended")],
        [],
        None,
        "Done, not checked | The last test did not say whether it is right.",
    ),
    (
        "no word about the goal",
        "unchecked",
        [need("unclear", NO_ANSWER)],
        [],
        goal("unanswered"),
        "Done, not checked | Something may be missing, so please look it over.",
    ),
    (
        "no test at all",
        "unchecked",
        [],
        [],
        None,
        "Done, not checked | No test shows yet that it is right.",
    ),
    ("done", "checked", [], [], goal("closer"), "Done"),
    ("one part left out", "checked", [need("dropped")], [], None, "Done | One part was left out."),
    (
        "two parts left out",
        "checked",
        [need("dropped"), need("dropped")],
        [],
        None,
        "Done | Some parts were left out.",
    ),
    (
        "done, an older test fails",
        "checked",
        [],
        [need("check", "make test", RED)],
        None,
        "Done | An older test still fails.",
    ),
    (
        "done, an older test gave no result",
        "checked",
        [],
        [need("check", "make test", "gave no result: its exit code was hidden")],
        None,
        "Done",
    ),
    ("done, older steps are open", "checked", [], [need("open")], None, "Done"),
    ("a plain answer, older steps are open", None, [], [need("open")], None, "no card"),
    ("a plain answer", None, [], [], None, "no card"),
    (
        "a plain answer after an unclear end",
        None,
        [need("unclear", NO_ANSWER)],
        [],
        None,
        "no card",
    ),
]


@pytest.mark.parametrize("row", ROWS, ids=[row[0] for row in ROWS])
def test_each_ending_has_its_title_and_sentence(row: Any) -> None:
    _, outcome, needs, before, answer, wanted = row
    assert said(make_card(outcome, needs, before, answer)) == wanted


@pytest.mark.parametrize(
    ("steps", "beside", "wanted"),
    [
        ([{"ask": ASK}], [], f"Needs you | {ASK}"),
        (
            [{"ask": ASK}, {"ask": "Which day?"}, {"ask": "Who?"}],
            [],
            f"Needs you | {ASK} | 2 more things",
        ),
        ([{"ask": ASK}], [need("check", "make test", RED)], f"Needs you | {ASK} | 1 more thing"),
        ([{"ask": ASK}], [need("open")], f"Needs you | {ASK} | 1 more thing"),
        ([{"ask": ASK}, {}], [], f"Needs you | {ASK} | 1 more thing"),
        ([{"ask": ASK}, {"waits_for": "the parcel"}], [], f"Needs you | {ASK}"),
        ([{"ask": ASK}], [need("goal")], f"Needs you | {ASK} | 1 more thing"),
        (
            [{"ask": "I found two. Dr. Meyer wrote 12, the old card says 14. Which one is right?"}],
            [],
            "Needs you | I found two; Dr. Meyer wrote 12, the old card says 14; "
            "which one is right?",
        ),
        (
            [{"ask": "<one sentence to the user: the question they answer>"}],
            [],
            "Not finished | One part could not be done here.",
        ),
        (
            [{"waits_for": "the third measurement ends at about 3 AM"}],
            [],
            "Waiting | The third measurement ends at about 3 AM.",
        ),
        (
            [{"waits_for": "the bank's list"}, {"waits_for": "the parcel"}],
            [],
            "Waiting | The bank's list. | 1 more thing",
        ),
        ([{"waits_for": "the parcel"}], [need("open")], f"Not finished | {LEFT}"),
        (
            [{"waits_for": "the parcel"}, {}],
            [],
            "Not finished | One part could not be done here.",
        ),
    ],
)
def test_a_blocked_step_speaks_in_the_agents_words(
    steps: list[dict[str, str]], beside: list[TurnNeed], wanted: str
) -> None:
    needs, items = blocked(*steps)
    assert said(make_card("needs_you", [*needs, *beside], [], None, items)) == wanted


@pytest.mark.parametrize(
    ("steps", "answer", "wanted"),
    [
        ([{"waits_for": "the build ends"}], None, "Waiting | The build ends."),
        (
            [{"waits_for": "the build ends"}, {"waits_for": "the parcel"}],
            None,
            "Waiting | The build ends. | 1 more thing",
        ),
        ([{}], goal("needs_user", "the build, job-1", waits=True), "Waiting | The build, job-1."),
    ],
)
def test_it_says_what_it_waits_for_whether_or_not_that_wakes_the_agent(
    steps: list[dict[str, str]], answer: GoalCheck | None, wanted: str
) -> None:
    """TD-5602: when nothing wakes it, the button is for the person to press."""
    needs, items = blocked(*steps)
    made = make_card("needs_you", needs, [], answer, items, wakes=True)
    assert said(made) == wanted and made is not None and made.wakes
    alone = make_card("needs_you", needs, [], answer, items)
    assert said(alone) == wanted and alone is not None and not alone.wakes


def test_it_asks_to_be_written_to_only_where_nothing_is_named_and_nothing_wakes_it() -> None:
    needs, items = blocked({})
    waits = goal("needs_user", "", waits=True)
    assert said(make_card("needs_you", needs, [], waits, items)) == f"Waiting | {WRITE_WHEN_READY}"
    woken = make_card("needs_you", needs, [], waits, items, wakes=True)
    assert woken == TurnCard(state="waiting", line=None, wakes=True)
    # A step says it, and the goal line does not.
    needs, items = blocked({"waits_for": "the parcel"})
    assert said(make_card("needs_you", needs, [], waits, items)) == "Waiting | The parcel."


@pytest.mark.parametrize(
    ("says", "beside"), [({"ask": ASK}, []), ({"waits_for": "the build"}, [need("open")]), ({}, [])]
)
def test_only_a_card_that_waits_is_woken(says: dict[str, str], beside: list[TurnNeed]) -> None:
    needs, items = blocked(says)
    made = make_card("needs_you", [*needs, *beside], [], None, items, wakes=True)
    assert made is not None and made.state != "waiting" and not made.wakes


def test_the_steps_words_win_over_the_goal_lines() -> None:
    needs, items = blocked({"ask": ASK})
    made = make_card("needs_you", needs, [], goal("needs_user", "the number"), items)
    assert said(made) == f"Needs you | {ASK}"
    needs, items = blocked({"waits_for": "The list comes on Friday"}, {})
    waits = goal("needs_user", "the list", waits=True)
    assert said(make_card("needs_you", needs, [], waits, items)) == (
        "Not finished | One part could not be done here."
    )


def held(kind: Any, summary: str = "", question: str | list[str] = "") -> HeldAsk:
    """One thing that the chat held for the end (TD-5593)."""
    options = [QuestionOption(label="12"), QuestionOption(label="14")]
    several = [question] if isinstance(question, str) else question
    asked = [Question(question=one, options=options) for one in several if one]
    return HeldAsk(id="h", kind=kind, tool_name="t", summary=summary, questions=asked)


TWO = "I found two; which phone number should be on the page?"
MOVE = held("call", "Run `mv old.txt archive/`")


@pytest.mark.parametrize(
    ("asks", "needs", "answer", "wanted"),
    [
        ([MOVE], [], None, "Needs you | May the agent run mv old.txt archive/?"),
        (
            [MOVE, held("call", "Write a.txt"), held("plan", "Review the plan")],
            [],
            goal("closer"),
            "Needs you | May the agent run mv old.txt archive/? | 2 more things",
        ),
        (
            [held("import", "Read ~/notes.md")],
            [],
            None,
            "Needs you | May the agent read ~/notes.md?",
        ),
        ([held("question", "Two", f"I found two. {ASK}")], [], None, f"Needs you | {TWO}"),
        ([held("plan", "Review the plan")], [], None, f"Needs you | {PLAN_READY}"),
        # One number everywhere (W3B-7): count held entries, matching asks_waiting and the list.
        (
            [held("question", "Which day? (+2 more)", ["Which day?", "At what time?", "Who?"])],
            [],
            None,
            "Needs you | Which day?",
        ),
        (
            [MOVE, held("question", "Which day? (+1 more)", ["Which day?", "At what time?"])],
            [],
            None,
            "Needs you | May the agent run mv old.txt archive/? | 1 more thing",
        ),
        # The step that waits for the yes, and the goal line that says so, are the same thing.
        (
            [MOVE],
            [need("blocked")],
            goal("needs_user", "a yes to moving the photo"),
            "Needs you | May the agent run mv old.txt archive/?",
        ),
        (
            [MOVE],
            [need("check", "make test", RED)],
            None,
            "Needs you | May the agent run mv old.txt archive/?",
        ),
    ],
)
def test_what_was_held_for_the_end_is_asked_first(
    asks: list[HeldAsk], needs: list[TurnNeed], answer: GoalCheck | None, wanted: str
) -> None:
    """Without it, a job whose only open end is a yes read "Done, not checked" (TD-5593)."""
    needs = [need("ask", "Run `mv old.txt archive/`"), *needs]
    assert said(make_card("needs_you", needs, [], answer, held=asks)) == wanted


SEND = "Approve the shell prompt so I can send the letter."


@pytest.mark.parametrize(
    ("asks", "steps", "more"),
    [
        # One thing to press: the steps wait for it, or for each other (W2C-3).
        ([MOVE], [{"ask": SEND}], 0),
        ([MOVE], [{"ask": SEND}, {"waits_for": "The rate from step 1."}, {"ask": SEND}], 0),
        ([MOVE], [{"ask": "Ready then? Approve it.", "waits_for": "Step 2."}, {}], 0),
        # Three to press, however much alike they are.
        ([MOVE, MOVE, MOVE], [{"ask": SEND}, {"ask": SEND}, {"ask": SEND}], 2),
    ],
)
def test_the_card_counts_what_the_person_can_press(
    asks: list[HeldAsk], steps: list[dict[str, str]], more: int
) -> None:
    names = [f"Step {at}" for at in range(len(steps))]
    items = [
        TaskListItem.model_validate({"content": name, "status": "blocked", "note": "x", **step})
        for name, step in zip(names, steps, strict=True)
    ]
    needs = [*(need("blocked", name) for name in names), need("ask", "Run `mv old.txt archive/`")]
    card = make_card("needs_you", needs, [], goal("needs_user", SEND), items, asks)
    assert card is not None
    assert (card.line, card.more) == ("May the agent run mv old.txt archive/?", more)


def test_held_card_more_matches_entry_count_for_multi_question_ask() -> None:
    """TurnCard.more counts held entries, not sub-questions inside one ask_user entry (W3B-7)."""
    from types import SimpleNamespace

    from tstd.held_asks import HeldAsks

    multi = held("question", "Which color? (+2 more)", ["Which color?", "Which size?", "Font?"])
    for waiting in ([multi], [multi, MOVE]):
        card = make_card("needs_you", [], [], held=waiting)
        assert card is not None
        assert 1 + card.more == len(waiting)
        assert card.more == len(waiting) - 1
        assert HeldAsks.need(SimpleNamespace(waiting=waiting)) is not None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("outcome", "asks", "wanted"),
    [
        ("checked", [], "Done | The agent wrote no answer."),
        ("unchecked", [], "Done, not checked | The agent wrote no answer."),
        ("needs_you", [MOVE], "Needs you | May the agent run mv old.txt archive/?"),
    ],
)
def test_a_job_without_an_answer_says_so_when_it_is_done(
    outcome: str, asks: list[HeldAsk], wanted: str
) -> None:
    """Never "Done" over an empty reply (TD-5612). What the person must do comes first."""
    assert said(make_card(outcome, [], [], held=asks, answered=False)) == wanted


def test_steps_that_need_the_same_thing_ask_for_one() -> None:
    blocked: dict[str, Any] = {"status": "blocked", "ask": "Which rate should I take?"}
    items = [TaskListItem.model_validate({"content": name, **blocked}) for name in ("A", "B")]
    other = TaskListItem.model_validate(
        {"content": "C", "status": "blocked", "ask": "Who signs it?"}
    )
    needs = [need("blocked", item.content) for item in (*items, other)]
    assert said(make_card("needs_you", needs[:2], [], None, items)) == (
        "Needs you | Which rate should I take?"
    )
    assert said(make_card("needs_you", needs, [], None, [*items, other])) == (
        "Needs you | Which rate should I take? | 1 more thing"
    )


def test_a_long_command_is_cut_on_the_card() -> None:
    card = make_card("needs_you", [need("ask")], [], held=[held("call", "Run " + "x" * 900)])
    assert card is not None and card.line is not None
    assert len(card.line) < 230 and card.line.endswith("x\u2026?")


def test_no_card_names_a_step_or_gives_a_reason_of_the_app() -> None:
    for name, outcome, needs, before, answer, _ in ROWS:
        shown = said(make_card(outcome, needs, before, answer))
        for word in (NAME, RED, MISSING, NO_ANSWER, NEVER_MADE, UNMERGED, "make test", "goal"):
            assert word not in shown, name


@pytest.mark.parametrize("row", ROWS, ids=[row[0] for row in ROWS])
def test_an_alert_a_receipt_and_the_command_line_say_the_same(row: Any) -> None:
    _, outcome, needs, before, answer, _ = row
    ended = TurnComplete(
        session_id="s", seq=1, tokens=1, cost=0, tier="brain", duration=1, outcome=outcome
    )
    card = make_card(outcome, needs, before, answer)
    event = ended.model_copy(update={"needs": needs, "before": before, "card": card})
    if card is None:
        assert message_for(event) == "Turn complete: The agent finished a turn"
        assert (below_title(event), card_line(event.model_dump())) == ("", None)
        return
    title, below = TITLES[card.state], below_title(event)
    assert (
        message_for(event)
        == card_line(event.model_dump())
        == ": ".join(filter(None, [title, below]))
    )
    assert below.startswith(card.line or "")


@pytest.mark.parametrize(
    ("words", "wanted"),
    [
        # W2B-1: a dash, "but" or a second sentence can turn it round, so all of it stays.
        (
            "The page works on the desktop — but the form on the phone sends nothing",
            "The page works on the desktop — but the form on the phone sends nothing.",
        ),
        (
            "Everything is there — except the photo of the garden",
            "Everything is there — except the photo of the garden.",
        ),
        (
            "The table is done. The totals are still wrong.",
            "The table is done; the totals are still wrong.",
        ),
        (
            "The new phone number — only you can supply it, and I must not make one up.",
            "The new phone number — only you can supply it, and I must not make one up.",
        ),
        (
            "Three rooms are free from 3. Mai to 5. Mai. Which one?",
            "Three rooms are free from 3. Mai to 5. Mai; which one?",
        ),
        ("tienda.jpg is not in the folder", "tienda.jpg is not in the folder."),
        (
            "Dr. Meyer has to sign the letter. Then I send it.",
            "Dr. Meyer has to sign the letter; then I send it.",
        ),
        ("the new phone number", "The new phone number."),
        ("Send me the photo (e.g. a.jpg). Thanks.", "Send me the photo (e.g. a.jpg); Thanks."),
        (ASK, ASK),
        (
            "Put `tienda.jpg` into the folder. I link it already.",
            "Put tienda.jpg into the folder; I link it already.",
        ),
        (
            "„Was nun?“ steht im Titel. Soll das so bleiben?",
            "„Was nun?“ steht im Titel; soll das so bleiben?",
        ),
        (
            "“We open … soon” is on the sign. Is that right?",
            "“We open … soon” is on the sign; is that right?",
        ),
        (
            "Dr. Meyer wrote 12, the old card says 14. Which one is right?",
            "Dr. Meyer wrote 12, the old card says 14; which one is right?",
        ),
        (
            "Im 2. Stock fehlt ein Bild. Schick es mir.",
            "Im 2. Stock fehlt ein Bild; schick es mir.",
        ),
        (
            "Pay the invoice of Acme Inc. before Friday",
            "Pay the invoice of Acme Inc. before Friday.",
        ),
        ("May 5 is taken. Will has the key.", "May 5 is taken; Will has the key."),
        # What follows a question stands in brackets: behind a semicolon it would be none.
        (
            "Which one, 2.1 or 2.2? I would take 2.2.",
            "Which one, 2.1 or 2.2? (I would take 2.2.)",
        ),
        ("¿Qué día abren? Falta en la página.", "¿Qué día abren? (Falta en la página.)"),
        ("Which color? Which size?", "Which color; which size?"),
        ("Which one — the red or the blue?", "Which one — the red or the blue?"),
        ("**Which one?**", "Which one?"),
        ("iPhone photos are missing", "iPhone photos are missing."),
        ("The sign says “We are open.”", "The sign says “We are open.”"),
        # W2B-5: the marks of Chinese, Japanese, Arabic, Hindi and Urdu.
        ("请选择用哪张照片。", "请选择用哪张照片。"),
        ("請求書はどちらの住所に送りますか？", "請求書はどちらの住所に送りますか？"),
        ("你想要哪个标题？照片我已经有了。", "你想要哪个标题？（照片我已经有了。）"),
        ("表格做好了。总数还是错的", "表格做好了；总数还是错的。"),
        ("أي صورة تريد؟", "أي صورة تريد؟"),
        ("الجدول جاهز. المجاميع خاطئة.", "الجدول جاهز؛ المجاميع خاطئة."),
        ("तालिका तैयार है। योग गलत है।", "तालिका तैयार है; योग गलत है।"),
        ("तालिका तैयार है", "तालिका तैयार है।"),
        ("تصویر نہیں ہے۔", "تصویر نہیں ہے۔"),
        ("Какое фото взять?", "Какое фото взять?"),
        ("two\nlines", "Two lines."),
        ("<what is missing>", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_the_sentence_is_one_and_leaves_nothing_out(words: str | None, wanted: str) -> None:
    assert one_sentence(words) == wanted


def test_a_long_sentence_is_not_cut() -> None:
    long = "Which of the " + "very " * 80 + "old photos should be on the page?"
    assert one_sentence(long) == long


OLD = "The old list says 3.50 for a bottle of water"
NEW = "The new one that came by mail on Friday says 3.90 for the same bottle"
SURE = "I looked at both of them twice and at the photo of the board too"


@pytest.mark.parametrize(
    ("words", "wanted"),
    [
        # The first stands there with what fits beside it, and "…" for the rest.
        (f"{OLD}. {NEW}. {SURE}.", f"{OLD}; t{NEW[1:]}…"),
        (f"{SURE * 3}. {OLD}.", f"{SURE * 3}…"),
        # One that asks is what the person has to answer: it is never the part left out.
        (f"{SURE}. {OLD}. {NEW}. Which one counts?", f"… {OLD}; t{NEW[1:]}; which one counts?"),
        (f"Which one counts? {OLD}. {NEW}. {SURE}.", f"Which one counts? ({OLD}; t{NEW[1:]}.) …"),
        (f"{SURE * 3}. Which one counts? {SURE * 3}.", "… Which one counts? …"),
    ],
)
def test_what_does_not_fit_is_marked(words: str, wanted: str) -> None:
    assert one_sentence(words) == wanted


def test_the_marks_of_other_languages_end_a_sentence_there_too() -> None:
    long = "照片我已经有了，文字也有了，两个都已经放在首页上。"
    assert (
        one_sentence(f"你想要哪个标题？{long * 9}")
        == f"你想要哪个标题？（{'；'.join([long[:-1]] * 6)}。） …"
    )


@pytest.mark.parametrize(
    ("event", "wanted"),
    [
        ({"card": None}, None),
        ({"card": None, "not_run": "Not run: npm run deploy"}, "Not run: npm run deploy"),
        ({"card": {"state": "done", "line": None, "more": 0}}, "Done"),
        ({"card": {"state": "needs_you", "line": ASK, "more": 0}}, f"Needs you: {ASK}"),
        (
            {"card": {"state": "needs_you", "line": ASK, "more": 2}},
            f"Needs you: {ASK} 2 more things.",
        ),
        (
            {"card": {"state": "done", "line": None, "more": 0}, "not_run": "Not run: make"},
            "Done. Not run: make",
        ),
        # An older engine has no card: its title alone, and none of its reasons.
        ({"outcome": "checked", "needs": [{"text": NAME}]}, "Done"),
        ({"outcome": "unchecked", "needs": [{"text": NAME}]}, "Done, not checked"),
        ({"outcome": "needs_you", "needs": [{"text": NAME}]}, "Needs you"),
        ({"outcome": None, "before": [{"text": NAME}]}, None),
    ],
)
def test_the_card_on_one_line(event: dict[str, Any], wanted: str | None) -> None:
    assert card_line(event) == wanted
