"""A reply that ends a job may say in which file the work is (TD-5557).

The app then looks for that file: one that is not there, or is empty, is asked about.
What the reply lists as not done stays not done, also when it names a file.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.test_goal_end import _call, _done, _goal, _needs, _run, _shell, _told
from tests.test_todo_loop import _brain, _list, _quick, _say
from tstd.goal_end import GoalSaid, read_goal, saved_files
from tstd.mock import Script
from tstd.protocol import AssistantRetract
from tstd.todo_loop import _Question

ASK = "Build the page. Return the complete file."
NAMED = "Goal: met, the complete page is saved in `page.html`."
NOT_FOUND = "Not found from the project folder, or empty: page.html."
LISTED = [
    "The page is there.\n\n**Not done:**\n- The report is saved as `report.pdf`.\n\nGoal: met",
    "Goal: met\n\nStill open:\n- The report is saved as `report.pdf`",
    "Goal: met\n\nStill open: the report is saved as `report.pdf`",
    "Goal: met\nMissing: the report is saved in `report.pdf`",
]


def _put(path: str, text: str = "x") -> Script:
    return _call("fs_write", path=path, content=text)


def _does(path: str) -> tuple[Script, ...]:
    """The answer of an agent that writes *path*, and passes the review round after it."""
    return _put(path), _say("It is written."), _quick(0), _say("Goal: met")


def _job(*work: Script, says: str, then: tuple[Script, ...] = ()) -> list[Script]:
    """An agent that does *work*, ticks it off, runs a check that passes and *says* it is met."""
    return [*work, _list(("Page", "done")), _say("Built."), _quick(0), _say(says), *then]


# ── What the reply lists as not done ─────────────────────────────────────


@pytest.mark.parametrize("listed", LISTED)
async def test_an_open_item_that_names_a_file_is_asked_about(tmp_path: Path, listed: str) -> None:
    """The words of a step ("the report is saved as ...") are no news that it is done."""
    script = _job(
        _put("page.html"),
        says=listed,
        then=_does("report.pdf"),
    )
    session, _ = await _run(tmp_path, script, "Build the page and save a report as report.pdf.")
    ended = await _done(session)
    assert (tmp_path / "report.pdf").exists()
    assert (ended.outcome, ended.needs) == ("checked", [])


async def test_an_open_item_that_names_a_file_is_named_at_the_end(tmp_path: Path) -> None:
    script = _job(_put("page.html"), says=LISTED[0], then=(_say(LISTED[0]),))
    session, mock = await _run(tmp_path, script, "Build the page and save a report as report.pdf.")
    ended = await _done(session)
    assert _told(mock, 'also says: "The report is saved as `report.pdf`"') == 1
    assert ended.outcome == "unchecked"
    assert _needs(ended) == [("unclear", "The report is saved as `report.pdf`")]


# ── The file that the line names ─────────────────────────────────────────

#: What the agent does instead, how it ends its reply, and what that says of the work.
NOT_THERE = {
    "never written": (_put("notes.txt"), NAMED, "the complete page is saved in `page.html`"),
    "somewhere else": (_put("out/page.html"), NAMED, "the complete page is saved in `page.html`"),
    "empty": (_put("page.html", ""), NAMED, "the complete page is saved in `page.html`"),
    "an empty folder": (
        _shell("mkdir page.html"),
        "Goal: met. It is all saved in page.html.",
        "It is all saved in page.html",
    ),
    "named below the line": (
        _put("notes.txt"),
        "Goal: met\n\nThe page is saved as page.html.",
        "The page is saved as page.html",
    ),
    "one of two": (
        _put("a.css"),
        "Goal: met. Saved in a.css, and the page is in page.html.",
        "Saved in a.css, and the page is in page.html",
    ),
}


@pytest.mark.parametrize("case", NOT_THERE)
async def test_a_named_file_that_is_not_there_is_asked_about(tmp_path: Path, case: str) -> None:
    work, says, words = NOT_THERE[case]
    session, mock = await _run(tmp_path, _job(work, says=says, then=(_say(says),)), ASK)
    ended = await _done(session)

    assert _told(mock, f'also says: "{words}". {NOT_FOUND}') == _told(mock, "also says") == 1
    assert ended.outcome == "unchecked"
    named = f'{NOT_FOUND.removesuffix(".")} ("{words}")'
    assert _goal(session) == [("not_sure", named)]
    assert _needs(ended) == [("unclear", named)]


async def test_a_long_line_about_a_file_that_is_not_there_ends_the_job(tmp_path: Path) -> None:
    """The record of an answer takes 500 characters, and the ending shows 200."""
    says = f"Goal: met.{' The page is saved in page.html.' * 20}"
    script = _job(_put("notes.txt"), says=says, then=(_say(says),))
    session, _ = await _run(tmp_path, script, ASK)
    ended = await _done(session)
    assert (ended.outcome, ended.failed) == ("unchecked", False)
    ((_, text),) = _needs(ended)
    assert text.startswith(f'{NOT_FOUND.removesuffix(".")} ("The page is saved in page.html. The')


@pytest.mark.parametrize(
    "words",
    [
        "The document is saved in the project as docs/My Report.docx",
        'It is saved in "docs/My Report.docx"',
        "saved in page.html because it is longer than one reply",
    ],
)
async def test_a_line_with_more_on_it_names_no_file_as_missing(tmp_path: Path, words: str) -> None:
    """The app may have read half of a name then: it asks what it asked before."""
    script = _job(
        _put("docs/My Report.docx"),
        says=f"Goal: met. {words}.",
        then=(_say(f"Goal: met. {words}."),),
    )
    session, mock = await _run(tmp_path, script, ASK)
    ended = await _done(session)
    assert _told(mock, f'also says: "{words}". If') == 1
    assert _told(mock, "Not found") == 0
    assert _needs(ended) == [("unclear", words)]


async def test_an_agent_that_is_asked_writes_the_file(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path, _job(_put("notes.txt"), says=NAMED, then=_does("page.html")), ASK
    )
    ended = await _done(session)
    assert _told(mock, NOT_FOUND) == 1
    assert (tmp_path / "page.html").exists()
    assert (ended.outcome, ended.needs) == ("checked", [])


@pytest.mark.parametrize(
    ("path", "says"),
    [
        ("site/index.html", "Goal: met, the page is saved in site/index.html."),
        ("site/index.html", "Goal: met. All files are written to the project under site/."),
        ("page.html", "Goal: met\n\nThe page is saved as page.html."),
        ("page.html", "Goal: met, the file is in the project at `{root}/page.html`."),
    ],
)
async def test_a_named_file_that_is_there_is_not_asked_about(
    tmp_path: Path, path: str, says: str
) -> None:
    says = says.format(root=tmp_path)
    session, mock = await _run(tmp_path, _job(_put(path), says=says), ASK)
    ended = await _done(session)
    assert _told(mock, "also says") == _told(mock, "does not say whether") == 0
    assert (ended.outcome, ended.needs) == ("checked", [])
    # What it says is for the person too.
    assert not [e for e in session.event_log.all_events if isinstance(e, AssistantRetract)]
    assert len(_brain(mock)) == 5


@pytest.mark.parametrize(
    ("reply", "files"),
    [
        ("Goal: met, saved in site/index.html.", ["site/index.html"]),
        (
            "Goal: met. It is in 'out/a.html', and all files are written to out/.",
            ["out/a.html", "out/"],
        ),
        ("Goal: met. The page is in the project at ./page.html", ["./page.html"]),
        ("Goal: met. The page is saved in a.html. It is in a.html.", ["a.html"]),
        ("Goal: met, the page is saved in the project", []),
        ("The draft is saved in old.html.\n\nGoal: met", []),
        # A name that Windows would look for on another computer is not looked for.
        ("Goal: met, saved in //host/share/page.html", []),
        ("Goal: met, saved in `\\\\host\\share\\page.html`", []),
    ],
)
def test_which_files_the_end_of_a_reply_names(reply: str, files: list[str]) -> None:
    assert saved_files(reply) == files


@pytest.mark.parametrize("rest", ["." * 20_000, "\\" + "." * 20_000], ids=["dots", "folder"])
def test_a_reply_that_runs_wild_is_read_at_once(rest: str) -> None:
    """It is read on the thread that serves all chats. A slow pattern takes ten seconds here."""
    began = time.process_time()
    read_goal(f"Goal: met\n\nThe page is saved in a{rest}")
    assert time.process_time() - began < 1


def test_an_open_question_about_a_file_comes_back_after_a_restart() -> None:
    asked = _Question("Built.", GoalSaid("met", "saved in a.html", "a.html"), None, {})
    assert _Question.at(json.loads(json.dumps(asked.place()))).said == asked.said
