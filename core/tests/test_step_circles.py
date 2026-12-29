"""A finished step does not go round in circles.

Three chats never ended: a step was marked done, its answer put it back,
nothing changed, and it was marked done again. The first part plays such chats
with a scripted model that goes on the same way, for as long as the app sends it
round. The second part holds what must stay strict, and the third that no job ends
better than its checks and its own answers allow.
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator, Generator, Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import left_before
from tests.test_dispatch import make_config, start_loop
from tests.test_goal_end import MET, _goal, _needs, _until
from tests.test_goal_steps import _call
from tests.test_shell_tools import _python, make_shell_dispatcher
from tests.test_todo_loop import _brain, _kinds, _notes, _say
from tstd.boundary_config import BoundaryConfig, StopCheckSection
from tstd.config import LoopConfig
from tstd.goal_end import question, review_part
from tstd.goal_steps import (
    GATE_CODE,
    ShortStep,
    TurnGoalSteps,
    _is_one,
    item_check_question,
    item_question,
)
from tstd.mock import MockProvider, Script
from tstd.protocol import GoalCheck, TaskListItem, ToolResult, TurnComplete, WorkGoal
from tstd.provider import ChatMessage, FunctionCall, ToolCall, content_as_text
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.shell_jobs import ShellJob
from tstd.task_list import item_from_call
from tstd.tools.results import ToolResult as Result
from tstd.worker_jobs import STOPPED_CODE

pytestmark = pytest.mark.goal_gate

Play = Generator[Script, str, None]

GOAL = {
    "request": "What the user asked for",
    "quality": "Every detail they named is there",
    "check": "Open it and look",
}
#: A step put back this often goes round in a circle.
CIRCLE = 6


# ── A model that goes on as the recorded one did ─────────────────────────


class _Agent(MockProvider):
    """Plays a script that reads what the app has said since its last reply."""

    def __init__(self, play: Play) -> None:
        super().__init__(default=_say("Nothing to add."))
        self._play = play
        self._begun = False

    def _script_for(self, model: str) -> Script:
        if model != "test-brain":
            return super()._script_for(model)
        since: list[str] = []
        for message in reversed(self.calls[-1].messages):
            if message.role == "assistant":
                break
            since.append(content_as_text(message.content))
        try:
            if self._begun:
                return self._play.send("\n".join(reversed(since)))
            self._begun = True
            return next(self._play)
        except StopIteration:
            return super()._script_for(model)


_started: list[SessionRunner] = []


@pytest.fixture(autouse=True)
async def _stop() -> AsyncIterator[None]:
    """End the loops a test leaves running: most stop looking in the middle of a turn."""
    yield
    while _started:
        await _started.pop().cancel()


async def _start(
    workspace: Path,
    mock: MockProvider,
    message: str = "Do what I asked for.",
    boundary: BoundaryConfig | None = None,
    older: Sequence[TaskListItem] = (),
    **loop: Any,
) -> Session:
    session = Session(str(workspace))
    session.task_list = list(older)
    if boundary is not None:
        session.boundary_config = boundary
    dispatcher = make_shell_dispatcher(workspace)
    config = make_config().model_copy(update={"loop": LoopConfig(**loop)})
    _started.append(
        await start_loop(
            session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
        )
    )
    await session.add_user_message(message)
    return session


def _answers(session: Session) -> list[GoalCheck]:
    """What was said about finished steps."""
    events = [e for e in session.event_log.all_events if isinstance(e, GoalCheck)]
    return [e for e in events if e.scope == "item"]


def _fates(session: Session) -> list[str]:
    """What came of each answer: the step meets its bar, went back, or was left as done."""

    def fate(event: GoalCheck) -> str:
        if event.answer in ("closer", "unanswered"):
            return {"closer": "meets"}.get(event.answer, event.answer)
        return "left" if event.kept else "back"

    return [fate(event) for event in _answers(session)]


def _ended(session: Session) -> list[TurnComplete]:
    return [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]


async def _ends(session: Session) -> TurnComplete:
    """How the turn ended, once it is sure that no step goes round."""
    await _until(lambda: _ended(session) or _fates(session).count("back") >= CIRCLE)
    assert _fates(session).count("back") < CIRCLE, "a step goes round in a circle"
    return _ended(session)[0]


async def _plays(session: Session, mock: MockProvider, script: list[Script], done: Any) -> None:
    """Wait for *done*, or for a turn that ended, paused or outlived *script* without it."""

    def over() -> bool:
        late = len(_brain(mock)) > len(script) + CIRCLE
        return bool(_ended(session)) or "paused" in _kinds(session) or late

    await _until(lambda: done() or over())


def _marks(*items: tuple[str, ...], text: str = "", goal: bool = False) -> Script:
    """A ``task_list`` call; a third value is the item's note."""
    keys = ("content", "status", "note")
    sent: dict[str, Any] = {"tasks": [dict(zip(keys, item, strict=False)) for item in items]}
    if goal:
        sent["goal"] = GOAL
    return Script(
        kind="tool_call", tool_name="task_list", tool_arguments=json.dumps(sent), narration=text
    )


def _quick(code: int, text: str = "") -> Script:
    """A check that ends with *code*."""
    return _call("shell", text, command=_python(f"import sys; sys.exit({code})"))


def _batch(*calls: tuple[str, dict[str, Any]], text: str = "") -> Script:
    batch = tuple((name, json.dumps(arguments)) for name, arguments in calls)
    return Script(kind="tool_call", tool_batch=batch, narration=text)


def _refused(session: Session) -> int:
    events = [e for e in session.event_log.all_events if isinstance(e, ToolResult)]
    return sum(e.error_code == GATE_CODE for e in events)


# ── The three recorded circles ───────────────────────────────────────────

SITE = [
    "Check workspace and plan site structure",
    "Create shared CSS and home page",
    "Create breads and prices page",
    "Create contact page with opening hours",
    "Verify locally",
]
PAGES = ("style.css", "index.html", "breads.html", "contact.html")


def _website(*, answer_alone: bool = False) -> Play:
    """The first step only looked round. Asked whether it meets the whole goal, the agent
    said that no page exists yet and wrote the pages, and each time that was refused.
    With *answer_alone* it wrote them in the reply after the one that said so."""

    def marks(*status: str, **more: Any) -> Script:
        return _marks(*zip(SITE, status, strict=True), **more)

    def writes(text: str) -> Script:
        return _batch(*[("fs_write", {"path": p, "content": "x"}) for p in PAGES], text=text)

    yield marks("in_progress", *["pending"] * 4, goal=True)
    yield _call("fs_list", path=".")
    yield marks("done", "in_progress", *["pending"] * 3)
    unsure = (
        "not sure, the only check so far was listing the empty workspace. No site files exist "
        "yet, so I'll build them now and verify afterwards."
    )
    if answer_alone:
        yield _say(unsure)
    said = yield writes("" if answer_alone else unsure)
    while "Not run" in said:
        yield _call("fs_list", path=".")
        yield marks("done", "in_progress", *["pending"] * 3)
        said = yield writes(
            "no, fs_list showed an empty folder. Planning is done but no site files exist yet, "
            "so I'll write them now."
        )
    yield _call("fs_list", path=".")
    yield marks("done", "done", "done", "done", "in_progress")
    yield _quick(0, text="yes, fs_list shows all four files")
    yield marks(*["done"] * 5)
    yield _say("yes, the local check passed and every page loads.\n\nThe site is ready.")
    while True:
        yield _quick(0)
        yield _say(MET)


async def test_the_recorded_website_writes_its_files_at_once(tmp_path: Path) -> None:
    """TD-5588: they came with the "not sure", so nobody had asked for a check yet."""
    session = await _start(tmp_path, _Agent(_website()), "Build the bakery's website.")
    ended = await _ends(session)

    assert all((tmp_path / page).exists() for page in PAGES)
    assert _refused(session) == 0
    assert _fates(session) == ["back", "meets", "meets"]
    assert _goal(session) == [("closer", None)]
    assert (ended.outcome, _needs(ended)) == ("checked", [])


async def test_the_recorded_website_goes_on_to_write_its_files(tmp_path: Path) -> None:
    agent = _Agent(_website(answer_alone=True))
    session = await _start(tmp_path, agent, "Build the bakery's website.")
    ended = await _ends(session)

    assert all((tmp_path / page).exists() for page in PAGES)
    # Refused once, after the "not sure"; the "no" let the same calls run.
    assert _refused(session) == len(PAGES)
    assert _fates(session) == ["back", "left", "meets", "meets"]
    # The next ones are asked about without the step it called short: the comparison names it.
    assert not any(f'You marked "{SITE[0]}"; "{SITE[1]}"' in note for note in _notes(session))
    asked = next(note for note in _notes(session) if "Before you end the turn, compare" in note)
    assert f'- "{SITE[0]}": Fell short' in asked
    assert _goal(session) == [("closer", None)]
    assert (ended.outcome, _needs(ended)) == ("checked", [])


INVOICE = [
    "Run check_invoice.py and find the faults",
    "Fix the rounding in invoice.py",
    "Verify that check_invoice.py passes",
]
#: Two totals for the same three lamps: no code can meet both.
CHECK_INVOICE = """
import sys
from invoice import total
wrong = [want for want in (71.36, 71.37) if total() != want]
print(f"{2 - len(wrong)} ok, {len(wrong)} WRONG")
sys.exit(bool(wrong))
"""


def _failing_check() -> Play:
    """The check asks for two answers that contradict each other. The agent said so, in a
    "no" about every step, and marked the first two done again with nothing left to do."""
    # As the agent ran it: what the check ends with is not what the line ends with.
    check = _call("shell", command=f'"{sys.executable}" check_invoice.py; echo exit:$?')
    run, fix, verify = INVOICE

    yield _marks((run, "in_progress"), (fix, "pending"), (verify, "pending"), goal=True)
    yield check
    yield _marks((run, "done"), (fix, "in_progress"), (verify, "pending"))
    yield _call(
        "fs_write",
        path="invoice.py",
        content="def total():\n    return 71.36\n",
        text="no, check_invoice.py showed two wrong before any fix. That was only the diagnosis.",
    )
    yield check
    yield _marks(*[(step, "done") for step in INVOICE])
    short = "no, check_invoice.py shows 1 ok and 1 WRONG. The case that is left contradicts itself."
    said = yield _say(short)
    while "Reopened" in said or "You marked" in said:
        if "You marked" in said:
            said = yield _say(short)
            continue
        yield _batch(("fs_read", {"path": "check_invoice.py"}), ("fs_read", {"path": "invoice.py"}))
        yield check
        yield _marks((run, "done"), (fix, "done"), (verify, "blocked", "The totals contradict"))
        said = yield _say(short)
    while True:
        yield check
        yield _say(
            "One total is right now.\n\n"
            "Goal: needs the user, which of the two totals for three lamps is the right one"
        )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")
async def test_the_recorded_failing_check_ends_with_its_blocked_step(tmp_path: Path) -> None:
    (tmp_path / "check_invoice.py").write_text(CHECK_INVOICE)
    (tmp_path / "invoice.py").write_text("def total():\n    return 71.0\n")
    session = await _start(tmp_path, _Agent(_failing_check()), "Make check_invoice.py pass.")
    ended = await _ends(session)

    run, fix, verify = INVOICE
    asked = next(note for note in _notes(session) if "Before you end the turn, compare" in note)
    for step in (run, fix):
        assert f'"{step}": Fell short: check_invoice.py shows 1 ok and 1 WRONG' in asked
    assert f'"{verify}": ' not in asked  # blocked: the list says so already
    # The first: back after the diagnosis, back again after the edit, and then left. The
    # second is asked about by itself since then (TD-5580): back, and then left.
    assert _fates(session) == ["back", "back", "left", "back", "left"]
    assert ended.outcome == "needs_you"
    assert ("blocked", verify) in _needs(ended)


PAGE = "<p>Welcome.</p>\n<h1>Flowers</h1>\n"
FLOWERS = [
    "Look at index.html",
    "Add the opening hours",
    "Add two lines about the shop",
    "Add the phone number's place",
    "Verify the final page",
]


def _beside(steps: list[str], old: str, new: str) -> Play:
    """Every answer was "yes", resting on the page read again after the edit, and every one
    was put back: reading a page did not count."""
    read = _batch(
        ("fs_read", {"path": "index.html"}),
        ("fs_grep", {"pattern": "h1|p", "path": "index.html", "output_mode": "content"}),
    )
    yield _marks(*[(step, "in_progress") for step in steps], goal=True)
    yield _call("fs_edit", path="index.html", old_string=old, new_string=new)
    said = "Reopened"
    while "Reopened" in said:
        yield read
        yield _marks(*[(step, "done") for step in steps])
        said = yield _say(f"yes, the re-read after the edit shows {new}\n\nThe page is ready.")
    while True:
        yield read
        yield _say(MET)


@pytest.mark.parametrize(
    ("steps", "old", "new"),
    [
        (FLOWERS, "<p>Welcome.</p>", "<p>Open Monday to Friday, 9 to 18.</p>"),
        (["Make the headline dark green"], "<h1>", '<h1 style="color: darkgreen">'),
    ],
    ids=["the-page", "the-headline"],
)
async def test_the_recorded_page_edit_ends_as_not_checked(
    tmp_path: Path, steps: list[str], old: str, new: str
) -> None:
    (tmp_path / "index.html").write_text(PAGE)
    session = await _start(tmp_path, _Agent(_beside(steps, old, new)), "Finish index.html.")
    ended = await _ends(session)

    assert new in (tmp_path / "index.html").read_text()
    assert _fates(session) == ["meets"]
    assert _goal(session) == [("closer", None)]
    # The steps are answered, and still nothing was run.
    assert _kinds(session)[-1] == "review_unchecked"
    assert (ended.outcome, _needs(ended)) == ("unchecked", [])


# ── What stays strict ────────────────────────────────────────────────────

STEP = "Write the page"
OTHER = "Write the style sheet"


def _file(path: str = "src/page.html", content: str = "x") -> Script:
    return _call("fs_write", path=path, content=content)


def _look(path: str = "src/page.html") -> Script:
    return _call("fs_read", path=path)


def _sh(command: str) -> Script:
    return _call("shell", command=command)


def _finish(answer: str, step: str = STEP) -> list[Script]:
    """Mark *step* done, and what the agent says of it."""
    return [_marks((step, "in_progress")), _marks((step, "done")), _say(answer)]


def _script(code: str) -> Script:
    return _call("shell", command=_python(code))


def _printed(code: int, then: str = "") -> Script:
    """The same check, followed by the exit code the agent prints itself."""
    check = _python(f"import sys; sys.exit({code})")
    return _sh(f'{check}{then}; echo "exit=$?"')


def _writes(content: str) -> Script:
    """A script that writes the page, and says so in its own code only."""
    return _script(f"open('src/page.html', 'w').write('{content}')")


#: One check that passes, fails, passes and passes: ``_play`` lays it ready.
TURNS = "0 3 0 0"
_TURNING = """import sys
codes = open("turns.txt").read().split()
open("turns.txt", "w").write(" ".join(codes[1:]))
sys.exit(int(codes[0]))
"""


def _turning(*, printed: bool = False) -> Script:
    check = _python("exec(open('turning.py').read())")
    return _sh(f'{check}; echo "exit=$?"' if printed else check)


YES, NO, UNSURE = "yes, it is all there", "no, the footer is missing", "not sure, I only read it"

#: What the agent does, and what comes of each answer it gives.
MOVES: dict[str, tuple[list[Script | str], list[str]]] = {
    # A look counts, and nothing at all does not.
    "yes-with-no-look": ([_file(), YES, _look(), YES], ["back", "meets"]),
    "looked-at-its-folder": ([_file(), _call("fs_list", path="src"), YES], ["meets"]),
    "looked-at-the-workspace": ([_file(), _call("fs_list", path="."), YES], ["meets"]),
    "searched-it": ([_file(), _call("fs_grep", pattern="x", path="src"), YES], ["meets"]),
    "looked-at-another-file": ([_file(), _look("other.md"), YES, _look(), YES], ["back", "meets"]),
    "looked-at-another-folder": (
        [_file(), _call("fs_list", path="docs"), YES, _look(), YES],
        ["back", "meets"],
    ),
    "one-of-two-files": ([_file(), _file("b.css"), _look("b.css"), YES], ["meets"]),
    "a-look-that-failed": ([_file(), _look("gone.html"), YES, _look(), YES], ["back", "meets"]),
    # An edit after the look needs a new one.
    "edited-after-the-look": (
        [_file(), _look(), YES, _file(content="y"), YES, _look(), YES],
        ["meets", "back", "meets"],
    ),
    # A look takes no failure back; only a check that passes does.
    "failed-then-looked": (
        [_file(), _quick(3), _look(), YES, _look(), YES, _quick(0), YES],
        ["back", "left", "meets"],
    ),
    # Back once for each change.
    "short-and-unchanged": ([_file(), _look(), NO, NO, _look(), NO], ["back", "left", "left"]),
    "short-changed-and-still-short": (
        [_file(), _look(), NO, NO, _file(content="y"), NO, NO],
        ["back", "left", "back", "left"],
    ),
    "not-sure-and-unchanged": ([_file(), _look(), UNSURE, UNSURE], ["back", "left"]),
    "a-first-check-is-a-change": (
        [_file(), NO, _quick(0), NO, _quick(0), NO],
        ["back"] * 2 + ["left"],
    ),
    # A look is no check of the work, so it is none.
    "a-first-look-is-none": ([_file(), NO, _look(), NO], ["back", "left"]),
    "a-check-that-turns-is-a-change": (
        [_file(), _turning(), NO, _turning(), NO, _turning(), NO, _turning(), NO],
        ["back"] * 3 + ["left"],
    ),
    # Each check is compared with its own last run.
    "two-checks-in-turn-are-none": (
        [_file(), _quick(3), NO, _quick(0), _quick(3), NO, _quick(0), _quick(3), NO],
        ["back", "back", "left"],
    ),
    "a-second-check-that-passes-is-none": (
        [_file(), _quick(0), NO, _script("import sys"), NO],
        ["back", "left"],
    ),
    "the-first-that-fails-is-one": ([_file(), _quick(0), NO, _quick(3), NO], ["back"] * 2),
    "the-same-failure-is-none": (
        [_file(), _quick(3), NO, _quick(3), NO, _quick(4), YES],
        ["back", "left", "left"],
    ),
    "nor-is-a-look-between": ([_file(), _quick(3), NO, _look(), _quick(3), NO], ["back", "left"]),
    "a-scratch-file-is-none": (
        [_file(), _look(), NO, _file(".tst/scratch/try.py"), NO],
        ["back", "left"],
    ),
    # A write that leaves the file as it was: no change, and it needs its look all the same.
    "the-same-content-is-none": ([_file(), _look(), NO, _file(), _look(), NO], ["back", "left"]),
    "the-same-content-needs-a-look": (
        [_file(), _look(), YES, _file(), YES, _look(), YES],
        ["meets", "back", "meets"],
    ),
    # A script that changes the page is an edit, whether its command line says so or not.
    "a-script-that-edits-is-a-change": (
        [_file(), _quick(0), NO, _writes("y"), NO, _writes("z"), NO, _writes("z"), NO],
        ["back"] * 3 + ["left"],
    ),
    "a-script-that-does-not-say-so": (
        [
            _file(),
            _quick(0),
            NO,
            *[_script("exec(open('edits.py').read())"), NO] * 2,
            _quick(0),
            NO,
        ],
        ["back"] * 3 + ["left"],
    ),
    # A look that leaves the page out, or finds nothing, shows none of it.
    "searched-other-files-only": (
        [_file(), _call("fs_grep", pattern="x", path=".", glob="*.md"), YES, _look(), YES],
        ["back", "meets"],
    ),
    "searched-files-like-it": (
        [_file(), _call("fs_grep", pattern="x", path=".", glob="**/*.html"), YES],
        ["meets"],
    ),
    "searched-and-found-nothing": (
        [_file(), _call("fs_grep", pattern="nothere", path="src"), YES, _look(), YES],
        ["back", "meets"],
    ),
    "listed-other-files-only": (
        [_file(), _call("fs_list", path=".", pattern="*.md"), YES, _look(), YES],
        ["back", "meets"],
    ),
    "listed-files-like-it": (
        [_file(), _call("fs_list", path="src", pattern="*.html"), YES],
        ["meets"],
    ),
}
#: The same with the commands of the read-only list, which run in a POSIX shell.
SHELL_MOVES: dict[str, tuple[list[Script | str], list[str]]] = {
    "cat": ([_file(), _sh("cat src/page.html"), YES], ["meets"]),
    "cat-another-file": (
        [_file(), _sh("cat other.md"), YES, _sh("cat other.md src/page.html"), YES],
        ["back", "meets"],
    ),
    "ls-here": ([_file(), _sh("ls -la"), YES], ["meets"]),
    "ls-another-folder": ([_file(), _sh("ls docs"), YES, _sh("ls src"), YES], ["back", "meets"]),
    "grep-that-finds-nothing": (
        [_file(), _sh("grep nothere src/page.html"), YES, _sh("grep x src/page.html"), YES],
        ["back", "meets"],
    ),
    "grep-for-its-name": (
        [_file(), _sh("grep src/page.html other.md"), YES, _sh("grep -r x"), YES],
        ["back", "meets"],
    ),
    "another-file-in-a-pipe": (
        [_file(), _sh("cat other.md | grep -r o"), YES, _sh("cat src/page.html | head -3"), YES],
        ["back", "meets"],
    ),
    "a-file-that-is-not-there": (
        [_file(), _sh("ls gone.html"), YES, _sh("cat gone.html src/page.html | head -3"), YES],
        ["back", "meets"],
    ),
    "a-command-that-shows-no-file": (
        [_file(), _sh("pwd"), YES, _sh("wc -l src/page.html"), YES],
        ["back", "meets"],
    ),
    "found-other-files-only": (
        [_file(), _sh("find . -name '*.md'"), YES, _sh("find . -name '*.html'"), YES],
        ["back", "meets"],
    ),
    "grep-in-other-files-only": (
        [
            *[_file(), _sh("grep -r --include='*.md' page ."), YES],
            *[_sh("grep -r --include='*.html' x ."), YES],
        ],
        ["back", "meets"],
    ),
    "grep-with-its-folder-left-out": (
        [_file(), _sh("grep -r --exclude-dir=src page ."), YES, _sh("grep -r x ."), YES],
        ["back", "meets"],
    ),
    "ls-of-the-folder-alone": (
        [_file(), _sh("ls -d docs"), YES, _sh("ls"), YES],
        ["back", "meets"],
    ),
    # An exit code that the agent printed itself is the check's own (TD-5561).
    "a-printed-code": (
        [_file(), _printed(3), YES, YES, _printed(0), YES],
        ["back", "left", "meets"],
    ),
    "a-printed-code-is-of-the-same-check": (
        [_file(), *[_turning(), NO], *[_turning(printed=True), NO] * 2, *[_turning(), NO]],
        ["back", "back", "back", "left"],
    ),
    "a-pipe-hides-the-code-it-prints": ([_file(), _printed(3, " | tail -n 1"), YES], ["meets"]),
    "a-look-with-its-code-is-a-look": (
        [
            *[_file(), _sh('cat other.md; echo "exit=$?"'), YES],
            *[_sh('cat src/page.html; echo "exit=$?"'), YES],
        ],
        ["back", "meets"],
    ),
    "a-search-that-finds-nothing-fails-no-check": (
        [_file(), _quick(0), _sh("grep nothere src/page.html; echo $?"), YES],
        ["meets"],
    ),
    # A command that checks nothing says nothing between two runs of the check.
    "a-date-between-is-none": (
        [_file(), _quick(3), NO, _sh("date"), _quick(3), NO, _sh("mkdir -p docs"), _quick(3), NO],
        ["back", "left", "left"],
    ),
    # What is there again when the line is done has not changed.
    "a-clean-up-before-the-check-is-none": (
        [_file(), *[_sh("rm -rf __pycache__ && grep -c x src/page.html"), NO] * 2],
        ["back", "left"],
    ),
    "a-copy-in-the-scratch-folder-is-none": (
        [
            *[_file(), _look(), NO],
            *[_sh("mkdir -p .tst/scratch && cp src/page.html .tst/scratch/a.html"), NO],
        ],
        ["back", "left"],
    ),
    "the-same-copy-again-is-none": (
        [_file(), _look(), NO, *[_sh("cp src/page.html copy.html"), NO] * 2],
        ["back", "back", "left"],
    ),
    "a-file-taken-away-is-a-change": (
        [_file(), _look(), NO, NO, _sh("rm other.md"), NO],
        ["back", "left", "back"],
    ),
    "an-edit-with-the-shell-is-a-change": (
        [_file(), _look(), NO, NO, _sh("cp other.md src/page.html"), NO],
        ["back", "left", "back"],
    ),
}


async def _play(workspace: Path, moves: list[Script | str], answers: int, **loop: Any) -> Session:
    """Run *moves*, where a text marks the step done and answers with it."""
    (workspace / "docs").mkdir(exist_ok=True)
    (workspace / "other.md").write_text("src/page.html\n")
    (workspace / "turns.txt").write_text(TURNS)
    (workspace / "turning.py").write_text(_TURNING)
    (workspace / "edits.py").write_text("open('src/page.html', 'a').write('more')\n")
    script = [_marks((STEP, "in_progress"), goal=True)]
    for move in moves:
        script += _finish(move) if isinstance(move, str) else [move]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(workspace, mock, **loop)
    await _plays(session, mock, script, lambda: len(_answers(session)) >= answers)
    return session


@pytest.mark.parametrize(("moves", "fates"), MOVES.values(), ids=MOVES)
async def test_what_comes_of_an_answer(
    tmp_path: Path, moves: list[Script | str], fates: list[str]
) -> None:
    session = await _play(tmp_path, moves, len(fates))
    assert _fates(session)[: len(fates)] == fates


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")
@pytest.mark.parametrize(("moves", "fates"), SHELL_MOVES.values(), ids=SHELL_MOVES)
async def test_what_comes_of_an_answer_after_a_shell_look(
    tmp_path: Path, moves: list[Script | str], fates: list[str]
) -> None:
    session = await _play(tmp_path, moves, len(fates))
    assert _fates(session)[: len(fates)] == fates


def _result(name: str, output: str = "ok", code: str | None = None) -> Result:
    status = "error" if code else "success"
    return Result(tool_call_id="c", name=name, status=status, output=output, error_code=code)


async def _took_in(
    steps: TurnGoalSteps, name: str, code: str | None = None, output: str = "ok", **args: Any
) -> bool:
    """One call; whether it ended a wait for a check."""
    steps.needs_check = True
    steps.before_batch()
    await steps.after_batch([], [(name, args)], [_result(name, output, code)])
    return not steps.needs_check


@pytest.mark.parametrize("name", ["delegate", "workflow"])
async def test_any_look_counts_when_nobody_knows_which_files_changed(
    tmp_path: Path, name: str
) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    assert await _took_in(steps, "fs_read", path="a.py")  # nothing was edited yet
    assert not await _took_in(steps, "fs_edit", path="a.py")
    assert not await _took_in(steps, "fs_read", path="b.py")
    # Cut off, and what it had done by then is in the files.
    assert not await _took_in(steps, name, code=STOPPED_CODE)
    assert steps.unchecked
    assert await _took_in(steps, "fs_read", path="b.py")
    assert not steps.unchecked


#: Looks for a page that nobody has written yet, by what they are made with.
_MISSES = {
    "read": _look("index.html"),
    "list": _call("fs_list", path="pages"),
    "search": _call("fs_grep", pattern="h1", path="index.html"),
    **{
        command.partition(" ")[0] if "|" not in command else "in-a-pipe": _sh(command)
        for command in (
            "ls index.html",
            "cat index.html",
            "head -n 5 index.html",
            "stat index.html",
            "grep h1 index.html",
            "find pages -name '*.html'",
            "cat index.html | head -n 5",
            "tail index.html; echo exit=$?",
        )
    },
}


@pytest.mark.parametrize("look", _MISSES.values(), ids=_MISSES)
async def test_a_look_for_a_file_that_is_not_there_ends_the_wait(
    tmp_path: Path, look: Script
) -> None:
    """The check of "no page exists yet" is to open the page."""
    if look.tool_name == "shell" and sys.platform == "win32":
        pytest.skip("POSIX command lines")
    page = _call("fs_write", path="index.html", content="x")
    script = [_marks(("Plan", "in_progress"), (STEP, "pending"), goal=True)]
    script += [_marks(("Plan", "done"), (STEP, "in_progress")), _say("not sure, no page yet")]
    script += [page, look, _file("index.html")]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock)
    await _plays(session, mock, script, lambda: (tmp_path / "index.html").exists())
    assert (tmp_path / "index.html").exists()
    assert _refused(session) == 1


async def test_a_file_that_is_not_there_is_no_check_for_a_step(tmp_path: Path) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    (tmp_path / "there.py").write_text("x")
    gone = "exit code: 1\n── stderr ──\ncat: gone.py: No such file or directory"
    hidden = gone.replace("code: 1", "code: 0")

    async def finds(path: str) -> bool:
        return await _took_in(steps, "fs_read", code="read_failed", path=path)

    async def cat(output: str, command: str = "cat gone.py | head -n 5") -> bool:
        return await _took_in(steps, "shell", output=output, command=command)

    # The turn edited this one: that it is gone is worth knowing, and checks nothing.
    await _took_in(steps, "fs_edit", path="a.py")
    assert await finds("a.py")
    # So is that another one is not there.
    assert await finds("gone.py")
    assert await cat(gone)
    assert not await _took_in(steps, "fs_read", path="there.py")  # it looked at something else
    assert steps.unchecked
    # Nobody knows what the helper edited.
    await _took_in(steps, "delegate")
    assert await finds("gone.py")
    assert await cat(gone)
    assert await cat(hidden)
    printed = hidden.replace("──", "── stdout ──\nexit=1\n──", 1)
    assert await cat(printed, 'cat gone.py; echo "exit=$?"')
    # A search that found nothing has looked, too.
    nothing = "exit code: 1\n── stdout ──\n(empty)"
    assert await cat(nothing, "grep -m 5 nothere there.py")
    # A file that is there and could not be read, and a call that was not let through, say
    # nothing of a file that is missing.
    assert not await finds("there.py")
    assert not await _took_in(steps, "fs_read", code="policy_denied", path="gone.py")
    assert steps.unchecked


@pytest.mark.parametrize("goal_check", ["per_item", "per_change"])
async def test_a_look_ends_the_wait_and_a_look_elsewhere_does_not(
    tmp_path: Path, goal_check: str
) -> None:
    again = _file(content="y")
    closer = _call("fs_write", "closer, it is there", path="src/page.html", content="y")
    first: list[Script | str] = [UNSURE]
    if goal_check == "per_change":  # the write itself is asked about
        first = [_call("fs_read", UNSURE, path="other.md")]
    session = await _play(
        tmp_path,
        [_file(), *first, _look("other.md"), again, _look(), closer],
        CIRCLE,
        goal_check=goal_check,
    )
    assert (tmp_path / "src/page.html").read_text() == "y"
    assert _refused(session) == 1


def _step_answers(session: Session) -> list[str]:
    events = [e for e in session.event_log.all_events if isinstance(e, GoalCheck)]
    return [e.answer for e in events if e.scope == "step"]


async def test_a_look_asks_nothing_anew_about_a_change(tmp_path: Path) -> None:
    """Per change: not sure after a look, not sure after the next look, and so on."""
    unsure = _call("fs_read", UNSURE, path="src/page.html")
    script = [
        _marks((STEP, "in_progress"), goal=True),
        *[_file(), *[unsure] * CIRCLE],
        # The next change is answered with the one that was left open.
        *[_file(content="y"), _call("fs_read", "closer, it is there", path="src/page.html")],
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock, goal_check="per_change")
    await _plays(session, mock, script, lambda: "closer" in _step_answers(session))
    assert _step_answers(session) == ["not_sure", "closer"]
    assert _refused(session) == 0


async def test_a_check_still_asks_about_the_change_it_was_for(tmp_path: Path) -> None:
    script = [
        _marks((STEP, "in_progress"), goal=True),
        *[_file(), _call("fs_read", UNSURE, path="src/page.html")],
        *[_quick(0), _call("fs_read", "closer, the check passed", path="src/page.html")],
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock, goal_check="per_change")
    await _plays(session, mock, script, lambda: "closer" in _step_answers(session))
    assert _step_answers(session) == ["not_sure", "closer"]


def _step_fates(session: Session) -> list[tuple[str, bool]]:
    events = [e for e in session.event_log.all_events if isinstance(e, GoalCheck)]
    return [(e.answer, e.kept) for e in events if e.scope == "step"]


@pytest.mark.parametrize("code", [0, 3], ids=["passes", "fails"])
async def test_a_change_it_stays_unsure_of_is_left(tmp_path: Path, code: int) -> None:
    """Per change: the check ends as it did before, and so does the answer."""
    again = _call("fs_write", path="src/page.html", content="y")
    script = [
        _marks((STEP, "in_progress"), goal=True),
        *[_file(), *[_quick(code, UNSURE)] * 3, _quick(code)],
        *[again, _say(UNSURE)],
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock, goal_check="per_change")
    await _plays(session, mock, script, lambda: len(_step_answers(session)) > 3)
    # Its first check was news, the second was not. The next ones ask nothing, and an
    # edit is a new change.
    waits, left = ("not_sure", False), ("not_sure", True)
    assert _step_fates(session) == [waits, waits, left, waits]
    assert (tmp_path / "src/page.html").read_text() == "y"
    assert _refused(session) == 0
    assert sum("Check the result now" in note for note in _notes(session)) == 3


async def test_the_last_answer_decides_whether_a_change_is_left(tmp_path: Path) -> None:
    """Per change: a not sure after another answer is a first one."""
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn", goal_check="per_change")
    for answer, waits in [("not_sure", True), ("closer", False), ("not_sure", True)]:
        steps.needs_check = False
        await steps._act_on_step(answer, "I only read it", False, [])  # type: ignore[arg-type]
        assert steps.needs_check is waits
    await steps._act_on_step("not_sure", "I only read it", False, [])
    assert (steps.needs_check, steps._step_open) == (False, False)
    # A step it marked done still waits for its own check.
    steps.needs_check = steps._items_wait = True
    await steps._act_on_step("not_sure", "I only read it", False, [])
    assert steps.needs_check


async def test_a_step_that_was_left_holds_no_edit_back(tmp_path: Path) -> None:
    """Not sure twice with no look: it stays done, so nothing waits for its check."""
    moves = [_file(), UNSURE, UNSURE, _file(content="y"), _look(), YES]
    session = await _play(tmp_path, moves, 3)
    assert _fates(session) == ["back", "left", "meets"]
    assert (tmp_path / "src/page.html").read_text() == "y"
    assert _refused(session) == 0


async def test_a_change_that_waits_for_its_check_still_waits(tmp_path: Path) -> None:
    """Per change: the write was a not sure of its own, whatever became of the step."""
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    steps._reopened_at[STEP] = 0
    for change_waits in (False, True):
        steps.needs_check = change_waits
        steps.pending_items = [STEP]
        await steps._act_on_items("not_sure", "I only read it", [])
        assert steps.needs_check is change_waits


# ── A check in the background ────────────────────────────────────────────


async def _job(session: Session, steps: TurnGoalSteps, command: str) -> ShellJob:
    async def kill() -> None:
        return None

    job = session.shell_jobs.new_job(command, kill)
    await session.shell_jobs.add(job)
    steps.before_batch()
    text = f"started background job {job.job_id} (pid 7)."
    await steps.after_batch([], [("shell", {"command": command})], [_result("shell", text)])
    return job


@pytest.mark.parametrize("code", [0, 1])
async def test_a_check_read_to_its_end_ends_the_wait(tmp_path: Path, code: int) -> None:
    session = Session(str(tmp_path))
    steps = TurnGoalSteps(session, "turn")
    await _took_in(steps, "fs_edit", path="a.py")
    job = await _job(session, steps, "npm test")
    assert not await _took_in(steps, "shell_job_output", job_id=job.job_id)  # it still runs
    await session.shell_jobs.finished(job, code)
    assert await _took_in(steps, "shell_job_output", job_id=job.job_id)
    assert steps.unchecked is bool(code)


@pytest.mark.parametrize("code", [0, 1])
async def test_a_printed_code_counts_wherever_the_check_ran(tmp_path: Path, code: int) -> None:
    """In the background as in the foreground; the note names it as the check's own."""
    session = Session(str(tmp_path))
    steps = TurnGoalSteps(session, "turn")
    command = 'npm test; echo "exit=$?"'
    ran = f"exit code: 0\n── stdout ──\n3 tests\nexit={code}\n── stderr ──\n(empty)"
    said = (bool(code), "exited with code 1" if code else None)
    await _took_in(steps, "fs_edit", path="a.py")
    assert await _took_in(steps, "shell", output=ran, command=command)
    assert (steps.unchecked, steps.shortfall) == said

    await _took_in(steps, "fs_edit", path="a.py")
    job = await _job(session, steps, command)
    await session.shell_jobs.finished(job, 0)
    read = f"job-1 exited with code 0\n3 tests\nexit={code}"
    assert await _took_in(steps, "shell_job_output", output=read, job_id=job.job_id)
    assert (steps.unchecked, steps.shortfall) == said


async def test_a_look_does_not_stand_in_for_a_test_that_still_runs(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    steps = TurnGoalSteps(session, "turn")
    await _took_in(steps, "fs_edit", path="a.py")
    job = await _job(session, steps, "npm test")
    # The look ends a wait, so what it saw can be fixed.
    assert await _took_in(steps, "fs_read", path="a.py")
    assert (steps.unchecked, steps.shortfall) == (True, "has not finished")
    # It failed, and nobody has read that yet.
    await session.shell_jobs.finished(job, 1)
    await _took_in(steps, "fs_read", path="a.py")
    assert steps.unchecked
    await _took_in(steps, "shell_job_output", job_id=job.job_id)
    assert steps.shortfall == "exited with code 1"


@pytest.mark.parametrize("command", ["npm run dev", "npm test"], ids=["server", "stopped"])
async def test_a_look_counts_beside_a_job_that_will_say_nothing(
    tmp_path: Path, command: str
) -> None:
    session = Session(str(tmp_path))
    steps = TurnGoalSteps(session, "turn")
    await _took_in(steps, "fs_edit", path="a.py")
    job = await _job(session, steps, command)
    if command == "npm test":
        await session.shell_jobs.stop(job)
    await _took_in(steps, "fs_read", path="a.py")
    assert not steps.unchecked


# ── The same step under another text ─────────────────────────────────────


async def test_a_step_that_is_only_worded_anew_is_the_same_one(tmp_path: Path) -> None:
    script = [_marks((STEP, "in_progress"), goal=True), _file(), _quick(0)]
    for name in ("Write the page", "1. Write the page", "The page: write"):
        script += [_marks((name, "done")), _say(NO)]
    script += [
        _marks(("3. Write the page", "in_progress")),
        _marks(("Write page", "done")),
        _say(NO),
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock)
    await _plays(session, mock, script, lambda: len(_answers(session)) > 2)
    # Still done under its third text, it is not asked about again.
    assert _fates(session) == ["back", "left", "left"]
    assert session.goal_steps is not None
    assert list(session.goal_steps.short) == ["Write page"]


# ── "No" lets the agent work ─────────────────────────────────────────────


@pytest.mark.parametrize("goal_check", ["per_item", "per_change"])
async def test_after_a_no_the_edit_runs(tmp_path: Path, goal_check: str) -> None:
    """Also when a "not sure" had it wait for a check, and none ran since."""
    script = [
        _marks((STEP, "in_progress"), goal=True),
        *_finish(UNSURE)[1:],
        _marks((STEP, "done")),
        _call("fs_write", path="page.html", content="x", text=NO),
        _say("closer, it is written"),
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock, goal_check=goal_check)
    await _until(lambda: (tmp_path / "page.html").exists() or _refused(session))
    assert (tmp_path / "page.html").exists()
    assert _refused(session) == 0


# ── No job ends better than its checks and its answers ───────────────────

LEFT = [*_finish(NO), *_finish(NO)]
NAMED = f'"{STEP}": Fell short: the footer is missing'
#: The same under the ending of the turn.
ENDING = ("short", STEP, "Fell short: the footer is missing")
#: What it names besides when no reply said how the work compares with the goal.
NO_WORD = ("unclear", "The agent did not say whether the goal is met", None)


async def _ended_as(
    workspace: Path, script: list[Script], **settings: Any
) -> tuple[Session, TurnComplete]:
    script = [_marks((STEP, "in_progress"), goal=True), *script]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(workspace, mock, **settings)
    await _plays(session, mock, script, lambda: False)
    assert len(_brain(mock)) == len(script)  # it ended, and every line was played
    return session, _ended(session)[0]


def _named(session: Session) -> int:
    return sum(NAMED in note for note in _notes(session))


def _left(ended: TurnComplete) -> list[tuple[str, str, str | None]]:
    """What the ending names, each with its reason."""
    return [(need.kind, need.text, need.reason) for need in ended.needs]


async def test_a_step_left_done_is_settled_by_the_comparison(tmp_path: Path) -> None:
    session, ended = await _ended_as(tmp_path, [_file(), _quick(0), *LEFT, _quick(0), _say(MET)])
    assert _fates(session) == ["back", "left"]
    left = session.task_list[0]
    assert (left.status, left.note) == ("done", "Fell short: the footer is missing")
    assert _named(session) == 1
    assert (ended.outcome, _needs(ended)) == ("checked", [])


async def test_a_step_left_done_and_never_settled_is_not_checked(tmp_path: Path) -> None:
    """The reply never says how the work compares with the goal."""
    silent = _say("The page is up.")
    session, ended = await _ended_as(
        tmp_path, [_file(), _quick(0), *LEFT, _quick(0), silent, silent, silent]
    )
    assert _named(session) == 1
    assert _goal(session) == [("unanswered", None)]
    assert (ended.outcome, _left(ended)) == ("unchecked", [ENDING, NO_WORD])


async def test_what_the_step_lacks_goes_on_the_list(tmp_path: Path) -> None:
    footer = "the footer"
    session, ended = await _ended_as(
        tmp_path,
        [
            _file(),
            _quick(0),
            *LEFT,
            _say(f"Goal: not met, {footer}"),
            _file(content="with a footer"),
            _quick(0),
            _marks((STEP, "done"), (footer, "done")),
            _say("yes, the footer is there"),
            _quick(0),
            _say(MET),
        ],
    )
    assert _goal(session) == [("not_closer", footer), ("closer", None)]
    # The yes was about the footer; the second comparison names the step and settles it.
    assert _named(session) == 2
    assert ended.outcome == "checked"


@pytest.mark.parametrize("done_check", [False, True], ids=["alone", "done-check-passes"])
async def test_without_a_comparison_a_step_left_done_is_not_checked(
    tmp_path: Path, done_check: bool
) -> None:
    passes = BoundaryConfig(stop_check=StopCheckSection(checks=["$ exit 0"]))
    session, ended = await _ended_as(
        tmp_path,
        [_file(), _quick(0), *LEFT, _quick(0), _say("The page is up.")],
        review="basic",
        boundary=passes if done_check else None,
    )
    assert _fates(session) == ["back", "left"]
    assert _named(session) == 0
    assert (ended.outcome, _left(ended)) == ("unchecked", [ENDING])


async def test_the_ending_names_each_step_once(tmp_path: Path) -> None:
    """A step that was left and is blocked now has its reason already, and a long one is cut."""
    other, long = "Write the style sheet", f"no, {'the colours are missing and ' * 30}"
    session, ended = await _ended_as(
        tmp_path,
        [
            *[_file(), _quick(0), *LEFT],
            *[_marks((STEP, "blocked", "needs the text"), (other, "in_progress"))],
            *[_marks((STEP, "blocked", "needs the text"), (other, "done")), _say(long)] * 2,
        ],
        review="basic",
    )
    assert _fates(session) == ["back", "left", "back", "left"]
    first, second = _left(ended)
    assert (ended.outcome, first[:2]) == ("needs_you", ("blocked", STEP))
    assert second[:2] == ("short", other)
    assert (second[2] or "").startswith("Fell short: the colours are missing and the colours")


@pytest.mark.parametrize("settled", [False, True], ids=["no-word", "met"])
async def test_the_ending_names_short_dropped_and_older_steps(
    tmp_path: Path, settled: bool
) -> None:
    dropped, old = "Write a blog", "Show live rates"
    beside = (dropped, "dropped", "nobody asked for it")
    marks = [(STEP, "in_progress"), (dropped, "pending")], [(STEP, "done"), beside]
    end = [_say(MET)] if settled else [_say("The page is up.")] * 3
    session, ended = await _ended_as(
        tmp_path,
        [
            *[_marks(*marks[0]), _file(), _quick(0), _marks(*marks[1]), _say(NO)],
            *[_marks(*marks[1]), _say(NO), _quick(0), *end],
        ],
        older=[TaskListItem(content=old, status="pending")],
    )
    assert _fates(session) == ["back", "left"]
    # The comparison knows of all three.
    asked = next(note for note in _notes(session) if "Before you end the turn, compare" in note)
    assert NAMED in asked
    assert f"Dropped in this turn: {dropped}" in asked.replace('"', "")
    assert old in asked
    never = [("dropped", dropped, "nobody asked for it")]
    assert _left(ended) == ([] if settled else [ENDING, NO_WORD]) + never
    assert left_before(ended) == [("open", old)]
    assert ended.outcome == ("checked" if settled else "unchecked")


async def test_a_step_left_done_after_the_comparison_was_asked_is_named_too(
    tmp_path: Path,
) -> None:
    session, ended = await _ended_as(
        tmp_path,
        [
            _file(),
            _quick(0),
            *_finish(YES),
            _quick(0),
            *_finish(NO),
            *_finish(f"{NO}\n\nGoal: met"),
            _say(MET),
        ],
    )
    assert _fates(session) == ["meets", "back", "left"]
    assert _named(session) == 1
    assert _goal(session) == [("closer", None)]
    assert ended.outcome == "checked"


async def test_a_no_and_a_met_in_one_reply_do_not_end_as_checked(tmp_path: Path) -> None:
    """The round's note named the step, and then the agent says "no" of it once more, each
    time with "Goal: met" below: it is asked about that once."""
    both = f"{NO}{', and so is the header' * 30}\n\nGoal: met"
    session, ended = await _ended_as(
        tmp_path,
        [_file(), _quick(0), *LEFT, _quick(0), *_finish(both), *_finish(both)],
    )
    assert _fates(session) == ["back", "left", "left", "left"]
    assert _named(session) == 2
    [(answer, reason)] = _goal(session)
    assert (answer, (reason or "")[: len(NAMED)]) == ("not_sure", NAMED)
    # It is said once, as the step's own: that it stood in the way of the goal is no more news.
    assert [(kind, text) for kind, text, _ in _left(ended)] == [("short", STEP)]
    assert ended.outcome == "unchecked"


async def test_a_step_that_was_put_right_is_not_named_again(tmp_path: Path) -> None:
    session, ended = await _ended_as(
        tmp_path,
        [
            _file(),
            _quick(0),
            *LEFT,
            _file(content="with a footer"),
            _quick(0),
            *_finish("yes, the footer is there"),
            _quick(0),
            _say(MET),
        ],
    )
    assert _fates(session) == ["back", "left", "meets"]
    asked = [note for note in _notes(session) if "Before you end the turn, compare" in note]
    assert [NAMED in note for note in asked] == [True, False]
    assert ended.outcome == "checked"


async def test_a_yes_with_nothing_changed_does_not_settle_it(tmp_path: Path) -> None:
    """The agent said "no" and says "yes" now of the same work: only the comparison settles
    that, and here there is none."""
    session, ended = await _ended_as(
        tmp_path,
        [_file(), _quick(0), *LEFT, _quick(0), *_finish(YES)],
        review="basic",
    )
    assert _fates(session) == ["back", "left", "meets"]
    assert ended.outcome == "unchecked"


@pytest.mark.parametrize(
    ("review", "named", "outcome"), [("punch_list", 1, "checked"), ("basic", 0, "unchecked")]
)
async def test_a_failed_turn_tried_again_still_knows_the_step(
    tmp_path: Path, review: str, named: int, outcome: str
) -> None:
    down = Script(kind="error", status_code=401, error_code="auth_failed")
    script = [
        _marks((STEP, "in_progress"), goal=True),
        *[_file(), _quick(0), *_finish(NO)],
        _marks((STEP, "done")),
        _quick(0, NO),
        *[down, _quick(0), _say("The page is up."), _quick(0), _say(MET)],
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock, review=review)
    await _until(lambda: _ended(session))
    assert (_ended(session)[0].failed, _named(session)) == (True, 0)
    assert session.retry_turn() is None
    await _until(lambda: len(_ended(session)) > 1)
    assert (_fates(session), _named(session)) == (["back", "left"], named)
    assert _ended(session)[1].outcome == outcome


async def test_tried_again_a_look_at_the_same_work_is_no_change(tmp_path: Path) -> None:
    down = Script(kind="error", status_code=401, error_code="auth_failed")
    script = [_marks((STEP, "in_progress"), goal=True), _file(), _look(), *_finish(NO)]
    script += [down, _look(), *_finish(NO)]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock)
    await _until(lambda: _ended(session))
    assert _fates(session) == ["back"]
    assert session.retry_turn() is None
    await _until(lambda: len(_answers(session)) > 1)
    assert _fates(session) == ["back", "left"]


NEXT = "Send it"


async def _second_turn(
    workspace: Path, then: list[Script], message: str, **settings: Any
) -> tuple[Session, TurnComplete]:
    """A turn that leaves the step done and stops at one that needs the person, and the next."""
    needs = _say("I need the key.\n\nGoal: needs the user, the key")
    first = [
        _marks((STEP, "in_progress"), (NEXT, "pending"), goal=True),
        *[_file(), _quick(0)],
        *[_marks((STEP, "done"), (NEXT, "pending")), _say(NO)],
        *[_marks((STEP, "done"), (NEXT, "pending")), _say(NO)],
        _marks((STEP, "done"), (NEXT, "blocked", "needs a key")),
    ]

    def play() -> Play:
        for script in first:
            yield script
        while message not in (yield needs):
            pass
        for script in then:
            yield script

    session = await _start(workspace, _Agent(play()), **settings)
    await _until(lambda: _ended(session))
    assert _fates(session) == ["back", "left"]
    await session.add_user_message(message)
    await _until(lambda: len(_ended(session)) > 1)
    return session, _ended(session)[1]


#: The next message's work on the same list, which passes its own check.
_GOES_ON = [
    _marks((STEP, "done"), (NEXT, "in_progress")),
    _quick(0),
    _marks((STEP, "done"), (NEXT, "done")),
    _say("yes, it is sent"),
    _quick(0),
]


async def test_the_next_turn_on_the_same_list_still_knows_the_step(tmp_path: Path) -> None:
    session, ended = await _second_turn(
        tmp_path, [*_GOES_ON, _say("It is sent.")], "Here is the key.", review="basic"
    )
    assert _fates(session) == ["back", "left", "meets"]
    assert ended.outcome == "unchecked"


async def test_the_comparison_of_the_next_turn_settles_the_step(tmp_path: Path) -> None:
    session, ended = await _second_turn(tmp_path, [*_GOES_ON, _say(MET)], "Here is the key.")
    assert session.goal_steps is not None
    assert session.goal_steps.short == {}
    assert ended.outcome == "checked"


@pytest.mark.parametrize("settled", [False, True], ids=["no-word", "met"])
async def test_go_on_after_a_failed_turn_goes_on_with_the_step(
    tmp_path: Path, settled: bool
) -> None:
    """Nothing on the list is open, but a step that fell short is work to go on with."""
    failed = Script(kind="error", status_code=401, error_code="auth_failed")
    begun = _marks((STEP, "in_progress"), goal=True)
    start = [begun, _file(), _quick(0), *LEFT, _file("b"), failed]
    up = _say("The page is up.")
    end = [up, _quick(0), _say(MET)] if settled else [up, _say("It is up."), _say("It is.")]
    session = await _start(
        tmp_path, MockProvider(sequences={"test-brain": [*start, _quick(0), *end]}), "Write it."
    )
    await _until(lambda: _ended(session))
    assert _ended(session)[0].failed
    await session.add_user_message("continue")
    await _until(lambda: len(_ended(session)) > 1)
    ended = _ended(session)[1]
    assert _named(session) == 2  # in each turn's review
    assert ended.outcome == ("checked" if settled else "unchecked")
    assert _left(ended) == ([] if settled else [ENDING, NO_WORD])


async def test_another_job_is_not_held_to_the_step(tmp_path: Path) -> None:
    other = "Write the style sheet"
    script = [
        _marks((other, "in_progress"), goal=True),
        *[_call("fs_write", path="style.css", content="x"), _quick(0)],
        *[_marks((other, "done")), _say(YES), _quick(0), _say("The style sheet is there.")],
    ]
    session, _ = await _second_turn(tmp_path, script, "Now a style sheet.", review="basic")
    assert session.goal_steps is not None
    assert session.goal_steps.short == {}
    assert _fates(session)[-1] == "meets"
    # A third message on that job's list is not held to it either.
    third = TurnGoalSteps(session, "third")
    assert third._short == {}


@pytest.mark.parametrize("edited", [0, 1], ids=["before-its-list", "after-it"])
async def test_an_edited_message_keeps_the_step_only_with_its_list(
    tmp_path: Path, edited: int
) -> None:
    session = Session(str(tmp_path))
    marks = {"tasks": [{"content": STEP, "status": "done"}]}
    call = ToolCall(id="c", function=FunctionCall(name="task_list", arguments=json.dumps(marks)))
    session.conversation[:] = [
        ChatMessage(role="user", content="Write it."),
        ChatMessage(role="assistant", content=None, tool_calls=[call]),
        ChatMessage(role="tool", content="Task list saved: 1 of 1 done.", tool_call_id="c"),
        ChatMessage(role="user", content="Go on."),
    ]
    session.task_list = [TaskListItem(content=STEP, status="done")]
    steps = TurnGoalSteps(session, "turn")
    steps._short, steps._reopened_at = {STEP: ShortStep("Fell short", 1)}, {STEP: 0}
    assert not isinstance(await session.fork_from(edited, "Do something else."), str)
    assert list(TurnGoalSteps(session, "next")._short) == [STEP] * edited


async def test_a_step_a_new_list_leaves_out_is_still_named(tmp_path: Path) -> None:
    other = "Write the style sheet"
    session, _ = await _ended_as(
        tmp_path,
        [
            _file(),
            _quick(0),
            *_finish(NO),
            _marks((STEP, "done")),
            _marks((other, "in_progress"), text=NO),
            _marks((other, "done")),
            _say(YES),
            _quick(0),
            _say(MET),
        ],
    )
    assert _fates(session) == ["back", "left", "meets"]
    assert [item.content for item in session.task_list] == [other]
    assert _named(session) == 1


async def test_a_look_is_no_check_for_the_ending(tmp_path: Path) -> None:
    """The step is answered by a look; what failed still needs the person."""
    session, ended = await _ended_as(
        tmp_path,
        [_file(), _look(), *_finish(YES), _look(), _say("Read."), _look(), _say(MET)],
    )
    assert _fates(session) == ["meets"]
    assert ended.outcome == "unchecked"


async def test_a_check_that_failed_needs_the_person_whatever_the_steps_say(
    tmp_path: Path,
) -> None:
    session, ended = await _ended_as(
        tmp_path,
        [_file(), _quick(3), _look(), *_finish(YES), *_finish(YES), _look(), _say(MET), _say(MET)],
    )
    assert _fates(session) == ["back", "left"]
    left = f'"{STEP}": The last check exited with code 3'
    assert any(left in note for note in _notes(session))
    assert ended.outcome == "needs_you"
    assert [need.kind for need in ended.needs] == ["check"]


# ── Several steps in one answer, and what is said about them ─────────────


@pytest.mark.parametrize(
    ("ran", "known"),
    [("{long}", True), ("{long} ", True), ("{other}", False), ("echo it", False)],
)
def test_a_long_check_is_known_by_what_the_list_holds_of_it(ran: str, known: bool) -> None:
    """The list cuts a check at 300 characters, and the whole one was then never "word for
    word" what it had named (TD-5580)."""
    long = "pytest " + " ".join(f"tests/test_part_{n}.py" for n in range(20))
    other = "pytest " + " ".join(f"tests/test_other_{n}.py" for n in range(20))
    held = item_from_call({"content": STEP, "status": "done", "check": long}).check
    assert held is not None and held != long
    assert _is_one(ran.format(long=long, other=other), [held]) is known
    assert _is_one("npm  test", ["npm test"]) and not _is_one("npm test x", ["npm test"])


async def _two_steps(tmp_path: Path, *script: Script) -> Session:
    """Two steps with the first one put back once, and then *script*."""
    begun = [
        _marks((STEP, "in_progress"), (OTHER, "pending"), goal=True),
        _file(),
        _quick(0),
        _marks((STEP, "done"), (OTHER, "pending")),
        _say(NO),
        _file("b.css"),
        _quick(0),
        _marks((STEP, "done"), (OTHER, "done")),
    ]
    mock = MockProvider(sequences={"test-brain": [*begun, *script]})
    session = await _start(tmp_path, mock)
    await _plays(session, mock, [*begun, *script], lambda: bool(_ended(session)))
    return session


def _told(session: Session) -> list[tuple[str, str | None, bool]]:
    return [(e.answer, e.item, e.kept) for e in _answers(session)]


async def test_a_step_that_had_a_no_is_asked_about_alone(tmp_path: Path) -> None:
    """Marked done again with a later one, its "no" put that back too, with a note about what
    the first one lacks (TD-5580)."""
    session = await _two_steps(tmp_path, _say(NO), _quick(0), _say(YES), _say(MET), _say(MET))
    assert _told(session)[:3] == [
        ("not_closer", STEP, False),
        ("not_closer", STEP, False),
        ("closer", OTHER, False),
    ]
    other = next(i for i in session.task_list if i.content == OTHER)
    assert (other.status, other.note) == ("done", None)


async def test_a_yes_to_the_next_step_does_not_settle_one_that_had_a_no(
    tmp_path: Path,
) -> None:
    """And one "yes" settled both, though it was about the later one."""
    script = [_say(NO), _marks((STEP, "done"), (OTHER, "done")), _say(NO), _quick(0), _say(YES)]
    session = await _two_steps(tmp_path, *script)
    assert _told(session)[1:4] == [
        ("not_closer", STEP, False),
        ("not_closer", STEP, True),
        ("closer", OTHER, False),
    ]
    assert [n.text.split(" (")[0] for n in _ended(session)[-1].needs if n.kind == "short"] == [STEP]


async def test_the_other_step_is_asked_about_before_the_turn_ends(tmp_path: Path) -> None:
    """Also when the answer about the first one was the turn's last reply."""
    session = await _two_steps(tmp_path, _say(YES), _say(NO), _quick(0), _say(MET), _say(MET))
    assert _told(session)[1:3] == [("closer", STEP, False), ("not_closer", OTHER, False)]


async def test_a_question_that_only_got_a_look_keeps_its_steps(tmp_path: Path) -> None:
    """The next one took its place, and the step before it was never compared (TD-5580)."""
    script = [
        _marks((STEP, "in_progress"), (OTHER, "pending"), goal=True),
        *[_file(), _quick(0), _marks((STEP, "done"), (OTHER, "in_progress"))],
        _quick(0),  # a look first, and no answer yet
        _marks((STEP, "done"), (OTHER, "done")),
        *[_say(YES), _say(MET), _say(MET)],
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock)
    await _plays(session, mock, script, lambda: bool(_ended(session)))
    assert _told(session) == [("closer", f"{STEP}; {OTHER}", False)]


async def test_not_sure_after_a_no_is_not_settled_by_a_test(tmp_path: Path) -> None:
    """The agent said what is missing. That a test passed later says nothing of it: only a
    yes does, or the comparison with the goal (TD-5580)."""
    session, ended = await _ended_as(
        tmp_path,
        [
            *[_file(), _quick(0), *LEFT, _file(content="y"), _quick(3)],
            *[*_finish(UNSURE), *_finish(UNSURE), _quick(0), _say("Done.")],
        ],
        review="basic",
    )
    assert _fates(session) == ["back", "left", "back", "left"]
    assert ended.outcome == "unchecked"
    assert "short" in [need.kind for need in ended.needs]


#: The lines each question asks for.
_ASKS_FOR = {
    item_question: "Yes, <why>\nNo, <why>\nNot sure, <why>",
    item_check_question: (
        "Yes, <the check that passed>\nNo, <what falls short>\nNot sure, <what is still to check>"
    ),
}


@pytest.mark.parametrize("ask", _ASKS_FOR)
def test_the_question_is_about_the_step(ask: Any) -> None:
    goal = WorkGoal(request="A website", quality="No page is missing", check="Open it")
    one = ask(goal, ["Plan the site"])
    # The goal is said once in a request, at the head of the list below it (TD-5589).
    assert "A website" not in one
    assert "Does it do its own part of the goal below, to its quality?" in one
    several = ask(goal, ["Plan the site", "Write the pages"])
    assert "Does each do its own part of the goal below, to its quality?" in several
    assert "Does it do its own part of the request" in ask(None, ["Plan the site"])
    for text in (one, several):
        assert "(Other steps don't count.)" in text
        assert "First line of your next reply, which only TST Desk reads" in text
        assert text.endswith(f" goes below it):\n{_ASKS_FOR[ask]}")


async def test_the_second_question_says_the_same(tmp_path: Path) -> None:
    script = [
        _marks((STEP, "in_progress"), goal=True),
        _marks((STEP, "done")),
        _say("It is planned."),
        _say(YES),
    ]
    mock = MockProvider(sequences={"test-brain": script})
    session = await _start(tmp_path, mock)
    await _plays(session, mock, script, lambda: _answers(session))
    asked = [note for note in _notes(session) if "You marked" in note]
    assert len(asked) >= 2
    assert asked[0].splitlines()[0] == asked[1].splitlines()[0]
    assert "(Other steps don't count.)" in asked[1]


@pytest.mark.parametrize("goal_check", ["per_item", "per_change"])
async def test_the_reminder_in_the_list_is_one_line(tmp_path: Path, goal_check: Any) -> None:
    """The question itself stands above it, with the lines to answer with (TD-5589)."""
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn", goal_check=goal_check)
    steps.pending, steps.pending_items = "item", [STEP]
    line = steps.pending_line() or ""
    assert line == (
        "[TST Desk] Still to answer, on the first line of your next reply, which only TST Desk "
        "reads: the question about "
        "what you marked done."
    )


def test_the_comparison_names_every_step_that_was_left() -> None:
    short = {f"Step {n}": f"Fell short: {n}" for n in range(8)}
    for text in (review_part("", (), short=short), question("", (), short=short)):
        assert all(f'"{name}": {why}' in text for name, why in short.items())
    older = [TaskListItem(content="Old", status="pending")]
    assert review_part("", older) == review_part("", older, short={})
