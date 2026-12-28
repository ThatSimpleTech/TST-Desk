"""Small faults around the end of a job, each played as a whole chat (TD-5580)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, call, left_before, listed, met, named, say, shell, write
from tests.obedient_model import batch
from tstd.mock import Script
from tstd.protocol import GoalCheck, TurnComplete

pytestmark = pytest.mark.goal_gate

TEST = "python3 t.py"


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[Chat]:
    (tmp_path / "t.py").write_text("print('ok')\n", encoding="utf-8")
    chat = Chat(tmp_path)
    yield chat
    await chat.close()


def _calls(chat: Chat) -> int:
    return len(chat.mock.calls)


def _answers(chat: Chat) -> list[tuple[str, str | None]]:
    events = chat.session.event_log.all_events
    return [(e.answer, e.reason) for e in events if isinstance(e, GoalCheck)]


def _step(status: str, name: str = "Write it") -> Script:
    return listed((name, status), goal=GOAL)


# ── The list ─────────────────────────────────────────────────────────────


async def test_what_is_missing_twice_is_one_step(chat: Chat) -> None:
    """The next job names the same trouble: the open step is there already."""
    first = listed(
        ("Write the page", "in_progress"), ("Add the contact form", "pending"), goal=GOAL
    )
    await chat.send("Build the page with a contact form.", first, write(), *[say("I stop.")] * 4)
    missing = say("It is green.\n\nGoal: not met, add the contact form")
    await chat.send("Make the headline green.", write("b"), shell(TEST), *[missing] * 6)
    names = [name for name, _ in chat.steps()]
    assert [name for name in names if "contact form" in name] == ["Add the contact form"]


async def test_a_step_copied_beside_the_one_asked_for_stays_older(chat: Chat) -> None:
    header, footer = "Write the header", "Write the footer"
    both = listed((header, "pending"), (footer, "pending"), goal=GOAL)
    await chat.send("Build the page.", both, write(), *[say("I stop.")] * 4)
    ended = await chat.send(
        "Write the footer.",
        *[listed((header, "pending"), (footer, "pending")), write("b"), shell(TEST)],
        *[listed((header, "pending"), (footer, "done")), say("Yes, the check passed.")],
        *[shell(TEST), *met("The footer is there.", 5)],
    )
    assert (ended.outcome, named(ended)) == ("checked", [])
    assert left_before(ended) == [("open", header)]


async def test_continue_has_the_goal_of_the_job_it_takes_up(chat: Chat) -> None:
    """Another job came in between and wrote its own goal."""

    def goal(request: str) -> dict[str, str]:
        return {**GOAL, "request": request}

    open_steps = [("Write the shop header", "in_progress"), ("Write the shop footer", "pending")]
    shop = listed(*open_steps, goal=goal("The shop page"))
    await chat.send("Build the shop page.", shop, write(), *[say("I stop.")] * 4)
    prices = [listed(("Write the prices", s), goal=goal("Prices")) for s in ("in_progress", "done")]
    await chat.send(
        "Now make a price list.",
        *[prices[0], write("a", "p.html"), shell(TEST), prices[1], say("Yes."), shell(TEST)],
        *met("There.", 5),
    )
    done = listed(*[(name, "done") for name, _ in open_steps])
    await chat.send(
        "continue",
        *[write("b"), shell(TEST), done, say("Yes, the check passed."), shell(TEST)],
        *met("The shop is there.", 5),
    )
    assert chat.goal() == "The shop page"


async def test_a_step_that_fell_short_is_named_once_after_another_job(chat: Chat) -> None:
    again = [shell(TEST), _step("done"), say("No, the text is missing.")]
    ended = await chat.send(
        "Write the page.",
        *[_step("in_progress"), write(), *again, *again, shell(TEST)],
        *[say("It is written, a part is missing.")] * 6,
    )
    assert ("short", "Write it") in named(ended)
    for left in ([("short", "Write it")], []):
        ended = await chat.send("Now add a footer.", write("b"), shell(TEST), *met("There.", 6))
        assert left_before(ended) == left


def _committed(root: Path) -> None:
    author = ["-c", "user.name=a", "-c", "user.email=a@b.c"]
    for words in (["init", "-q"], ["add", "-A"], [*author, "commit", "-qm", "x"]):
        subprocess.run(["git", *words], cwd=root, check=True)


# ── The question about a step ────────────────────────────────────────────


async def test_a_look_that_ran_in_the_background_counts(chat: Chat) -> None:
    look = "sleep 1; cat notes.py"
    await chat.send(
        "Write the page.",
        *[_step("in_progress"), write("hello"), call("shell", command=look, background=True)],
        *[call("shell_job_output", job_id="job-1", wait_secs=5), _step("done")],
        *[say("Yes, the page reads hello."), *met("There.", 5)],
    )
    assert _answers(chat)[0] == ("closer", "the page reads hello.")
    assert "sent_back" not in chat.kinds()


async def test_a_look_beside_the_next_file_counts(chat: Chat) -> None:
    """The reply looks at the first page and writes the second."""

    def pages(first: str, second: str) -> tuple[str, dict[str, object]]:
        tasks = [{"content": "Page a", "status": first}, {"content": "Page b", "status": second}]
        return "task_list", {"tasks": tasks, "goal": GOAL}

    def page(name: str) -> tuple[str, dict[str, object]]:
        return "fs_write", {"path": f"{name}.html", "content": name}

    def look(name: str) -> tuple[str, dict[str, object]]:
        return "fs_read", {"path": f"{name}.html"}

    await chat.send(
        "Write both pages.",
        *[batch(pages("in_progress", "pending")), batch(page("a"))],
        *[batch(look("a"), pages("done", "in_progress"), page("b")), say("Yes, page a reads a.")],
        *[batch(look("b"), pages("done", "done")), say("Yes, page b reads b.")],
        *[shell(TEST), *met("Both are there.", 5)],
    )
    assert [answer for answer, _ in _answers(chat)][:2] == ["closer", "closer"]


@pytest.mark.parametrize("look", ["wc -l < notes.py", "cat <notes.py"])
async def test_a_file_read_from_the_side_was_looked_at(chat: Chat, look: str) -> None:
    await chat.send(
        "Write it.",
        *[_step("in_progress"), write("new"), shell(look), _step("done")],
        *[say("Yes, the file has a line."), shell(TEST), *met("There.", 5)],
    )
    assert _answers(chat)[0][0] == "closer"


@pytest.mark.parametrize(
    "path",
    [
        "p\u00e1gina.html",
        "a/long/folder/name/that/git/shortens/in/its/own/listing/of/files/page.html",
    ],
)
async def test_a_name_as_git_prints_it(chat: Chat, tmp_path: Path, path: str) -> None:
    """Git writes "p\\303\\241gina.html", and ".../files/page.html" in its statistics."""
    page = tmp_path / path
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("old\n", encoding="utf-8")
    _committed(tmp_path)
    # Changed before the job, so that git names a file that is not of it.
    (tmp_path / "t.py").write_text("print('ok ')\n", encoding="utf-8")
    await chat.send(
        "Write it.",
        *[_step("in_progress"), write("new\n", path), shell("git diff --stat"), _step("done")],
        *[say("Yes, git shows the page."), shell(TEST), *met("There.", 5)],
    )
    assert _answers(chat)[0][0] == "closer"


# ── The goal ─────────────────────────────────────────────────────────────


async def test_a_question_in_between_does_not_send_the_change_back_twice(chat: Chat) -> None:
    """The person says "OK, do it" to the change that came back unrun."""
    write_page = write("a", "page.html")
    await chat.send("Write page.html about dogs.", write_page, say("Do you want a dark page?"))
    await chat.send("What is a dark style?", say("White text on black. Shall I?"))
    await chat.send("OK, do it", write_page, write_page, *met("The page is there.", 6))
    assert (chat.root / "page.html").exists()
    results = [m.content for m in chat.mock.calls[-1].messages if m.role == "tool"]
    assert sum("write the goal first" in str(text) for text in results[-2:]) <= 1


# ── The ending ───────────────────────────────────────────────────────────


async def test_commands_of_a_scheduled_job_that_never_ran_are_named(chat: Chat) -> None:
    chat.session.scheduled_run = True
    away = chat.root.parent / "k-out"
    backup = shell(f"mkdir -p {away} && cp t.py {away}/t.bak")
    ended = await chat.send("Make the nightly backup.", backup, *[say("It is made.")] * 6)
    assert ended.not_run is not None and "cp t.py" in ended.not_run
    assert not away.exists()


async def test_continue_that_only_runs_the_check_again_names_it(chat: Chat) -> None:
    (chat.root / "t.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    ended = await chat.send(
        "Fix it.",
        *[_step("in_progress"), write(), shell(TEST), _step("done"), say("Tried."), shell(TEST)],
        *met("Tried.", 6),
    )
    assert (ended.outcome, named(ended)) == ("needs_you", [("check", TEST)])
    ended = await chat.send("continue", shell(TEST), *[say("It still fails.")] * 6)
    assert ("check", TEST) in [*named(ended), *left_before(ended)]


async def test_a_check_is_named_once_in_an_ending(chat: Chat, tmp_path: Path) -> None:
    """One part of the line can no longer be run, the other still fails."""
    scripts = {"typecheck": "node x.js", "test": "node x.js"}
    package = tmp_path / "package.json"
    package.write_text(json.dumps({"scripts": scripts}), encoding="utf-8")
    line = "npm run typecheck; npm test; echo done"
    await chat.send(
        "Fix it.",
        *[_step("in_progress"), write(), shell(line), _step("done"), *met("Tried.", 6)],
    )
    package.write_text(json.dumps({"scripts": {"test": "node x.js"}}), encoding="utf-8")
    ended = await chat.send("Make the headline green.", write("b"), *met("Green.", 6))
    assert [text for _, text in [*named(ended), *left_before(ended)]].count(line) == 1


async def _only_the_build_ran(chat: Chat) -> TurnComplete:
    (chat.root / "tests").mkdir()
    fails = chat.root / "tests" / "test_a.py"
    fails.write_text("def test_a():\n    assert False\n", encoding="utf-8")
    ran = [write(), shell("python3 -m pytest -q"), write("b"), shell(TEST), _step("done")]
    return await chat.send(
        "Write the page.",
        *[_step("in_progress"), *ran, say("Written."), shell(TEST)],
        *[say("The build passes.")] * 6,
    )


async def test_the_one_round_of_end_check_is_the_last(chat: Chat) -> None:
    """No other round will run the tests that failed, so the person has to look."""
    chat.loop = chat.loop.model_copy(update={"enforcement": "end_check"})
    ended = await _only_the_build_ran(chat)
    assert (ended.outcome, named(ended)) == ("needs_you", [("unsettled", "python3 -m pytest -q")])


@pytest.mark.parametrize("asks", ["[ -d .venv ] || exit 1", "test -d .venv", "[ -e .venv ]"])
@pytest.mark.parametrize("there", [True, False])
async def test_a_question_whether_a_folder_is_there(chat: Chat, asks: str, there: bool) -> None:
    """It is answered by the folder, not only by the same line once more."""
    ended = await chat.send(
        "Write it.",
        *[_step("in_progress"), shell(asks), shell("mkdir -p .venv" if there else "true"), write()],
        *[shell(TEST), _step("done"), say("Yes."), shell(TEST), *met("Written.", 6)],
    )
    left = [] if there else [("unsettled", asks)]
    assert (ended.outcome, named(ended)) == ("checked" if there else "unchecked", left)
