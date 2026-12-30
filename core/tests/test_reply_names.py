"""The window names the file that the reply names, when it is one of the job's (TD-5600)."""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote

import pytest

from tests.chat_turns import Chat, listed, met, say, shell, write
from tests.shell_told import told
from tests.test_ending_table import project
from tests.test_first_version import GOAL, PAGE, SITE, STEPS, _made, _results, chat
from tests.test_shell_tools import _python
from tests.test_work_points import posix
from tstd.kept_rules import said_by_user, wrote_since_goal
from tstd.protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    TaskListItem,
    TodoLoop,
    UserTurn,
)
from tstd.reply_names import named_in_reply
from tstd.result_files import result_files, said_in, told_before
from tstd.session import Session

__all__ = ["chat", "project", "told"]


def _picked(root: Path, reply: str, files: Sequence[str], *steps: str) -> list[str]:
    items = [TaskListItem(content=step, status="done") for step in steps]
    return result_files(files, root, GOAL, items, ignored=lambda paths: (), reply=reply)


# ── The order ────────────────────────────────────────────────────────────


def test_the_goal_and_the_list_then_the_reply_then_what_changed_last(tmp_path: Path) -> None:
    files = _made(tmp_path, "cards.html", "plan.md", "notes.md")
    reply = "The cards are in `cards.html`."
    assert _picked(tmp_path, reply, files, "Write plan.md") == ["plan.md"]
    assert _picked(tmp_path, reply, files) == ["cards.html"]
    assert _picked(tmp_path, "The cards are ready.", files) == ["notes.md"]


def test_what_the_reply_names_is_ordered_as_what_the_goal_names(tmp_path: Path) -> None:
    files = _made(tmp_path, "index.html", "a.md", "b.md", "c.md", "make.py")
    reply = "I wrote make.py, a.md, b.md, c.md and index.html."
    assert _picked(tmp_path, reply, files) == ["index.html", "c.md", "b.md"]


def test_source_code_that_the_reply_names_comes_last(tmp_path: Path) -> None:
    files = _made(tmp_path, "cards.html", "make.py", "style.css", "dist/tea.AppImage")
    assert _picked(tmp_path, "All of it is in `make.py`.", files) == ["cards.html"]
    assert _picked(tmp_path, "Run `make.py`, then see cards.html.", files) == ["cards.html"]
    assert _picked(tmp_path, "Start dist/tea.AppImage.", files) == ["dist/tea.AppImage"]
    # What changed last is a page or a document, never a program.
    assert _picked(tmp_path, "Done.", files) == ["cards.html"]
    # The goal and the list stand above all of it, also with source code.
    assert _picked(tmp_path, "See cards.html.", files, "Write make.py") == ["make.py"]


@pytest.mark.parametrize(
    ("made", "beside"),
    [
        ("parts/cup holder.stl", "README.md"),
        ("cup.step", "README.md"),
        ("prices.csv", "report.py"),
        ("prices.xlsx", "report.py"),
        ("site.zip", "index.html"),
        ("song.mp3", "notes.md"),
        ("film.mp4", "notes.md"),
        ("sales.ipynb", "notes.md"),
        ("board.kicad_pcb", "notes.md"),
        ("result.xyzzy", "index.html"),
        ("bin/tea", "notes.md"),
    ],
)
def test_any_kind_of_work_that_the_reply_names_is_a_result(
    tmp_path: Path, made: str, beside: str
) -> None:
    """A print part, a table, a bundle, or a kind that nobody here knows: only source code
    stands behind the page or document that changed last."""
    files = _made(tmp_path, made, beside)
    assert _picked(tmp_path, f"It is in `{made}`.", files) == [made]


def test_what_only_tells_about_the_work_is_not_opened_first(tmp_path: Path) -> None:
    files = _made(tmp_path, "cup.stl", "README.md")
    reply = "The part is in cup.stl, and README.md says how to print it."
    assert _picked(tmp_path, reply, files) == ["cup.stl", "README.md"]
    assert _picked(tmp_path, "Done.", files) == ["README.md"]


CODE = [
    *("src/main.py", "lib.rs", "build.sh", "App.svelte", "cup.scad", "query.sql"),
    *("package.json", "pyproject.toml", "ci.yml", "uv.lock", "go.sum", ".gitignore"),
    *("Makefile", "Dockerfile.dev", "requirements-dev.txt", "CMakeLists.txt"),
]


@pytest.mark.parametrize("name", CODE)
def test_scripts_sources_configs_and_lock_files_are_source_code(tmp_path: Path, name: str) -> None:
    files = _made(tmp_path, "cards.html", name)
    assert _picked(tmp_path, f"I changed `./{name}`.", files) == ["cards.html"]


def test_a_job_of_code_alone_names_what_its_reply_names(tmp_path: Path) -> None:
    files = _made(tmp_path, *CODE)
    assert _picked(tmp_path, "Start src/main.py.", files) == ["src/main.py"]
    assert _picked(tmp_path, "It is in lib.rs and build.sh.", files) == ["build.sh", "lib.rs"]
    assert _picked(tmp_path, "The tests pass.", files) == []


def test_a_file_that_the_job_did_not_change_is_none(tmp_path: Path) -> None:
    """The job read it, or another chat works on it."""
    _made(tmp_path, "data.html", "docs/notes.md")
    files = _made(tmp_path, "cards.html", "notes.md")
    reply = "I took the names from `data.html` and docs/notes.md."
    assert _picked(tmp_path, reply, files) == ["notes.md"]  # the last changed, as without a name
    assert named_in_reply(reply, files, tmp_path) == []


# ── What is a name ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "reply",
    [
        "The cards are in cards.html.",
        "**cards.html** has them: open it.",
        "Is it Cards.html? Yes.",
        "See [the cards](cards.html).",
        "See [the cards](./out/cards.html#top 'The cards').",
        "Open ./out/cards.html, please",
        "- `out/cards.html`: the cards\n- the rest is as it was",
        "I put them into \u201ccards.html\u201d (12 cards)",
        "out\\cards.html is ready",
        "カードはcards.htmlにあります",
        "1. First:\n\n    cards.html has the cards",
    ],
)
def test_so_a_reply_names_a_file(tmp_path: Path, reply: str) -> None:
    files = _made(tmp_path, "out/cards.html", "plan.md")
    assert named_in_reply(reply, files, tmp_path) == ["out/cards.html"]
    whole = f"It is {tmp_path}/out/cards.html, or [here](file://{tmp_path}/out/cards.html)."
    assert named_in_reply(whole, files, tmp_path) == ["out/cards.html"]


@pytest.mark.parametrize(
    "reply",
    [
        "The cards are ready.",
        "The old ones are in cards.html.bak and in my-cards.html",
        "It is at https://example.com/cards.html now",
        "I made cards.html-old.zip",
        "Run `python3 -m http.server cards.html`",
        "```\ncp a.html cards.html\n```",
        "~~~html\ncards.html\n```\n~~~",
        "```\ncards.html, and the block never ends",
        "> ```\n> cards.html\n> ```",
        "Do this:\n\n    open cards.html\n\n    open cards.html again\n",
    ],
)
def test_so_it_does_not(tmp_path: Path, reply: str) -> None:
    files = _made(tmp_path, "cards.html", "plan.md")
    assert named_in_reply(reply, files, tmp_path) == []


def test_a_name_counts_beside_a_block_that_has_another(tmp_path: Path) -> None:
    files = _made(tmp_path, "cards.html", "plan.md")
    reply = "The cards are in cards.html:\n\n```\ncat plan.md\n```\n\nI looked at each."
    assert named_in_reply(reply, files, tmp_path) == ["cards.html"]


def test_a_name_of_two_files_means_neither(tmp_path: Path) -> None:
    files = _made(tmp_path, "report.md", "old/report.md", "de/index.html", "en/index.html")
    assert named_in_reply("report.md and index.html are ready", files, tmp_path) == []
    assert _picked(tmp_path, "report.md and index.html are ready", files) == ["en/index.html"]
    reply = "Read ./report.md, and `en/index.html`."
    assert named_in_reply(reply, files, tmp_path) == ["report.md", "en/index.html"]


def test_capitals_tell_two_files_apart(tmp_path: Path) -> None:
    files = _made(tmp_path, "Cards.html", "x.md")
    (tmp_path / "cards.html").write_text("small")
    files = ["Cards.html", "cards.html", "x.md"]
    assert named_in_reply("See Cards.html", files, tmp_path) == ["Cards.html"]
    assert named_in_reply("See ./cards.html", files, tmp_path) == ["cards.html"]
    assert named_in_reply("See CARDS.html", files, tmp_path) == []


@pytest.mark.parametrize(
    "name",
    [
        "tea cards.html",
        "Kärtchen für Oma (neu).html",
        "tarjetas de té ñandú.html",
        "カード 一覧.html",
        "बिल सूची.html",
        "it's 50% done, really.html",
        "my_cards [v2] #1.html",
        "-first- & last.html",
        "🫖 cards.html",
    ],
)
def test_names_with_spaces_and_odd_letters(tmp_path: Path, name: str) -> None:
    files = _made(tmp_path, f"out/{name}", "cards.md")
    apart = unicodedata.normalize("NFD", name)
    marked = name.replace("_", "\\_").replace("[", "\\[").replace("]", "\\]")
    ways = [f"`{name}`", f"in {name}.", f"**{marked}**", f'"{apart}"', f"out/{name} is ready"]
    ways += [f"[here](out/{quote(name)})", f"[here](<out/{name}>)"]
    for way in ways:
        assert named_in_reply(f"See {way}", files, tmp_path) == [f"out/{name}"], way


def test_a_longer_name_is_not_the_file_whose_name_ends_it(tmp_path: Path) -> None:
    files = _made(tmp_path, "tea cards.html", "cards.html")
    assert named_in_reply("See tea cards.html", files, tmp_path) == ["tea cards.html"]
    # The job only read the longer one.
    assert named_in_reply("I read `tea cards.html`", ["cards.html"], tmp_path) == []
    assert named_in_reply("I read **my tea cards.html**", ["cards.html"], tmp_path) == []
    (tmp_path / "tea cards.html").unlink()
    assert named_in_reply("I made tea cards.html", ["cards.html"], tmp_path) == ["cards.html"]


def test_a_word_is_no_file(tmp_path: Path) -> None:
    files = _made(tmp_path, "notes", "tea cards", "bin/start")
    assert named_in_reply("My notes on the tea cards: start", files, tmp_path) == []
    assert named_in_reply("Run bin/start.", files, tmp_path) == ["bin/start"]


def test_a_long_reply_and_many_files_take_no_time(tmp_path: Path) -> None:
    files = [f"site/part {n}/page-{n}.html" for n in range(3000)]
    replies = ["](" + "a" * 60_000, "`" * 60_000, "- (" * 20_000, " \n" * 30_000 + "page-7.html"]
    began = time.process_time()
    found = [named_in_reply(reply, files, tmp_path) for reply in replies]
    assert found == [[], [], [], ["site/part 7/page-7.html"]]
    assert time.process_time() - began < 20


# ── In a job ─────────────────────────────────────────────────────────────


@posix
async def test_the_first_round_names_what_the_reply_names(chat: Chat) -> None:
    build = [write(PAGE, "cards.html"), write("My notes", "notes.md"), listed(*STEPS, goal=SITE)]
    reply = say("The cards are in cards.html.")
    await chat.send("Make tea cards.", *build, reply, shell("true"), *met("Checked.", 5))
    assert _results(chat)[0][2] == ["cards.html"]


@posix
async def test_a_file_that_a_command_made_can_be_named(chat: Chat) -> None:
    line = _python("open('tea cards.html', 'w').write('Tea'); open('z.md', 'w').write('z')")
    build = [shell(line), listed(*STEPS, goal=SITE), say("They are in `tea cards.html`.")]
    await chat.send("Make tea cards.", *build, shell("true"), *met("Checked.", 5))
    assert _results(chat)[0][2] == ["tea cards.html"]


# ── A turn that the app began ────────────────────────────────────────────


def _turn(seq: int, content: str = "Go", *, app: bool = False) -> UserTurn:
    """*app*: a command in the background has ended, and the app wakes the agent (TD-5602)."""
    return UserTurn(session_id="s", turn_id=f"t{seq}", content=content, from_app=app, seq=seq)


def _first(seq: int) -> TodoLoop:
    return TodoLoop(session_id="s", kind="review_started", round=1, result=["a.md"], seq=seq)


def test_a_turn_that_the_app_began_goes_on_with_the_job() -> None:
    woken = [_turn(1), _first(2), _turn(3, "The build ended.", app=True)]
    assert told_before(woken, None, goes_on=False)
    assert not told_before([_turn(1), _first(2), _turn(3)], None, goes_on=False)


async def test_its_words_are_not_the_persons() -> None:
    session = Session("/tmp/ws")
    for event in (
        _turn(1, "Make a page"),
        TodoLoop(session_id=session.id, kind="goal_set", goal=GOAL, seq=2),
        _turn(3, "The command `make` ended.", app=True),
    ):
        await session.event_log.add(event)
    assert not wrote_since_goal(session)
    assert said_by_user(session) == ["Make a page"]
    await session.event_log.add(_turn(4, "In Spanish, please"))
    assert wrote_since_goal(session)


def test_what_was_said_before_the_app_woke_the_agent_is_on_the_screen_too() -> None:
    events = [
        _turn(1),
        AssistantDelta(session_id="s", delta="It is cards.html.", response_id="a", seq=2),
        _turn(3, "npm test has ended.", app=True),
        AssistantDelta(session_id="s", delta="The tests pass.", response_id="b", seq=4),
    ]
    assert said_in(events) == "It is cards.html.\n\nThe tests pass."
    theirs = [*events[:2], _turn(3, "Do the tests pass?"), events[3]]
    assert said_in(theirs) == "The tests pass."


def test_only_the_reply_on_the_screen_is_read() -> None:
    """The answer about a step went to the app alone, and names a file of its own."""
    events = [
        _turn(1),
        AssistantModel(session_id="s", response_id="a", tier="brain", model="m", clean=True, seq=2),
        _for_app("Yes, notes.md has them all.\n", 3),
        AssistantDelta(session_id="s", delta="They are in ", response_id="a", seq=4),
        AssistantDelta(session_id="s", delta="cards.html.", response_id="a", seq=5),
        _for_app("Goal: met", 6),
    ]
    assert said_in(events) == "They are in cards.html."


def _for_app(text: str, seq: int) -> AssistantReasoning:
    return AssistantReasoning(session_id="s", delta=text, response_id="a", for_app=True, seq=seq)
