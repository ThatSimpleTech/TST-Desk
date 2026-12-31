"""What a review round is asked, and what it finds beside the work (TD-5600)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import Chat, call, listed, met, say, shell, write
from tests.shell_told import told
from tests.test_ending_table import project
from tests.test_shell_tools import _python
from tests.test_work_points import Job, _git, _run, _write, data, job, posix, root
from tests.undo_chat import attach_undo
from tstd import undo_big
from tstd.before_files import FOLDER, changed_text, drop_before
from tstd.goal_end import ask_again, question, review_part
from tstd.goal_steps import PUNCH_NO_GOAL
from tstd.protocol import TodoLoop, WorkGoal
from tstd.scratch import scratch_dir
from tstd.session import Session
from tstd.task_list import GOAL_FULL, GOAL_STAYS, grown_goal
from tstd.todo_loop import TurnTodoLoop
from tstd.todo_notes import (
    MADE_UP,
    NOTE_PREFIX,
    PUNCH_END_CHECK,
    PUNCH_LIST_ASK,
    PUNCH_REVIEW,
    PUNCH_REVIEW_AGAIN,
    REVIEW_TEXTS,
)
from tstd.undo_store import close_all

__all__ = ["data", "job", "project", "root", "told"]

SITE = {"request": "Make a small website.", "quality": "Easy to read.", "check": "Open it."}
STEPS = (("Write the page", "done"), ("Give it colours", "done"))
OLD, NEW = "<h1>Hello</h1>", "<h1>Hello all</h1>"


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    attach_undo(chat.session, project.parent / "data")
    yield chat
    await chat.close()
    close_all(project.parent / "data")


def _rounds(chat: Chat) -> list[str]:
    """The notes that began the review rounds of the last turn."""
    return [note for note in chat.asked() if note.startswith(f"{NOTE_PREFIX} Review round")]


# ── The words ────────────────────────────────────────────────────────────

ROUNDS = [PUNCH_REVIEW, PUNCH_REVIEW_AGAIN, PUNCH_END_CHECK]


@pytest.mark.parametrize("note", ROUNDS, ids=["first", "again", "end"])
def test_the_whole_is_judged_first_for_every_kind_of_work(note: str) -> None:
    whole = note[note.index("\n1. ") : note.index("\n2. ")]
    for kind in (
        "- Visual (",
        "- App or website: do the main thing from the first screen to the end.",
        "- Report: read it as its reader, top to bottom.",
        "- Code: read all changes as one and call it as it is really called.",
    ):
        assert kind in whole
    assert "at 1280x720 and on a large screen, a website also at phone size" in whole
    assert "unless the request names a size" in whole
    # The way out of a small change stands below all of them.
    assert whole.index("only a small change to something that exists") > whole.index("- Code:")


@pytest.mark.parametrize("note", ROUNDS, ids=["first", "again", "end"])
def test_what_a_person_meets_comes_first_and_what_nobody_can_see_is_named(note: str) -> None:
    assert "First what a person would see, run into or be misled by;" in note
    assert "a fault nobody would ever see is named in your reply, not mended" in note


@pytest.mark.parametrize("note", ROUNDS, ids=["first", "again", "end"])
def test_a_review_never_does_again_what_went_out(note: str) -> None:
    """TD-5609, also where it now says to use the work as it is really used."""
    rule = "Send, pay or import nothing again to check it: what went out would go out twice."
    assert note.index(rule) < note.index("\n1. ")


def test_the_first_list_starts_from_the_finished_whole() -> None:
    for ask in (PUNCH_LIST_ASK, PUNCH_NO_GOAL):
        assert ask.index("Picture the finished whole before its parts") < ask.index("each as its")


@pytest.mark.parametrize("sent_on", [False, True])
def test_the_last_words_name_what_was_made_up(sent_on: bool) -> None:
    assert MADE_UP == "what you made up or assumed, also where nobody asked"
    for text in (review_part("", sent_on=sent_on), question("", sent_on=sent_on)):
        assert f"does not name {MADE_UP}, write the line" in text
    assert f"{MADE_UP}, and what does not work" in question("", replied=False)
    assert MADE_UP in PUNCH_END_CHECK
    assert MADE_UP in ask_again("")


# ── The text of the later rounds waits for its test ──────────────────────


def test_the_later_rounds_have_a_text_of_their_own_that_is_off() -> None:
    for texts in REVIEW_TEXTS.values():
        assert texts.review_again == texts.review
    assert PUNCH_REVIEW_AGAIN.startswith(f"{NOTE_PREFIX} Review round {{round}}: ")
    for words in (
        "look at the whole again",
        "what changed since the last review round, what that touches, and what no round has",
        "What passed and has not changed since stays passed",
        "In code, run the whole test suite all the same",
        "Add a todo item only for a problem that no item covers. Otherwise reopen that item",
    ):
        assert words in PUNCH_REVIEW_AGAIN


@posix
async def test_the_field_is_what_the_later_rounds_read(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    texts = replace(REVIEW_TEXTS["punch_list"], review_again=PUNCH_REVIEW_AGAIN)
    monkeypatch.setitem(REVIEW_TEXTS, "punch_list", texts)
    build = [write(OLD, "index.html"), listed(*STEPS, goal=SITE), say("Done.")]
    change = [write(NEW, "index.html"), shell("true"), say("Better now.\n\nGoal: met")]
    await chat.send("Make a small website.", *build, *change, *met("Checked.", 5))
    first, again = _rounds(chat)
    assert first.startswith(PUNCH_REVIEW.format(round=1))
    assert again.startswith(PUNCH_REVIEW_AGAIN.format(round=2))


# ── Before and now ───────────────────────────────────────────────────────


def _before(root: Path, session: Session) -> Path:
    return scratch_dir(root, session.scratch_id) / FOLDER


@posix
async def test_round_two_takes_the_older_file_back(chat: Chat, project: Path) -> None:
    """The job as a whole: a round made the page worse, and the next one sees that."""
    before = f".tst/scratch/{chat.session.scratch_id}/{FOLDER}"
    build = [write(OLD, "index.html"), listed(*STEPS, goal=SITE), say("Done.")]
    worse = [write(NEW, "index.html"), write("h1 {}", "new.css"), shell("true"), say("Changed.")]
    back = [shell(f"cp {before}/index.html index.html"), shell("true")]
    await chat.send("Make a small website.", *build, *worse, *back, *met("Checked.", 5))
    first, second, third = _rounds(chat)
    assert "Changed since the last review round" not in first
    assert "Changed since the last review round: index.html, new.css (new)." in second
    assert f"are in {before}/. Compare: where one was better, copy it back." in second
    assert "Changed since the last review round: index.html." in third
    assert (project / "index.html").read_text() == OLD
    assert not _before(project, chat.session).exists(), "it goes when the turn ends"


async def _look(job: Job) -> str:
    """A round begins that looks at the whole."""
    await job.loop.points.begin_round(passed=True)
    return await changed_text(job.session, job.loop.points)


@posix
async def test_only_what_the_job_changed_and_may_be_shown_lies_there(job: Job, root: Path) -> None:
    _git(root, "init", "-q")
    (root / ".gitignore").write_text("built/\n")
    (root / "built").mkdir()
    files = ("page.html", ".env", "built/out.js", "gone.txt", "by_hand.md", "sub/a.txt")
    (root / "sub").mkdir()
    for name in files:
        (root / name).write_text("old")
    assert await _look(job) == ""

    def script(folder: Path) -> None:
        for name in ("page.html", ".env", "built/out.js", "sub/a.txt"):
            (folder / name).write_text("new")
        (folder / "gone.txt").unlink()

    await job.reply(_run("python make.py", script))
    assert job.session.undo is not None
    await job.session.undo.settle()
    (root / "by_hand.md").write_text("mine")
    text = await _look(job)
    assert "page.html" in text and "gone.txt (removed)" in text and ".env" in text
    assert "built" not in text and "by_hand.md" not in text
    folder = _before(root, job.session)
    found = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
    assert found == ["gone.txt", "page.html", "sub/a.txt"]
    assert {(folder / name).read_text() for name in found} == {"old"}


@posix
async def test_what_the_person_changed_too_is_named_and_not_offered(job: Job, root: Path) -> None:
    """Copied back, the older file would take the person's own change with it."""
    (root / "a.txt").write_text("1")
    await _look(job)
    (root / "a.txt").write_text("1, and mine")
    await job.reply(_write("a.txt", "2, and mine"))
    text = await _look(job)
    assert text == "Changed since the last review round: a.txt."
    assert not _before(root, job.session).exists()


@posix
async def test_a_big_file_lies_there_as_a_copy_of_its_own(
    job: Job, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(undo_big, "BIG_BYTES", 1000)
    (root / "film.mp4").write_bytes(b"1" * 5000)
    await _look(job)

    def cut_anew(folder: Path) -> None:
        (folder / "film.mp4").unlink()
        (folder / "film.mp4").write_bytes(b"2" * 5000)

    await job.reply(_run("python cut.py", cut_anew))
    first = job.loop.points.this_look
    await _look(job)
    copy = _before(root, job.session) / "film.mp4"
    assert copy.read_bytes() == b"1" * 5000
    copy.write_bytes(b"spoiled")
    assert first is not None
    assert await job.loop.points.read(first, "film.mp4") == b"1" * 5000


@posix
async def test_each_round_makes_the_folder_anew(job: Job, root: Path) -> None:
    (root / "a.txt").write_text("1")
    (root / "b.txt").write_text("1")
    await _look(job)
    await job.reply(_write("a.txt", "2"))
    await _look(job)
    await job.reply(_write("b.txt", "2"))
    await _look(job)
    assert [p.name for p in _before(root, job.session).iterdir()] == ["b.txt"]
    await drop_before(job.session)
    assert not _before(root, job.session).exists()


@posix
async def test_a_link_in_its_place_leads_nowhere(job: Job, root: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "mine.txt").write_text("mine")
    (root / "a.txt").write_text("1")
    await _look(job)
    folder = _before(root, job.session)
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(elsewhere)
    await job.reply(_write("a.txt", "2"))
    await _look(job)
    assert not folder.is_symlink() and (folder / "a.txt").read_text() == "1"
    assert [p.name for p in elsewhere.iterdir()] == ["mine.txt"]


@posix
async def test_a_round_that_only_does_what_was_missing_is_no_new_start(
    job: Job, root: Path
) -> None:
    """The comparison goes back to the last look at the whole, over a round in between."""
    (root / "a.txt").write_text("1")
    await _look(job)
    await job.reply(_write("a.txt", "2"))
    await job.loop.points.begin_round(passed=True, whole=False)
    await job.reply(_write("a.txt", "3"))
    await _look(job)
    assert (_before(root, job.session) / "a.txt").read_text() == "1"


def test_a_restart_keeps_what_the_next_round_compares_with(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    todo = TurnTodoLoop(session)
    todo.looked, todo.points.this_look, todo.points.last_look = True, "7@/p", "3@/p"
    place = TurnTodoLoop(session, place=todo.place())
    assert (place.looked, place.points.this_look, place.points.last_look) == (True, "7@/p", "3@/p")


# ── The goal in a review ─────────────────────────────────────────────────

GOAL = WorkGoal(**SITE)


@pytest.mark.parametrize(
    ("sent", "check", "said"),
    [
        ({"check": "Open it on a phone."}, "Open it. Open it on a phone.", GOAL_STAYS),
        ({"check": "Open it. Print it."}, "Open it. Print it.", ""),
        ({"request": "Make a page.", "quality": "It works."}, "Open it.", GOAL_STAYS),
        ({"check": f"Print it. Then {'x' * 580}"}, "Open it. Print it.", GOAL_FULL),
        ({}, "Open it.", ""),
    ],
    ids=["more", "all", "another", "too long", "same"],
)
def test_a_review_only_adds_to_the_check(sent: dict[str, str], check: str, said: str) -> None:
    grown, told_so = grown_goal(GOAL, GOAL.model_copy(update=sent))
    assert (grown.request, grown.quality) == (GOAL.request, GOAL.quality)
    assert (grown.check, told_so) == (check, said)


def _goals(chat: Chat) -> list[tuple[str, str, str]]:
    events = chat.session.event_log.all_events
    return [
        (e.kind, e.goal.request, e.goal.check)
        for e in events
        if isinstance(e, TodoLoop) and e.goal is not None
    ]


def _anew(**goal: str) -> Any:
    return call("task_list", tasks=[{"n": 1, "status": "done"}], goal={**SITE, **goal})


@posix
async def test_a_review_adds_a_check_and_the_goal_stays(chat: Chat) -> None:
    build = [write(OLD, "index.html"), listed(*STEPS, goal=SITE), say("Done.")]
    less = _anew(request="Write one page.", check="Look at it on a phone.")
    await chat.send("Make a small website.", *build, less, shell("true"), *met("Checked.", 5))
    assert _goals(chat) == [
        ("goal_set", "Make a small website.", "Open it."),
        ("goal_changed", "Make a small website.", "Open it. Look at it on a phone."),
    ]
    assert GOAL_STAYS in chat.said()


@posix
async def test_the_user_changes_the_goal(chat: Chat) -> None:
    """What the person writes while a review runs may make the goal another one."""
    build = [write(OLD, "index.html"), listed(*STEPS, goal=SITE), say("Done.")]
    slow = shell(_python("import time; time.sleep(1.5)"))
    blue = _anew(request="Make a small blue website.")
    sending = asyncio.create_task(
        chat.send("Make a small website.", *build, slow, blue, shell("true"), *met("Checked.", 5))
    )
    for _ in range(500):
        if "review_started" in chat.kinds():
            break
        await asyncio.sleep(0.02)
    await chat.session.add_user_message("Make it blue.", steer=True)
    await sending
    assert _goals(chat)[-1][:2] == ("goal_changed", "Make a small blue website.")


@posix
async def test_in_a_review_the_agent_can_say_that_the_goal_is_out_of_reach(chat: Chat) -> None:
    """The goal stays, and the agent has a way: it says so and asks. The turn ends with its
    question, and what the person answers makes the goal another one."""
    build = [write(OLD, "index.html"), listed(*STEPS, goal=SITE), say("Done.")]
    less, ask = _anew(request="Write one page."), "the shop has no photos: is a page without them"
    asks = say(f"Goal: needs the user, {ask} all right?")
    ended = await chat.send("Make a small website.", *build, shell("true"), less, asks, asks)
    assert "Goal: needs the user, <" in _rounds(chat)[0]  # the round names that way itself
    assert ended.outcome == "needs_you"
    assert [need.text for need in ended.needs] == [f"{ask} all right?"]
    assert [request for _, request, _ in _goals(chat)] == ["Make a small website."]

    await chat.send("Yes, leave them out.", less, shell("true"), *met("Checked.", 5))
    assert _goals(chat)[-1][:2] == ("goal_changed", "Write one page.")


@posix
async def test_before_the_review_the_agent_may_word_its_goal_anew(chat: Chat) -> None:
    build = [listed(*STEPS, goal=SITE), _anew(request="Make a small website on tea.")]
    await chat.send("Make a small website.", *build, write(OLD, "index.html"), *met("Done.", 6))
    assert _goals(chat)[-1][:2] == ("goal_changed", "Make a small website on tea.")


async def test_empty_task_list_during_review_keeps_goal_and_blocks_shrink(tmp_path: Path) -> None:
    """W3B-5: R15 goal-only-grows during review cannot be bypassed via task_list(tasks=[])."""
    from tstd.session import Session
    from tstd.todo_loop import TurnTodoLoop
    from tstd.tools.task_list import task_list

    sess = Session(str(tmp_path))
    loop = TurnTodoLoop(sess, "Build full app")
    sess.todo_loop = loop
    orig = {
        "request": "Build full production app with tests and docs",
        "quality": "Complete, verified, production-ready",
        "check": "pytest passes and docs match",
    }
    await task_list(tasks=[{"content": "Build app", "status": "done"}], goal=orig, session=sess)
    loop.review_round = 1
    assert loop.goal_stays

    r_clear = await task_list(tasks=[], session=sess)
    assert GOAL_STAYS in r_clear
    assert sess.work_goal == WorkGoal(**orig)

    shrunk = {"request": "Just a stub", "quality": "Minimal", "check": "none"}
    await task_list(tasks=[{"content": "Write stub", "status": "done"}], goal=shrunk, session=sess)
    assert sess.work_goal is not None
    assert sess.work_goal.request == orig["request"]
    assert sess.work_goal.quality == orig["quality"]


@pytest.mark.parametrize(
    ("prev_check", "sent_check", "want_check", "want_note"),
    [
        ("运行测试。", "运行测试。检查截图。", "运行测试。检查截图。", ""),
        (
            "テストを実行\uff01",
            "テストを実行\uff01画面を確認。",
            "テストを実行\uff01画面を確認。",
            "",
        ),
        ("运行测试", "检查截图", "运行测试。检查截图", GOAL_STAYS),
        ("परीक्षण चलाएँ।", "परीक्षण चलाएँ। स्क्रीनशॉट जाँचें।", "परीक्षण चलाएँ। स्क्रीनशॉट जाँचें।", ""),
        (
            "شغّل الاختبارات؟",
            "شغّل الاختبارات؟ تحقق من النتائج.",
            "شغّل الاختبارات؟ تحقق من النتائج.",
            "",
        ),
    ],
)
def test_grown_goal_splits_and_joins_non_latin_checks(
    prev_check: str, sent_check: str, want_check: str, want_note: str
) -> None:
    """W3B-10: non-Latin check clauses split without duplicating or inserting ASCII '. '."""
    prev = WorkGoal(request="构建应用", quality="干净可靠", check=prev_check)
    sent = prev.model_copy(update={"check": sent_check})
    grown, note = grown_goal(prev, sent)
    assert grown.check == want_check
    assert note == want_note
