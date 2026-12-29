"""What a review round counts as new work, and what changed after the last pass (TD-5521).

A round that changed files is followed by another one, which checks them. The same
command line run again (`cp .env.example .env && npm test`) is no new work, so it
starts no round. When files did change after the last check that passed, the
round's text and the ending name them.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, say, shell, write
from tests.test_ending_table import BUILD, TEST, project
from tests.test_last_ending import _next, _rounds, _set
from tests.test_shell_tools import _python
from tests.test_todo_loop import _notes
from tstd.job_checks import JobChecks
from tstd.mock import Script
from tstd.protocol import ToolCall
from tstd.scheduler.runner import job_ending
from tstd.session import Session
from tstd.tools.results import ToolResult
from tstd.turn_card import card_line_of

__all__ = ["project"]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

UNTESTED = "Done, not checked: No test shows yet that it is right."


def _after(file: str) -> str:
    return f"Done, not checked: {file} was changed after the last test."


LOG = "echo '- VAT added' >> CHANGELOG.md"
DONE, READY = listed(("Fix the cart", "done"), goal=GOAL), say("Nothing to fix.")
MET = say("Nothing to fix.\n\nGoal: met")
PASSED = ToolResult("1", "shell", "success", "exit code: 0")
START = [listed(("Fix the cart", "in_progress"), goal=GOAL), write()]


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    (project / ".env.example").write_text("VAT=19\n", encoding="utf-8")
    chat = Chat(project)
    yield chat
    await chat.close()


def _files(chat: Chat) -> list[str]:
    """What each review text said of files changed after a check passed."""
    lines = [line for note in _notes(chat.session) for line in note.splitlines()]
    head = "Files changed after the last check passed: "
    return [line.removeprefix(head) for line in lines if line.startswith(head)]


# ── A command that is only run again ─────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "cp .env.example .env && npm test",
        "git pull -q; npm test",
        "npm run build && mkdir -p public && cp build.code public/ && npm test",
    ],
)
async def test_the_same_command_again_starts_no_further_round(chat: Chat, command: str) -> None:
    again = [shell(command), MET] * 6
    ended = await chat.send("Fix it.", *START, shell(command), DONE, READY, *again)
    assert (_rounds(chat), card_line_of(ended)) == (1, "Done")


async def test_a_command_first_run_in_a_round_is_new_work_there(chat: Chat) -> None:
    again = [shell("cp .env.example .env && npm test"), MET] * 6
    ended = await chat.send("Fix it.", *START, shell(TEST), DONE, READY, *again)
    assert (_rounds(chat), card_line_of(ended)) == (2, "Done")


async def test_an_edit_beside_it_still_starts_a_round(chat: Chat) -> None:
    command = "cp .env.example .env && npm test"
    script = [*START, shell(command), DONE, READY, write("two"), shell(command), MET]
    ended = await chat.send("Fix it.", *script, *[shell(command), MET] * 3)
    assert (_rounds(chat), card_line_of(ended)) == (2, "Done")


async def test_a_command_with_other_words_is_new_work(chat: Chat) -> None:
    rounds = [s for n in range(2) for s in (shell(f"echo {n} > n.txt && npm test"), MET)]
    ended = await chat.send(
        "Fix it.", *START, shell(TEST), DONE, READY, *rounds, *[shell(TEST), MET] * 3
    )
    assert (_rounds(chat), card_line_of(ended)) == (3, "Done")


async def test_what_it_changes_after_the_check_is_still_unchecked(chat: Chat) -> None:
    command = f"npm test && {LOG}"
    again = [shell(command), MET] * 6
    ended = await chat.send("Fix it.", *START, shell(command), DONE, READY, *again)
    assert (_rounds(chat), card_line_of(ended)) == (1, _after("CHANGELOG.md"))


# ── What changed after the last pass ─────────────────────────────────────


async def test_the_round_and_the_ending_name_the_files(chat: Chat) -> None:
    rounds = [s for n in range(6) for s in (shell(TEST), write(str(n), path="CHANGELOG.md"), MET)]
    ended = await chat.send("Fix it.", *START, shell(TEST), DONE, READY, *rounds)
    assert (_rounds(chat), card_line_of(ended)) == (5, _after("CHANGELOG.md"))
    assert _files(chat) == ["CHANGELOG.md"] * 4  # round one began right after a pass
    below = "CHANGELOG.md was changed after the last test."
    assert job_ending(chat.session) == ("unchecked", "unchecked", below, True)


async def test_the_note_says_what_to_do_before_the_end(chat: Chat) -> None:
    """The line about the files stands between "end the turn" and what comes before that."""
    await chat.send("Fix it.", *START, shell(TEST), shell(LOG), DONE, READY, shell(TEST), MET)
    note = next(note for note in _notes(chat.session) if "Files changed after" in note)
    end, then = note.split("\nFiles changed after the last check passed: CHANGELOG.md\n")
    assert end.endswith("nothing that would make the whole clearly better, end the turn.")
    assert then.startswith("Before you end the turn, compare the work as it is now with ")


async def test_a_check_that_passes_settles_them(chat: Chat) -> None:
    script = [*START, shell(TEST), shell(LOG), DONE, READY, shell(TEST), MET]
    ended = await chat.send("Fix it.", *script)
    assert (_files(chat), card_line_of(ended)) == (["CHANGELOG.md"], "Done")


async def test_a_document_read_again_settles_it(chat: Chat) -> None:
    note, reread = write("- VAT", path="CHANGELOG.md"), call("fs_read", path="CHANGELOG.md")
    script = [*START, shell(TEST), DONE, READY, shell(TEST), note, MET, reread, MET]
    ended = await chat.send("Fix it.", *script)
    assert (_files(chat), card_line_of(ended)) == (["CHANGELOG.md"], "Done")


async def test_with_no_pass_there_is_nothing_to_say_after(chat: Chat) -> None:
    ended = await chat.send("Fix it.", *START, DONE, READY, *[MET] * 4)
    assert (_files(chat), ended.needs, card_line_of(ended)) == ([], [], UNTESTED)


@pytest.mark.parametrize(
    ("before", "said"), [((), UNTESTED), ((shell(TEST),), _after("report.md"))]
)
async def test_the_script_that_writes_a_file_is_no_check_before_it(
    chat: Chat, before: tuple[Script, ...], said: str
) -> None:
    """Where no other check ran, nothing had passed before the file changed."""
    makes = shell(_python("open('report.md', 'w').write('x')"))
    ended = await chat.send("Fix it.", *START, *before, makes, DONE, *[MET] * 4)
    assert card_line_of(ended) == said


async def test_a_script_that_proves_what_it_wrote_checks_it_when_run_again(chat: Chat) -> None:
    """The first run changes the file, so it is no check of it. The second leaves it as it was."""
    proves = "open('report.md', 'w').write('x'); assert open('report.md').read() == 'x'"
    makes = shell(_python(proves))
    ended = await chat.send("Fix it.", *START, makes, DONE, READY, *[makes, MET] * 3)
    assert (_rounds(chat), card_line_of(ended)) == (1, "Done")


async def test_a_check_that_failed_is_the_reason_before_them(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    script = [*START, shell(BUILD), shell(TEST), shell(LOG), DONE, READY, shell(BUILD), shell(LOG)]
    ended = await chat.send("Fix it.", *script, *[MET] * 6)
    assert card_line_of(ended) == "Not finished: A test still fails, so it may not work."


@pytest.mark.parametrize(
    ("command", "names"),
    [
        ("cp build.code public/", "public/build.code"),
        ("git pull -q", "the project folder"),
        ("cd api && echo x > a.txt", "api/a.txt"),
        ("echo x > a; echo x > b; echo x > a", "a, b"),
        ("; ".join(f"echo x > f{n}" for n in range(7)), "f0, f1, f2, f3, f4 and 2 more"),
    ],
)
async def test_how_the_files_are_named(chat: Chat, project: Path, command: str, names: str) -> None:
    (project / "public").mkdir()
    ended = await chat.send("Fix it.", *START, shell(TEST), DONE, shell(command), *[MET] * 4)
    assert [(need.kind, need.text) for need in ended.needs] == [("changed", names)]
    named = {"the project folder": "The project folder"}.get(names, names)
    many = "Done, not checked: Files were changed after the last test."
    assert card_line_of(ended) == (many if ", " in names else _after(named))


@pytest.mark.parametrize(
    ("command", "names"),
    [
        ("node server.js & echo $! > server.pid; sleep 1; kill $!; rm -f server.pid", None),
        ("sort a.txt > a.tmp && mv a.tmp a.txt", "a.txt"),
        ("echo x > a || rm a", "a"),
        ("echo x > a; if false; then rm a; fi", "a"),
        ("rm -f a; echo x > a", "a"),
        ("git pull -q; git clean -fdq", "the project folder"),
    ],
)
def test_a_file_the_same_line_takes_away_again_is_no_change(
    tmp_path: Path, command: str, names: str | None
) -> None:
    work = JobChecks(Session(str(tmp_path)))
    for line in (TEST, command):
        work.track([("shell", {"command": line}, PASSED)], tmp_path)
    assert work.changed_since_pass == names


@pytest.mark.parametrize(("part", "start"), [(50, "a"), (70, "…a")])
async def test_long_names_fit(chat: Chat, project: Path, part: int, start: str) -> None:
    folder = "/".join(["a" * part] * 3)
    (project / folder).mkdir(parents=True)
    more = [write("x", path=f"{folder}/{n}.txt") for n in ("one", "two")]
    ended = await chat.send("Fix it.", *START, shell(TEST), DONE, *more, *[MET] * 4)
    (need,) = ended.needs
    assert need.text.startswith(f"{start}{'a' * 30}")
    assert need.text.endswith("/one.txt and 1 more")


async def test_a_helper_s_files_are_named_when_its_calls_name_them(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    work = JobChecks(session)

    async def helper(path: str) -> None:
        asked = {"path": path, "content": "x"}
        event = ToolCall(
            session_id=session.id, tool_call_id="h", name="fs_write", arguments=asked, seq=1
        )
        await session.event_log.add(event.model_copy(update={"worker_id": "w1"}))

    await helper("old.py")
    work.track([("shell", {"command": TEST}, PASSED)], tmp_path)
    work.track([("delegate", {"task": "Look"}, PASSED)], tmp_path)
    assert work.changed_since_pass == "the work of a helper"
    work.track([("shell", {"command": TEST}, PASSED)], tmp_path)
    assert work.changed_since_pass is None
    await helper("cart.py")
    work.track([("delegate", {"task": "Fix"}, PASSED)], tmp_path)
    assert work.changed_since_pass == "cart.py"


async def test_they_are_no_work_left_for_the_next_job(chat: Chat) -> None:
    ended = await chat.send("Fix it.", *START, shell(TEST), DONE, shell(LOG), *[MET] * 4)
    assert card_line_of(ended) == _after("CHANGELOG.md")
    ended = await chat.send("Now write the delivery page.", *_next(goal=GOAL))
    assert card_line_of(ended) == "Done"
