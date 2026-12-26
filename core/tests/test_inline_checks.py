"""Checks whose code stands on the command line: ``python3 - <<'PY'``, ``node -e`` (TD-5521).

The agent looks for "Chess Club" where its page says "Chess club". The check fails, the
agent mends the check, and everything passes. The first text can never pass, and nobody
will run it again.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, listed, named, say, shell, write
from tests.test_ending_table import BUILD, TEST, project
from tstd.check_commands import inline_program, read_line
from tstd.mock import Script
from tstd.protocol import TurnComplete
from tstd.work_checks import shown_command

__all__ = ["project"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

LOOKS_FOR = "assert '{}' in open('notes.py').read()"
FORMS = {
    "heredoc": "python3 - <<'PY'\n{}\nPY",
    "no dash": "python3 <<'PY'\n{}\nPY",
    "stdin": "python3 /dev/stdin <<'PY'\n{}\nPY",
    "-c": 'python3 -c "{}"',
}
SLIP, RIGHT = (FORMS["heredoc"].format(LOOKS_FOR.format(name)) for name in ("Chess Club", "Chess"))
PAGE = "Write the page of the chess club."


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def _job(*checks: str, path: str = "notes.py") -> list[Script]:
    ran = [shell(check) for check in checks]
    item = f"Write {path}"
    return [
        *[listed((item, "in_progress"), goal=GOAL), write("Chess club", path), *ran],
        *[listed((item, "done"), goal=GOAL), say("It is written."), *ran, *[say("Fine.")] * 4],
    ]


def _before(ended: TurnComplete) -> list[tuple[str, str]]:
    return [(need.kind, need.text) for need in ended.before]


@pytest.mark.parametrize("form", FORMS)
async def test_a_check_that_was_wrong_once_and_then_mended(chat: Chat, form: str) -> None:
    slip, right = (FORMS[form].format(LOOKS_FOR.format(name)) for name in ("Chess Club", "Chess"))
    ended = await chat.send(PAGE, *_job(slip, right, TEST))
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_a_check_mended_in_another_form(chat: Chat) -> None:
    right = FORMS["stdin"].format(LOOKS_FOR.format("Chess"))
    ended = await chat.send(PAGE, *_job(SLIP, right, TEST))
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_the_latest_one_counts(chat: Chat) -> None:
    ended = await chat.send(PAGE, *_job(RIGHT, SLIP, TEST))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", shown_command(SLIP))])
    ended = await chat.send(PAGE, *_job(TEST, SLIP, SLIP.replace("Club", "Clubs")))
    assert ended.outcome == "needs_you"
    assert [text for _, text in named(ended)] == [shown_command(SLIP.replace("Club", "Clubs"))]


async def test_another_check_settles_none(chat: Chat) -> None:
    """Tests that pass say nothing of it, and it says nothing of the tests."""
    ended = await chat.send(PAGE, *_job(SLIP, TEST, "ruby -e 'exit 0' || true"))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", shown_command(SLIP))])
    (chat.root / "test.code").write_text("1", encoding="utf-8")
    ended = await chat.send(PAGE, *_job(TEST, RIGHT))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", TEST)])


@pytest.mark.parametrize("message", ["Now write the opening hours into it.", "continue"])
@pytest.mark.parametrize("again", [[], [RIGHT], [SLIP.replace("'PY'", "'PY' | head -3")]])
async def test_the_next_message_names_it_once(chat: Chat, message: str, again: list[str]) -> None:
    """Whatever the job is, the same file and all, and whatever it runs in its turn."""
    ended = await chat.send(PAGE, *_job(SLIP, TEST))
    left = [("unsettled", shown_command(SLIP))]
    assert (ended.outcome, named(ended)) == ("unchecked", left)
    ended = await chat.send(message, *_job(*again, TEST))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], left)
    ended = await chat.send(message, *_job(TEST))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], [])


async def test_the_rest_of_its_line_still_counts(chat: Chat) -> None:
    (chat.root / "test.code").write_text("1", encoding="utf-8")
    line = f'{TEST} && python3 -c "{LOOKS_FOR.format("Chess")}"'
    ended = await chat.send(PAGE, *_job(line, BUILD))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", line)])
    ended = await chat.send("continue", *_job(BUILD))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", line)])


@pytest.mark.parametrize(
    "command",
    [
        *["node --test", "node --inspect --test --test-reporter=spec", "tsx --test"],
        *["node --run=test", "node --check cart.js", "python3 check_page.py", "deno test"],
        *["python3 -d check_page.py -c conf.ini", "python3 -I check_page.py"],
        "ruby -W check_page.rb",
    ],
)
def test_which_checks_have_one(command: str) -> None:
    line = read_line(command)
    assert line is not None
    assert [inline_program(name) for name in line.names] == [None]


@pytest.mark.parametrize(
    "command",
    [
        *["python3 -W error -c 'f()'", "python3 -I -X dev - <<'PY'\nf()\nPY"],
        *["ruby -r json -e 'f'", "node --require ./env.js -e 'f()'", "perl -w -e 'f'"],
    ],
)
def test_which_have_none(command: str) -> None:
    line = read_line(command)
    assert line is not None
    assert [inline_program(name) is None for name in line.names] == [False]


async def test_an_inline_script_does_not_settle_the_tests(chat: Chat, project: Path) -> None:
    # What the stand-in for node ends with: `node --test`, then `node -e 'f()'`.
    (project / ".code").write_text("1", encoding="utf-8")
    (project / "f().code").write_text("0", encoding="utf-8")
    script = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), shell("node --test")]
    done = [listed(("Fix the cart", "done"), goal=GOAL), shell("node -e 'f()'")]
    ended = await chat.send("Fix the cart.", *script, *done, *[say("Fixed.")] * 5)
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", "node --test")])


async def test_a_question_in_between_takes_no_part(chat: Chat) -> None:
    """What ran to answer it neither settles the check nor is added to what is left."""
    await chat.send(PAGE, *_job(SLIP, TEST))
    await chat.send("What is 2 + 2?", shell('python3 -c "print(5 / 0)"'), say("4."))
    ended = await chat.send("Now the hours.", *_job(TEST, path="hours.py"))
    left = [("unsettled", shown_command(SLIP))]
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], left)


async def test_a_pass_with_another_text_is_no_pass_of_a_hidden_one(chat: Chat) -> None:
    """The round's only check is hidden: that another script passed before says nothing."""
    item = "Write notes.py"
    begun = [listed((item, "in_progress"), goal=GOAL), write("Chess club"), shell(RIGHT)]
    done = [listed((item, "done"), goal=GOAL), say("It is written.")]
    ended = await chat.send(
        PAGE, *begun, *done, shell(SLIP.replace("'PY'", "'PY' | head -3")), *[say("Fine.")] * 4
    )
    assert ended.outcome == "unchecked"


@pytest.mark.parametrize(
    ("command", "program"),
    [
        ("python3 - <<'PY'\nprint(1)\nPY", "python"),
        ("python3 <<'PY'\nprint(1)\nPY", "python"),
        ("cd api && python3 -u -I - <<'PY'\nprint(1)\nPY", "python"),
        ("echo 'print(1)' | python3.12", "python"),
        ("python3 -u /dev/stdin <<'PY'\nprint(1)\nPY", "python"),
        ("node /dev/fd/0 <<'JS'\nf()\nJS", "node"),
        ("python3 -c 'f()'", "python"),
        ("node -e 'f()'", "node"),
        ("node -p 'f()'", "node"),
        ("node --input-type=module --eval 'f()'", "node"),
        ("node --input-type module -e 'f()'", "node"),
        ("perl -ne 'f()'", "perl"),
        ("php -r 'f();'", "php"),
        # A script file, a module and a syntax check have a name.
        ("python3 check_a.py", None),
        ("python3 -m app.check_a", None),
        ("bash -e check_a.sh", None),
        ("node -c src/a.js", None),
        ("node -r dotenv/config a.js", None),
        ("node --test a.js", None),
        ("npm test", None),
        ("jq -e . a.json", None),
    ],
)
def test_which_checks_have_no_name(command: str, program: str | None) -> None:
    line = read_line(command)
    assert line is not None
    assert [inline_program(name) for name in line.names] == [program]
