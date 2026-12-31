"""When the first review round starts, the window can name what is ready (TD-5600)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest

from tests.chat_turns import Chat, Script, call, listed, met, say, shell, write
from tests.shell_told import told
from tests.test_ending_table import TEST, project
from tests.test_shell_tools import _python
from tests.test_work_points import posix
from tests.undo_chat import attach_undo
from tstd.protocol import TaskListItem, TodoLoop, WorkGoal
from tstd.result_files import MOST, result_files
from tstd.undo_store import close_all

__all__ = ["project", "told"]

GOAL = WorkGoal(request="Make a small website.", quality="Easy to read.", check="Open it.")
PAGE = "<h1>Hello</h1>"


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    attach_undo(chat.session, project.parent / "data")
    yield chat
    await chat.close()
    close_all(project.parent / "data")


# ── Which files ──────────────────────────────────────────────────────────


def _made(root: Path, *names: str) -> list[str]:
    """These files, each changed a second after the one before."""
    for at, name in enumerate(names, 1_800_000_000):
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("x")
        os.utime(file, (at, at))
    return list(names)


def _pick(
    root: Path, files: Sequence[str], *steps: str, goal: str = "", ignored: Sequence[str] = ()
) -> list[str]:
    aim = GOAL.model_copy(update={"request": goal or GOAL.request})
    items = [TaskListItem(content=step, status="done") for step in steps]
    return result_files(files, root, aim, items, ignored=lambda paths: set(paths) & set(ignored))


def test_what_the_goal_or_the_list_names_comes_before_what_changed_last(tmp_path: Path) -> None:
    files = _made(tmp_path, "report.md", "out/chart.png", "notes.txt")
    assert _pick(tmp_path, files, goal="Write report.md on the sales.") == ["report.md"]
    named = _pick(tmp_path, files, "Draw `out/chart.png`", goal="Write ./Report.md.")
    assert named == ["report.md", "out/chart.png"]


def test_a_source_that_did_not_change_is_no_result(tmp_path: Path) -> None:
    _made(tmp_path, "data.csv")
    files = _made(tmp_path, "report.md")
    assert _pick(tmp_path, files, goal="Sum up data.csv in report.md.") == ["report.md"]


def test_at_most_three_and_the_first_page_in_front(tmp_path: Path) -> None:
    files = _made(tmp_path, "index.html", "a.html", "b.html", "c.html", "style.css")
    found = _pick(tmp_path, files, *(f"Build {name}" for name in files))
    assert found == ["index.html", "c.html", "b.html"]
    assert len(found) == MOST


def test_code_counts_only_when_it_is_named(tmp_path: Path) -> None:
    files = _made(tmp_path, "src/total.py", "tests/test_total.py")
    assert _pick(tmp_path, files) == []
    assert _pick(tmp_path, files, "Fix total.py") == ["src/total.py"]


@pytest.mark.parametrize(
    ("files", "found"),
    [
        (["site/index.html", "site/about.html", "site/logo.png"], ["site/index.html"]),
        (["a.pdf", "b.docx", "photo.jpg"], ["b.docx"]),
        (["song.mp3", "run.py"], ["song.mp3"]),
        (["dist/index.html", "guide.md"], ["guide.md"]),
        ([".env", ".tst/scratch/c/look.png"], []),
        # With nothing to read or to see: the last file of any kind but source code.
        (["cup.stl", "make.py"], ["cup.stl"]),
        (["cup.stl", "lid.stl", "LICENSE"], ["lid.stl"]),
        (["cup.stl", "photo.jpg", "lid.stl"], ["photo.jpg"]),
        (["app.zip", "data.xyzzy"], ["data.xyzzy"]),
        (["app.zip", "cup.obj"], ["cup.obj"]),
        (["cup.stl", "dist/app.zip"], ["cup.stl"]),
        # What a tool makes by itself is none.
        (
            ["cup.stl", "run.log", "__pycache__/a.pyc", "b.pyc", "node_modules/x/x.wasm"],
            ["cup.stl"],
        ),
        (["cup.stl", ".cache/x/data.bin", "nohup.out", "x.tmp", "cup.stl~"], ["cup.stl"]),
        (["cup.stl", "node_modules/x/README.md", "htmlcov/index.html"], ["cup.stl"]),
        (["run.log", "make.py", "venv/bin/python3"], []),
    ],
)
def test_without_a_name_it_is_what_a_person_can_open(
    tmp_path: Path, files: list[str], found: list[str]
) -> None:
    _made(tmp_path, *files)
    assert _pick(tmp_path, files, ignored=["dist/index.html", "dist/app.zip"]) == found


def test_a_file_that_is_gone_or_empty_is_none(tmp_path: Path) -> None:
    (tmp_path / "empty.md").touch()
    (tmp_path / "folder.md").mkdir()
    files = ["empty.md", "folder.md", "gone.md"]
    assert _pick(tmp_path, files, goal="Write empty.md, folder.md and gone.md.") == []


def test_words_that_only_look_like_a_name_name_nothing(tmp_path: Path) -> None:
    files = _made(tmp_path, "Makefile", "b.md", "Annual report.docx")
    assert _pick(tmp_path, files, goal="Have a Makefile and web.md ready.") == [
        "Annual report.docx"
    ]
    assert _pick(tmp_path, files, goal="Write b.md, and the Annual report.docx.") == [
        "Annual report.docx",
        "b.md",
    ]


# ── In a job ─────────────────────────────────────────────────────────────


def _results(chat: Chat) -> list[tuple[str, int, list[str]]]:
    events = chat.session.event_log.all_events
    return [
        (event.kind, event.round, event.result)
        for event in events
        if isinstance(event, TodoLoop) and (event.kind == "review_started" or event.result)
    ]


SITE = {"request": "Make a small website.", "quality": "Easy to read.", "check": "Open it."}
STEPS = (("Write the page", "done"), ("Give it colours", "done"))
#: A second round follows a change in the first one.
SECOND = [shell("true"), write(PAGE + "<p>More</p>", "index.html"), shell("true")]


@posix
async def test_the_first_round_names_it_and_no_later_one(chat: Chat) -> None:
    build = [write(PAGE, "index.html"), write("h1 {}", "style.css"), listed(*STEPS, goal=SITE)]
    await chat.send("Make a small website.", *build, say("Done."), *SECOND, *met("Checked.", 5))
    assert _results(chat) == [
        ("review_started", 1, ["index.html"]),
        ("review_started", 2, []),
    ]


@posix
@pytest.mark.goal_gate
async def test_a_job_whose_first_round_begins_with_not_met_names_it_at_the_first_look(
    chat: Chat,
) -> None:
    """That round goes after what is missing and is no look at the whole. The one after it names
    the first version, and no later one does."""
    goal = {**SITE, "request": "Write a report on the sales."}
    begin, done = (listed(("Write it", state), goal=goal) for state in ("in_progress", "done"))
    build = [begin, write("Sales", "report.md"), shell(TEST), done]
    missing = [say("Goal: not met, March is missing"), *_mended(2, "March")]
    missing += [say("Yes, it is there.\n\nGoal: not met, April is missing"), *_mended(3, "April")]
    more = [say("Yes.\n\nGoal: met"), shell(TEST), write("In words", "report.md"), shell(TEST)]
    await chat.send("Write a report.", *build, *missing, *more, *met("Checked.", 8))
    events = [e for e in chat.session.event_log.all_events if isinstance(e, TodoLoop)]
    begun = [(e.kind, e.round, e.result) for e in events if e.kind in BEGINS and e.round]
    assert begun[:3] == [
        ("sent_back", 1, []),
        ("review_started", 2, ["report.md"]),
        ("review_started", 3, []),
    ]


BEGINS = ("sent_back", "review_started")


def _mended(n: int, month: str) -> list[Script]:
    """What was missing is there, and step *n* that the app wrote for it is done."""
    done = call("task_list", tasks=[{"n": n, "status": "done"}])
    return [write(f"Sales until {month}", "report.md"), shell(TEST), done]


@posix
async def test_what_a_command_made_is_a_result_too(chat: Chat) -> None:
    line = _python("open('report.md', 'w').write('Sales went up.')")
    goal = {**SITE, "request": "Write a report on the sales."}
    build = [shell(line), listed(*STEPS, goal=goal), say("Done.")]
    await chat.send("Write a report on the sales.", *build, shell("true"), *met("Checked.", 5))
    assert _results(chat)[0] == ("review_started", 1, ["report.md"])


@posix
async def test_a_message_that_goes_on_with_the_job_does_not_name_it_again(chat: Chat) -> None:
    more = listed(*STEPS, ("Add a map", "blocked", "No address yet"), goal=SITE)
    await chat.send("Make a small website.", write(PAGE, "index.html"), more, *met("Checked.", 6))
    assert [result for *_, result in _results(chat) if result] == [["index.html"]]
    done = call("task_list", tasks=[{"n": 3, "status": "done"}])
    edit = write(PAGE + "<p>Map</p>", "index.html")
    working = call("task_list", tasks=[{"n": 3, "status": "in_progress"}])
    await chat.send("Go on: it is Main Street 1.", working, edit, done, *met("Checked.", 6))
    kinds = [kind for kind, *_ in _results(chat)]
    assert len(kinds) > 1
    assert [result for *_, result in _results(chat) if result] == [["index.html"]]


@posix
async def test_the_next_job_names_its_own(chat: Chat) -> None:
    build = [write(PAGE, "index.html"), listed(*STEPS, goal=SITE)]
    await chat.send("Make a small website.", *build, *met("Checked.", 6))
    goal = {**SITE, "request": "Write a letter to the bank."}
    steps = (("Write the letter", "done"), ("Read it again", "done"))
    build = [write("Dear bank", "letter.md"), listed(*steps, goal=goal)]
    await chat.send("Now write a letter to the bank.", *build, *met("Read it.", 6))
    found = [result for *_, result in _results(chat) if result]
    assert found == [["index.html"], ["letter.md"]]


@posix
async def test_without_looks_at_the_project_the_edited_files_count(project: Path) -> None:
    chat = Chat(project)
    build = [write(PAGE, "index.html"), listed(*STEPS, goal=SITE)]
    await chat.send("Make a small website.", *build, *met("Checked.", 6))
    await chat.close()
    assert _results(chat)[0] == ("review_started", 1, ["index.html"])


@posix
async def test_a_job_with_nothing_to_open_names_nothing(chat: Chat) -> None:
    build = [write("a = 1\n", "a.py"), listed(*STEPS, goal={**SITE, "request": "Tidy up."})]
    await chat.send("Tidy up.", *build, *met("Checked.", 6))
    assert _results(chat)[0] == ("review_started", 1, [])


@pytest.mark.parametrize(
    ("files", "want"),
    [
        (["report.pdf", "chart.png", "part.stl", "README.md"], ["report.pdf"]),
        (["chart.png", "README.md"], ["chart.png"]),
        (["part.stl", "CHANGELOG.md", "LICENSE.txt"], ["part.stl"]),
        (["README.md", "main.py"], ["README.md"]),
    ],
)
def test_readme_changelog_license_never_beat_real_results(
    tmp_path: Path, files: list[str], want: list[str]
) -> None:
    """W3B-8: README.md / CHANGELOG.md / LICENSE.txt are demoted behind docs, visuals, and
    binary artifacts even when newer, while still returned if no other non-code result exists."""
    _made(tmp_path, *files)
    assert _pick(tmp_path, files) == want
