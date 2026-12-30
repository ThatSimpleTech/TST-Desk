"""For whom each piece of the agent's text is (TD-5607, ``quiet_reply.py``).

Every case is fed in pieces of every size: the same comes out as from the whole reply, and
every letter comes out once, on one side.
"""

from __future__ import annotations

import random
from collections import Counter
from time import process_time
from typing import Any

import pytest

from tstd.goal_end import read_goal
from tstd.quiet_reply import Asked, Pieces, QuietReply, said, sentences, sort_reply

#: The app asked at the job's end, and a report of 400 letters stands.
END = dict(goal=True, last_check=True, stands=400)
#: The same below a report of one short sentence.
SHORT = {**END, "stands": 18}
#: Name, how the reply is asked, the reply, whether calls came, whether it was cut, what the
#: person must read.
CASES: list[tuple[str, dict[str, bool], str, int, int, str]] = [
    (
        "report, then the line",
        dict(goal=True),
        "The menu is ready.\n\nGoal: met",
        0,
        0,
        "The menu is ready.",
    ),
    ("only the line", END, "Goal: met", 0, 0, ""),
    (
        "the line first, the report below it",
        dict(goal=True),
        "**Goal: met**\n\n---\n\n## The menu\nIt has three dishes.\nIt opens on Sunday.",
        0,
        0,
        "## The menu\nIt has three dishes.\nIt opens on Sunday.",
    ),
    (
        "the same at the job's end",
        END,
        "Goal: met\n\nThe disk is full, so nothing was saved.",
        0,
        0,
        "The disk is full, so nothing was saved.",
    ),
    (
        "the line first and last",
        dict(goal=True, step=True),
        "Goal: met\nThe menu is ready.\n\nGoal: met",
        0,
        0,
        "The menu is ready.",
    ),
    (
        "only the first line, not the second",
        dict(goal=True),
        "Goal: met\nGoal: met\nCrowd: 300",
        0,
        0,
        "Goal: met\nCrowd: 300",
    ),
    (
        "the line first, with nothing missing below it",
        dict(goal=True),
        "Goal: met\nNot done: nothing\nDone.",
        0,
        0,
        "",
    ),
    (
        "the line first, not alone on it",
        dict(goal=True),
        "Goal: met by Ana in minute 80\nCrowd: 300",
        0,
        0,
        "Goal: met by Ana in minute 80\nCrowd: 300",
    ),
    (
        "not met, above a report",
        dict(goal=True),
        "Goal: not met\n\nThe menu is ready.\n\n## Still open\nThe photo is missing.",
        0,
        0,
        "The menu is ready.\n\n## Still open\nThe photo is missing.",
    ),
    (
        "not met, above the list of what is missing",
        dict(goal=True),
        "Goal: not met\n- the photo\n- the price",
        0,
        0,
        "",
    ),
    (
        "the line first, and something is missing",
        dict(goal=True),
        "Goal: not met, the photo\nThe menu is ready.",
        0,
        0,
        "Goal: not met, the photo\nThe menu is ready.",
    ),
    (
        "the line first, nobody asked",
        dict(),
        "Goal: met\nThe menu is ready.",
        0,
        0,
        "Goal: met\nThe menu is ready.",
    ),
    ("round without a change", END, "Review round 1: all fine.\n\nGoal: met", 0, 0, ""),
    ("round, but it answers something else", END, "The disk is full.", 0, 0, "The disk is full."),
    (
        "needs the user",
        dict(goal=True),
        "The page is ready.\n**Goal:** needs the user, which phone number goes on it?",
        0,
        0,
        "The page is ready.",
    ),
    (
        "report with a goal line of its own, not asked",
        dict(),
        "Match report\nGoal: met\nCrowd: 300",
        0,
        0,
        "Match report\nGoal: met\nCrowd: 300",
    ),
    (
        "the same, asked, in the middle",
        dict(goal=True),
        "Match report\nGoal: met\nCrowd: 300\n\nGoal: met",
        0,
        0,
        "Match report\nGoal: met\nCrowd: 300",
    ),
    (
        "a line that only begins like it",
        dict(goal=True),
        "Goals of the match: 3\nGoalkeeper: Ana",
        0,
        0,
        "Goals of the match: 3\nGoalkeeper: Ana",
    ),
    (
        "cut in the middle of the line",
        dict(goal=True),
        "The menu is ready.\n\nGoal: not m",
        0,
        1,
        "The menu is ready.",
    ),
    (
        "stopped after one letter of it",
        dict(goal=True),
        "The menu is ready.\n\nG",
        0,
        1,
        "The menu is ready.\n\nG",
    ),
    (
        "step answer, then news",
        dict(step=True),
        "Yes, the build passed.\n\nThe page loads in one second.",
        1,
        0,
        "The page loads in one second.",
    ),
    (
        "a person's yes or no question",
        dict(),
        "Yes, it opens on the phone too.",
        0,
        0,
        "Yes, it opens on the phone too.",
    ),
    (
        "a correction, no file changed",
        END,
        "I read it again.\n\nNew reply:\nThe rents come to 421 euros, not 412.\n\nGoal: met",
        0,
        0,
        "The rents come to 421 euros, not 412.",
    ),
    (
        "the same, first line",
        END,
        "**New reply:**\n\nIt opens on Sunday.\nGoal: met",
        0,
        0,
        "It opens on Sunday.",
    ),
    (
        "new reply on one line",
        END,
        "New reply: the rents come to 421 euros\n\nGoal: met",
        0,
        0,
        "the rents come to 421 euros",
    ),
    (
        "words before new reply",
        END,
        "Here is the new reply:\nThe rents come to 421 euros.\nGoal: met",
        0,
        0,
        "The rents come to 421 euros.",
    ),
    (
        "new reply in Spanish",
        END,
        "Nueva respuesta:\nSon 421 euros.\nGoal: met",
        0,
        0,
        "Son 421 euros.",
    ),
    (
        "a button called New reply",
        END,
        "The New reply button works in all three browsers.\nGoal: met",
        0,
        0,
        "",
    ),
    (
        "the result comes only in the last check",
        SHORT,
        "This week: 1. Lamp (40), 2. Chair (31), 3. Desk (22).\n\nGoal: met",
        0,
        0,
        "This week: 1. Lamp (40), 2. Chair (31), 3. Desk (22).",
    ),
    (
        "a check told at length below a short report",
        SHORT,
        "I opened all three pages again and compared them with what you asked for.\nGoal: met",
        0,
        0,
        "",
    ),
    (
        "weighed in lines above the last one",
        END,
        "The menu is there, the hours are there, each page links back.\nGoal: met",
        0,
        0,
        "",
    ),
    (
        "what does not work, above the last line",
        END,
        "I tried once more: the site asks for a password.\n\nGoal: needs the user, the login",
        0,
        0,
        "I tried once more: the site asks for a password.",
    ),
    (
        "a warning in the last check",
        END,
        "One thing you should know: the notes give two prices.\n\nGoal: met",
        0,
        0,
        "One thing you should know: the notes give two prices.",
    ),
    (
        "a mistake owned up to",
        END,
        "I miscounted: it is 18 cards.\nGoal: met",
        0,
        0,
        "I miscounted: it is 18 cards.",
    ),
    (
        "what the user must give, asked in the line only",
        END,
        "Checked again, all fine.\nGoal: needs the user, which day is it?",
        0,
        0,
        "",
    ),
    (
        "the job made no file: the reply is the work",
        dict(END, made=False),
        "The cheapest is the Kalk, 3140 euros.\n\nGoal: met",
        0,
        0,
        "The cheapest is the Kalk, 3140 euros.",
    ),
    (
        "the same, beside calls",
        dict(END, made=False),
        "Checking once more before I close.",
        1,
        0,
        "",
    ),
    (
        "a new reply after a change",
        dict(END, changed=True),
        "I weighed it again.\n\nNew reply:\nThe page now has the prices too.\n\nGoal: met",
        0,
        0,
        "The page now has the prices too.",
    ),
    (
        "a change told without the mark",
        dict(END, changed=True),
        "The page now has the prices too.\n\nGoal: met",
        0,
        0,
        "The page now has the prices too.",
    ),
    ("Done. below the line", dict(goal=True), "Ready.\n\nGoal: met\nDone.", 0, 0, "Ready."),
    ("a rule below and above", dict(goal=True), "Ready.\n\n---\nGoal: met\n---", 0, 0, "Ready."),
    ("not done: nothing", dict(goal=True), "Ready.\nGoal: met\nNot done: nothing", 0, 0, "Ready."),
    (
        "in a code block of its own",
        dict(goal=True),
        "Ready.\n```\nGoal: met\n```",
        0,
        0,
        "Ready.\n```\nGoal: met\n```",
    ),
    (
        "behind a real code block",
        dict(goal=True),
        "Run it:\n```\npython3 menu.py\n```\n\nGoal: met",
        0,
        0,
        "Run it:\n```\npython3 menu.py\n```",
    ),
    (
        "behind a table",
        dict(goal=True),
        "|Day|Hours|\n|---|---|\n|Sat|9-13|\n\nGoal: met",
        0,
        0,
        "|Day|Hours|\n|---|---|\n|Sat|9-13|",
    ),
    (
        "what is needed as a list",
        dict(goal=True),
        "Ready.\nGoal: needs the user:\n- the phone number\n- the photo",
        0,
        0,
        "Ready.",
    ),
    ("the goal is met", dict(goal=True), "Ready.\nThe goal is met.", 0, 0, "Ready."),
    ("the goal is met, in Spanish", dict(goal=True), "Listo.\nObjetivo: cumplido", 0, 0, "Listo."),
    ("the goal is met, in German", dict(goal=True), "Fertig.\nZiel: erreicht", 0, 0, "Fertig."),
    (
        "behind a full stop",
        dict(goal=True),
        "The site is ready. Goal: met",
        0,
        0,
        "The site is ready. Goal: met",
    ),
    (
        "met the team",
        dict(goal=True),
        "See the notes. Goal: met the team on Monday",
        0,
        0,
        "See the notes. Goal: met the team on Monday",
    ),
    ("two lines", dict(goal=True), "Ready.\nGoal: not met, the photo\nGoal: met", 0, 0, "Ready."),
    (
        "waiting",
        dict(goal=True),
        "Two are measured.\nGoal: waiting, the third run until 3 AM",
        0,
        0,
        "Two are measured.",
    ),
    (
        "the form sent back",
        dict(goal=True),
        "Ready.\nGoal: needs the user, <one sentence to the user: the question they answer>",
        0,
        0,
        "Ready.",
    ),
    (
        "words behind met",
        dict(goal=True),
        "Ready.\n\nGoal: met, but the contact form sends no mail yet",
        0,
        0,
        "Ready.\n\nBut the contact form sends no mail yet",
    ),
    (
        "a question to the person",
        dict(step=True),
        "Not sure: do you mean the left or the right photo?",
        0,
        0,
        "Not sure: do you mean the left or the right photo?",
    ),
    (
        "yes, but",
        dict(step=True),
        "Yes, the login works now, but the mail server refuses your password",
        0,
        0,
        "But the mail server refuses your password",
    ),
    (
        "closer, nobody waited",
        dict(),
        "Closer! The left column is still too wide.",
        0,
        0,
        "Closer! The left column is still too wide.",
    ),
    (
        "two sentences on the first line",
        dict(step=True),
        "Yes, the build passed. The photo is still missing.",
        1,
        0,
        "The photo is still missing.",
    ),
    (
        "nothing else said, and files changed",
        dict(step=True, news=True),
        "Yes, I drew five of the pictures anew and they load.",
        0,
        0,
        "I drew five of the pictures anew and they load.",
    ),
    (
        "the same with the goal line below",
        dict(step=True, news=True, goal=True),
        "Yes, I drew five of the pictures anew and they load.\n\nGoal: met",
        0,
        0,
        "I drew five of the pictures anew and they load.",
    ),
    ("nothing else said, nothing changed", dict(step=True), "Yes, all links open.", 0, 0, ""),
    (
        "dots inside a quotation",
        dict(step=True),
        "Yes, line 17 says \u201csince 1987 \u2026 weddings\u201d and line 27 has the hours.",
        0,
        0,
        "",
    ),
    (
        "a number before the point",
        dict(step=True),
        "Yes, the hours stand on line 27. The photo is still missing.",
        1,
        0,
        "The photo is still missing.",
    ),
    (
        "a report's own last line",
        dict(goal=True),
        "Three goals fell.\nGoal: met by Ana in minute 80",
        0,
        0,
        "Three goals fell.\nGoal: met by Ana in minute 80",
    ),
    (
        "a step answer and the line",
        dict(step=True, goal=True),
        "Yes, all links open.\n\nThe menu is ready.\n\nGoal: met",
        0,
        0,
        "The menu is ready.",
    ),
    # What the trial's own streaming half got wrong.
    ("a rule and nothing else above", dict(goal=True), "---\nGoal: met", 0, 0, ""),
    (
        "bold, behind a full stop",
        dict(goal=True),
        "It is ready. **Goal: met**",
        0,
        0,
        "It is ready. **Goal: met**",
    ),
    (
        "in a code block with a language",
        dict(goal=True),
        "Ready.\n```text\nGoal: met\n```",
        0,
        0,
        "Ready.\n```text\nGoal: met\n```",
    ),
    (
        "inside a code block that holds more",
        dict(goal=True),
        "```\nRun it.\nGoal: met\n```",
        0,
        0,
        "```\nRun it.\nGoal: met\n```",
    ),
    (
        "an older answer behind a sentence",
        dict(goal=True),
        "Ready. Goal: not met, the photo\nGoal: met",
        0,
        0,
        "Ready. Goal: not met, the photo",
    ),
    ("the line twice", dict(goal=True), "Ready.\n\nGoal: met\n\nGoal: met", 0, 0, "Ready."),
    (
        "cut behind a full stop",
        dict(goal=True),
        "Ready. Goal: not m",
        0,
        1,
        "Ready. Goal: not m",
    ),
    ("new reply, and then only the line", END, "New reply:\nGoal: met", 0, 0, ""),
]


def _letters(text: str) -> Counter[str]:
    return Counter("".join(text.split()).casefold())


def _hidden(pieces: Pieces) -> str:
    return "".join(text for kind, text in pieces if kind == "think")


def _streamed(
    reply: str, asked: Asked, size: int, *, calls: bool = False, cut: bool = False
) -> Pieces:
    quiet = QuietReply(asked)
    out = [piece for i in range(0, len(reply), size) for piece in quiet.feed(reply[i : i + size])]
    out += quiet.close(calls=calls, cut=cut)
    assert quiet.shown == said(out)
    return out


@pytest.mark.parametrize(
    ("asked", "reply", "calls", "cut", "wanted"),
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_what_the_person_reads(
    asked: dict[str, bool], reply: str, calls: int, cut: int, wanted: str
) -> None:
    how = Asked(**asked)
    whole = sort_reply(reply, how, calls=bool(calls), cut=bool(cut))
    assert said(whole).strip() == wanted
    for size in range(1, len(reply) + 1):
        out = _streamed(reply, how, size, calls=bool(calls), cut=bool(cut))
        assert said(out).strip() == wanted, size
        assert _letters(said(out) + _hidden(out)) == _letters(reply), size


#: Pieces of replies that lie close to each other in what they mean.
_PARTS = (
    *("Goal: met", "Goal: not met, the photo", "Goal: needs the user:", "- the phone number"),
    *("**Goal:** met", "Goal: met, but the form sends no mail yet", "Goal: waiting, the run"),
    *(
        "The goal is met.",
        "Goal",
        "Goal: ",
        "Goal: 3 units per hour",
        "Goalkeeper: Ana",
        "goal met",
    ),
    *("Goal: met by Ana in minute 80", "Not done: nothing", "Not done: the photo", "Done.", "---"),
    *("```", "```text", "~~~", "New reply:", "**New reply:**", "The New reply button works.", ""),
    *("Yes, the build passed.", "Not sure: which photo?", "Yes, it works, but the mail does not"),
    *(
        "The page is ready.",
        "The page is ready. Goal: met",
        "One. Two; three: ",
        "|a|b|",
        "  ",
        "> x",
    ),
    *("I was wrong about the price.", "No. 3 is done. Goal: needs the user, which day?", "**"),
    *("Step 2 of 2 is done and the goal is reached.", "All steps are done. The photo is old."),
    *("How each item was checked:", "- The hours: confirmed by a fresh look.", "- 1. Lamp"),
)


#: An answer about the goal that may stand alone on the first line, above a report.
_ALONE = (
    "Goal: met",
    "**Goal: met**",
    "> Goal: met.",
    "goal met",
    "Goal: not met",
    "Goal: waiting",
)


#: The app asked at the job's end, and the reply is the report (TD-5594), or one came before it.
AT_END = dict(goal=True, at_end=True)
_NEEDS = "\n\nGoal: needs the user, the new phone number"
_HOURS = (
    "The hours are in the footer. The old number rings at another shop, so I left a gap for yours."
)
#: Name, how the reply is asked, the reply, what the person must read of it (TD-5612).
FOR_THEM: list[tuple[str, dict[str, bool | int], str, str]] = [
    # What they need to decide stays, also beside words about a check.
    (
        "one word about a check",
        END,
        f"{_HOURS} I checked both.{_NEEDS}",
        f"{_HOURS} I checked both.",
    ),
    (
        "with the goal named in it",
        END,
        f"The goal is met except for the number: only you have it.{_NEEDS}",
        "The goal is met except for the number: only you have it.",
    ),
    (
        "what is missing, told as checked",
        END,
        "I checked the mail again: it bounces.\n\nGoal: not met, the mail does not arrive",
        "I checked the mail again: it bounces.",
    ),
    (
        "what it waits for",
        END,
        "The build passed its tests and is still uploading.\n\nGoal: waiting, the upload",
        "The build passed its tests and is still uploading.",
    ),
    (
        "one item of a list of checks",
        END,
        "Review round 1, each item checked again:\n- The hours: confirmed in the page.\n"
        f"- The number: not there, only you have it.\n- The photo: verified, unchanged.{_NEEDS}",
        "- The number: not there, only you have it.",
    ),
    (
        "beside a line of progress",
        END,
        f"Step 2 of 3 is done.\n{_HOURS}\nAll other steps are done.{_NEEDS}",
        _HOURS,
    ),
    (
        "news in a longer check of a job that is met",
        SHORT,
        "I compared the page with your notes again.\nNot done: the prices are made up, "
        "please put in your own.\n\nGoal: met",
        "I compared the page with your notes again.\nNot done: the prices are made up, "
        "please put in your own.",
    ),
    (
        "news without a word to them",
        SHORT,
        "I compared the page with the notes again.\nThe prices are made up, not the shop's own.\n\n"
        "Goal: met",
        "The prices are made up, not the shop's own.",
    ),
    # Progress talk goes, in a job of one step as in one with a review.
    (
        "one step",
        AT_END,
        "The copy is copy.txt, next to the plan.\n\nStep 1 of 1 is done and the goal is reached: "
        "the request asked for a copy of the plan, so nothing is missing.\n\nGoal: met",
        "The copy is copy.txt, next to the plan.",
    ),
    (
        "above the report",
        AT_END,
        "All three steps are done.\n\nThe menu has 18 dishes.\n\nGoal: met",
        "The menu has 18 dishes.",
    ),
    ("nothing else", AT_END, "Both items on the list are done. Nothing is missing.\nGoal: met", ""),
    (
        "Spanish",
        AT_END,
        "La copia es copia.txt.\nEl objetivo est\u00e1 cumplido y no falta nada.\n\nGoal: met",
        "La copia es copia.txt.",
    ),
    (
        "German",
        AT_END,
        "Die Kopie hei\u00dft kopie.txt.\nSchritt 1 von 1 ist fertig.\n\nGoal: met",
        "Die Kopie hei\u00dft kopie.txt.",
    ),
    # The same when the app has asked about a step alone, which is no other question to them.
    (
        "behind the answer about a step",
        dict(step=True),
        "Yes, the page opens. I compared it with the request and nothing is missing.",
        "",
    ),
    (
        "below the answer about a step, around the work",
        dict(step=True),
        "Closer, keep: it opens.\n\nThe page is page.html.\n\nStep 2 of 3 is done.",
        "The page is page.html.",
    ),
    (
        "without an answer about the step",
        dict(step=True),
        "Step 2 of 3 is done.\n\nThe page is page.html.",
        "The page is page.html.",
    ),
    (
        "they asked meanwhile how far it is",
        dict(step=True, wrote=True),
        "Step 2 of 3 is done.",
        "Step 2 of 3 is done.",
    ),
    # What only sounds like it is the report's own.
    *(
        (f"kept: {text[:40]}", AT_END, f"{text}\n\nGoal: met", text)
        for text in (
            "All five steps are done, but the mail does not arrive.",
            "The club's goal is met: 500 euros came in. The list of givers is in givers.md.",
            "Step 3 is the slow one: the dough rests for an hour.",
            "All tasks are done? Not in Ben's list: he has two left.",
            "I checked the total again: 119 euros.",
            "```\nStep 1 of 2 is done.\n```",
            "## All steps are done\nThe page is page.html.",
            "How each item was checked:\n- The hours: confirmed by the sign.",
        )
    ),
    *(
        (f"kept beside a step: {text[:40]}", dict(step=True), text, text)
        for text in (
            "Step 2 of 3 is done, but the mail does not arrive.",
            "I checked the total again: 119 euros.",
        )
    ),
    # Somebody spoke after the app's question: the rest of the reply is for them.
    (
        "a new report after a call that is held",
        dict(goal=True, spoken=True, at_end=True, stands=80),
        "New reply:\nThe push waits for your yes.\n\nGoal: needs the user, a yes to the push",
        "The push waits for your yes.",
    ),
    (
        "an answer to them, told as checked",
        dict(goal=True, spoken=True, at_end=True, stands=80),
        "I checked the total again: 119 euros.\n\nGoal: met",
        "I checked the total again: 119 euros.",
    ),
    # In a turn where the app has not asked, a bare "Goal: met" belongs to a text they wanted.
    (
        "a form that ends so",
        dict(goal=True, earlier=True),
        "Copy this line to the end of each report:\n\nGoal: met",
        "Copy this line to the end of each report:\n\nGoal: met",
    ),
    (
        "a form that begins so",
        dict(goal=True, earlier=True),
        "Goal: met\n\nThat is the line you asked for.",
        "Goal: met\n\nThat is the line you asked for.",
    ),
    (
        "out of habit, with a need",
        dict(goal=True, earlier=True),
        "I need the day.\n\nGoal: needs the user, which day is it?",
        "I need the day.",
    ),
]


@pytest.mark.parametrize(
    ("asked", "reply", "read"), [row[1:] for row in FOR_THEM], ids=[row[0] for row in FOR_THEM]
)
def test_what_they_need_stays_and_talk_of_progress_goes(
    asked: dict[str, Any], reply: str, read: str
) -> None:
    whole = sort_reply(reply, Asked(**asked))
    assert said(whole).strip() == read
    # No letter is lost, and none is told twice.
    assert _letters(said(whole) + _hidden(whole)) == _letters(reply)
    for size in (1, 7, 400):
        assert said(_streamed(reply, Asked(**asked), size)).strip() == read


_FLAGS = ("step", "goal", "last_check", "changed", "at_end", "spoken", "earlier")


def test_a_streamed_reply_is_sorted_like_the_whole_one() -> None:
    """Made-up replies of all of these, in pieces of any size."""
    draw = random.Random(5607)
    for n in range(6000):
        lines = draw.choices(_PARTS, k=draw.randint(1, 6))
        if n % 3 == 0:
            lines = [draw.choice(_ALONE), *lines]
        reply = "".join(line + draw.choice(("\n", "\n", "\n\n", " ")) for line in lines)
        reply = reply if draw.random() < 0.3 else reply.rstrip()
        flags = {name: draw.random() < 0.5 for name in _FLAGS}
        flags["stands"] = draw.choice((0, 18, 400))
        news = dict(made=draw.random() < 0.7, news=draw.random() < 0.5, wrote=n % 4 == 1)
        asked = Asked(**flags, **news)
        calls, cut = draw.random() < 0.3, draw.random() < 0.3
        whole = sort_reply(reply, asked, calls=calls, cut=cut)
        size = draw.choice((1, 2, 3, 5, 8, 13, 40))
        out = _streamed(reply, asked, size, calls=calls, cut=cut)
        case = (n, reply, asked, calls, cut, size)
        assert said(out).split() == said(whole).split(), case
        assert _letters(said(out) + _hidden(out)) == _letters(reply), case
        assert [kind for kind, _ in out].count("new") == [k for k, _ in whole].count("new"), case


_BELOW = "The menu is ready.\nIt opens on Sunday."


@pytest.mark.parametrize("size", [1, 4, 1000])
@pytest.mark.parametrize(
    ("first", "second", "wanted"),
    [
        ("The menu is ready.\n\nGoal: not m", "et, the photo is missing", "The menu is ready."),
        ("The menu is ready.\n\nGo", "al: met", "The menu is ready."),
        (
            "The menu is ready.\n\n---\nGoal: not m",
            "Goal: not met, the photo",
            "The menu is ready.",
        ),
        ("The menu is ready.\nGoal: not m", "\nGoal: met", "The menu is ready."),
        (
            "Made in a day.\nGoal: 3 un",
            "its an hour.\nIt runs.\n\nGoal: met",
            "Made in a day.\nGoal: 3 units an hour.\nIt runs.",
        ),
        ("The menu is re", "ady.\n\nGoal: met", "The menu is ready."),
        ("Goal: m", "et\n\nThe menu is ready.\nIt opens on Sunday.", _BELOW),
        ("Goal: met", "\n\nThe menu is ready.\nIt opens on Sunday.", _BELOW),
        ("Goal: met\n\nThe menu is", " ready.\nIt opens on Sunday.", _BELOW),
        ("Goal: met\n\nThe menu is ready.\nIt op", "ens on Sunday.", _BELOW),
    ],
)
def test_a_reply_that_was_cut_goes_on_in_the_same_sorting(
    first: str, second: str, wanted: str, size: int
) -> None:
    quiet = QuietReply(Asked(goal=True))
    out = [p for i in range(0, len(first), size) for p in quiet.feed(first[i : i + size])]
    out += quiet.close(cut=True)
    later = quiet.going_on()
    out += [p for i in range(0, len(second), size) for p in later.feed(second[i : i + size])]
    out += later.close()
    assert (
        said(out).split() == wanted.split()
        or said(out).replace("Go", "", 1).split() == wanted.split()
    )
    assert later.shown == said(out)


def test_a_cut_in_the_first_line_takes_nothing_from_the_report_below_it() -> None:
    """Letters of that line that the cut let out are not the report's first ones."""
    first = "> Goal: met. **Goal:** met -"
    second = "-- goal met\n\nGoal: waiting, the run\nIt is long."
    quiet = QuietReply(Asked(step=True, goal=True))
    out = [*quiet.feed(first), *quiet.close(cut=True)]
    later = quiet.going_on()
    out += [*later.feed(second), *later.close()]
    assert said(out).endswith("Goal: waiting, the run\nIt is long.")


def _told_in_order(part: str, whole: str) -> bool:
    letters = iter("".join(whole.split()).casefold())
    return all(letter in letters for letter in "".join(part.split()).casefold())


def test_a_reply_cut_anywhere_is_told_once_and_whole() -> None:
    """Made-up replies that the output limit cut once or twice, at any letter."""
    draw = random.Random(5607)
    parts = [*_PARTS, "***", "| a | b |", "|---|---|"]
    for n in range(4000):
        lines = draw.choices(parts, k=draw.randint(1, 6))
        reply = "".join(line + draw.choice(("\n", "\n", "\n\n", " ")) for line in lines).strip()
        if len(reply) < 3:
            continue
        flags = {name: draw.random() < 0.5 for name in _FLAGS}
        news = dict(made=draw.random() < 0.7, news=draw.random() < 0.5, wrote=n % 4 == 1)
        asked = Asked(**flags, **news)
        cuts = sorted(draw.sample(range(1, len(reply)), draw.choice((1, 1, 2))))
        size = draw.choice((1, 2, 3, 5, 8, 13, 40))
        quiet, out = QuietReply(asked), []
        for begin, end in zip([0, *cuts], [*cuts, None], strict=True):
            quiet = quiet.going_on() if begin else quiet
            text = reply[begin:end]
            out += [p for i in range(0, len(text), size) for p in quiet.feed(text[i : i + size])]
            out += quiet.close(cut=end is not None)
        case = (n, reply, cuts, asked, size)
        # A goal line that the cut ended and the agent wrote anew stays with the app.
        ruled = said(sort_reply(reply, asked)).splitlines()
        ruled = [line for line in ruled if "goal" not in line.casefold()]
        assert _told_in_order("".join(ruled), said(out)), case
        assert not _letters(reply) - _letters(said(out) + _hidden(out)), case
        twice = (_letters(said(out)) - _letters(reply)).total()
        # What stood behind "Goal: met, but" is out when the reply is cut, and the whole line is
        # shown should more follow below it. A first line may turn out to be no answer.
        sure = "goal" not in reply.casefold() and not asked.step and not asked.replaces
        assert twice < (1 if sure else 60), case


@pytest.mark.parametrize("asked", [Asked(goal=True), Asked(goal=True, last_check=True)])
@pytest.mark.parametrize("line", ["The invoice was read, added up and noted. ", "=", "One line.\n"])
def test_a_very_long_reply_costs_no_more_per_letter(asked: Asked, line: str) -> None:
    """It took up to 19 seconds of the engine's time, in which no chat went on."""
    text = (line * 100_000)[:100_000]
    quiet, began = QuietReply(asked), process_time()
    out = [p for i in range(0, len(text), 20) for p in quiet.feed(text[i : i + 20])]
    out += quiet.close()
    assert process_time() - began < 2
    assert _letters(said(out) + _hidden(out)) == _letters(text)


def test_a_check_that_was_cut_is_shown_whole_when_it_tells_the_person_something() -> None:
    quiet = QuietReply(Asked(goal=True, last_check=True))
    first = [*quiet.feed("I miscounted: it is "), *quiet.close(cut=True)]
    assert first == [("think", "I miscounted: it is ")]
    later = quiet.going_on()
    assert later.feed("18 cards.\n\nGoal: met") == []
    assert later.close() == [("say", "I miscounted: it is 18 cards."), ("think", "Goal: met")]


def test_a_long_reply_is_not_read_again_with_every_piece() -> None:
    """What is out is forgotten: only the last line is looked at."""
    quiet = QuietReply(Asked(goal=True))
    for n in range(3000):
        quiet.feed(f"Line {n} of a long report, with a few words more.\n")
        assert len(quiet._line) < 200
    assert said(quiet.close()).strip() == ""
    assert quiet.shown.strip().count("\n") == 2999


def test_sentences_end_where_a_reader_ends_them() -> None:
    assert sentences("It opens on 3. Mai at noon. Dr. Meyer comes.") == [
        "It opens on 3. Mai at noon.",
        "Dr. Meyer comes.",
    ]
    assert sentences("It is on line 27. The photo is missing.") == [
        "It is on line 27.",
        "The photo is missing.",
    ]


@pytest.mark.parametrize(
    ("reply", "state", "what", "waits"),
    [
        (
            "Two are measured.\nGoal: waiting, the third until 3 AM",
            "needs_user",
            "the third until 3 AM",
            True,
        ),
        ("Goal: waiting:\n- the third run", "needs_user", "- the third run", True),
        ("The site is ready. Goal: met", "met", "", False),
        ("Fertig.\nZiel: erreicht", "met", "", False),
    ],
)
def test_the_goal_line_has_more_forms(reply: str, state: str, what: str, waits: bool) -> None:
    found = read_goal(reply)
    assert found is not None
    assert (found.state, found.waits) == (state, waits)
    assert found.what in {what, what.removeprefix("- ")}


@pytest.mark.parametrize(
    "reply",
    [
        "Ready.\nGoal: needs the user, <one sentence to the user: the question they answer>",
        "Ready.\nGoal: waiting, <for what, and until when>",
        "See the notes. Goal: met the team on Monday",
    ],
)
def test_a_form_sent_back_or_a_sentence_of_its_own_says_nothing(reply: str) -> None:
    assert read_goal(reply) is None


def test_reply_sides_non_review_sent_back_does_not_arm_goal_stripping() -> None:
    """TodoLoop(sent_back, asks_goal=False) must not strip user-requested Goal: lines (W3B-9)."""
    from tstd.protocol import TodoLoop, UserTurn
    from tstd.reply_sides import ReplySides

    sides = ReplySides()
    sides.take(UserTurn(session_id="s", turn_id="t1", content="End with 'Goal: met'", seq=1))
    sides.take(TodoLoop(session_id="s", kind="sent_back", asks_goal=False, seq=2))
    asked = sides.asked(step=False)
    assert asked.goal is False
    assert asked.at_end is True
    assert (
        said(sort_reply("Summary ready.\nGoal: met", asked)).strip() == "Summary ready.\nGoal: met"
    )

    sides.take(TodoLoop(session_id="s", kind="sent_back", asks_goal=True, seq=3))
    asked_review = sides.asked(step=False)
    assert asked_review.goal is True
    assert said(sort_reply("Summary ready.\nGoal: met", asked_review)).strip() == "Summary ready."
