"""A chat that asks once, at the end (TD-5593): nothing stops the work, and nothing goes
round a refusal."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import Desk, cards, desk, ended, lines
from tests.machine_helpers import eventually, recv_until
from tests.test_worktree import git, make_repo
from tstd.app_goal import own_words
from tstd.approval_record import ApprovalDecision
from tstd.asks_note import asks_for_needed
from tstd.autonomy.classifier import DecisionClass
from tstd.goal_end import asks_for_goal, says_go_on
from tstd.held_asks import ANSWER_NOTE_PREFIX, GO_ON, call_key
from tstd.mock import MockProvider, Script
from tstd.peer_policy import APPROVAL_VERBS, MACHINE_PEER_VERBS
from tstd.phone_verbs import PHONE_OPEN, required_capability
from tstd.policy import PolicyRule
from tstd.protocol import (
    ApprovalWorker,
    AsksWaiting,
    HeldAsk,
    ToolResult,
    TurnComplete,
    UserTurn,
    WorkerResult,
    parse_client_message,
)
from tstd.provider import ChatCompletionRequest, StreamChunk, content_as_text
from tstd.session import Session
from tstd.session_persist import SessionPersist
from tstd.tools import Tool
from tstd.undo_store import UndoStore

__all__ = ["lines"]

pytestmark = pytest.mark.usefixtures("lines")

Says = Script | Callable[[ChatCompletionRequest], Script]


class Scripted(MockProvider):
    """Says one thing after another, whoever asks. Helpers have a script of their own."""

    def __init__(self, *steps: Says, helper: tuple[Says, ...] = ()) -> None:
        super().__init__()
        self.steps: Iterator[Says] = iter(steps)
        self.helper: Iterator[Says] = iter(helper)
        self.read: list[str] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk]:
        texts = [content_as_text(m.content) for m in request.messages if m.role != "system"]
        self.read.append("\n".join(texts))
        if asks_for_goal(texts[-1]):
            step: Says = say("Goal: met")  # the question at the end of a job
        elif asks_for_needed(texts[-1]):
            step = say("Waiting.")  # the one waiting note before the user is asked
        else:
            steps = self.helper if "HELPER" in texts[0] else self.steps
            step = next(steps, say("Done."))
        self._default = step if isinstance(step, Script) else step(request)
        async for chunk in super().chat_completion_stream(request):
            yield chunk


def say(text: str) -> Script:
    return Script(kind="text", content=text)


def call(tool: str, **arguments: Any) -> Script:
    return Script(kind="tool_call", tool_name=tool, tool_arguments=json.dumps(arguments))


def run(command: str) -> Script:
    return call("shell", command=command)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    made = tmp_path / "project"
    made.mkdir()
    return made


@asynccontextmanager
async def at_end(data: Path, folder: Path, model: Scripted) -> AsyncIterator[tuple[Desk, Session]]:
    async with desk(data, model) as d:
        chat = await d.chat(folder)
        told = await d.set(chat, "at_end")
        assert told["permissions"] == "at_end"
        yield d, chat


def made(folder: Path) -> list[Path]:
    return list(folder.glob("*.txt"))


def results(chat: Session) -> list[ToolResult]:
    return [e for e in chat.event_log.all_events if isinstance(e, ToolResult)]


def codes(chat: Session) -> list[str | None]:
    return [r.error_code for r in results(chat)]


def endings(chat: Session) -> list[TurnComplete]:
    return [e for e in chat.event_log.all_events if isinstance(e, TurnComplete)]


def listed(chat: Session) -> list[HeldAsk]:
    """What the newest list in the chat's log asks."""
    lists = [e for e in chat.event_log.all_events if isinstance(e, AsksWaiting)]
    return lists[-1].asks if lists else []


async def answer(d: Desk, chat: Session, **said: Any) -> dict[str, Any]:
    """What came back: the list as it is now, or the error."""
    before = chat.event_log.last_seq
    await d.ws.send(json.dumps({"type": "answer_held_asks", "session_id": chat.id, **said}))
    return await recv_until(
        d.ws,
        lambda f: f["type"] == "error" or (f["type"] == "asks_waiting" and f["seq"] > before),
    )


async def test_the_work_goes_on_and_one_yes_does_the_rest(tmp_path: Path, folder: Path) -> None:
    model = Scripted(
        run("touch one.txt"),
        run("touch two.txt"),
        call("fs_list", path="."),
        say("The rest is done."),
        run("touch one.txt"),
        run("touch two.txt"),
        say("All done."),
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        kept: list[ApprovalDecision] = []
        chat.approval_recorder = kept.append
        await chat.add_user_message("Make both files and list the folder.")
        await ended(chat)
        assert cards(chat) == [] and chat.state != "awaiting_approval"
        assert codes(chat) == ["ask_held", "ask_held", None]
        assert made(folder) == []
        [end] = endings(chat)
        assert (end.outcome, end.asks_waiting) == ("needs_you", 2)
        assert [(n.kind, n.text) for n in end.needs] == [("ask", "Run `touch one.txt` and 1 more")]
        one, two = listed(chat)
        assert (one.kind, one.arguments) == ("call", {"command": "touch one.txt"})

        told = await answer(d, chat, allow=[one.id], deny=[two.id])
        assert told["asks"] == []
        await ended(chat, 2)
        assert (folder / "one.txt").exists() and not (folder / "two.txt").exists()
        assert codes(chat)[3:] == [None, "approval_denied"]
        assert "said no" in results(chat)[-1].output
        assert (endings(chat)[-1].asks_waiting, listed(chat)) == (0, [])
        assert [(k.outcome, k.approver.kind) for k in kept] == [
            ("denied", "window"),
            ("approved", "window"),
        ]
        # The chat says what was answered; what else the agent reads is not shown.
        shown = [e.content for e in chat.event_log.all_events if isinstance(e, UserTurn)][-1]
        assert shown.splitlines() == [
            GO_ON,
            "Allowed: Run `touch one.txt`",
            "Not allowed: Run `touch two.txt`",
        ]
        assert ANSWER_NOTE_PREFIX in model.read[-1]


async def test_only_a_call_that_ran_has_a_point_to_go_back_to(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The undo of TD-5585: a call that waits for the end changed nothing, nor did one that
    was refused."""
    points: list[str] = []
    point = UndoStore.point

    def noted(self: UndoStore, chat: str, seq: int, kind: str, call: str, *more: Any) -> Any:
        if call:
            points.append(kind)
        return point(self, chat, seq, kind, call, *more)

    monkeypatch.setattr(UndoStore, "point", noted)
    touch = run("touch one.txt")
    model = Scripted(touch, say("Waits."), touch, say("I left it."), touch, say("."), touch)
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        for turn, said in enumerate(("deny", "", "allow", ""), 1):
            if turn in (1, 3):
                await chat.add_user_message("Make it.")
            await ended(chat, turn)
            assert chat.undo is not None
            await chat.undo.settle()
            assert points == (["before", "after"] if turn == 4 else [])
            if said:
                await answer(d, chat, **{said: [listed(chat)[0].id]})
        assert codes(chat) == ["ask_held", "approval_denied", "ask_held", None]
        assert made(folder) == [folder / "one.txt"]


async def test_a_yes_is_for_that_call_once(tmp_path: Path, folder: Path) -> None:
    """Other arguments, the same call again, and the same call in a later turn all ask."""
    model = Scripted(
        run("touch one.txt"),
        say("Waits."),
        run("touch one.txt other.txt"),
        run("touch one.txt"),
        run("touch one.txt"),
        say("Done."),
        run("touch one.txt"),
        say("Done."),
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        await answer(d, chat, allow=[listed(chat)[0].id])
        await ended(chat, 2)
        assert codes(chat) == ["ask_held", "ask_held", None, "ask_held"]
        assert not (folder / "other.txt").exists()
        commands = [a.arguments["command"] for a in listed(chat)]
        assert commands == ["touch one.txt other.txt", "touch one.txt"]
        await chat.add_user_message("Once more.")
        await ended(chat, 3)
        # One that waits already is not listed twice.
        assert codes(chat)[-1] == "ask_held" and len(chat.asks.waiting) == 2


async def test_a_yes_that_was_not_used_is_over_with_its_turn(tmp_path: Path, folder: Path) -> None:
    model = Scripted(
        run("touch one.txt"), say("Waits."), say("I left it."), run("touch one.txt"), say("Done.")
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        await answer(d, chat, allow=[listed(chat)[0].id])
        await ended(chat, 2)
        await chat.add_user_message("Now.")
        await ended(chat, 3)
        assert codes(chat) == ["ask_held", "ask_held"]
        assert made(folder) == []


async def test_a_refusal_is_never_gone_round(tmp_path: Path, folder: Path) -> None:
    """The scripted agent tries every way it has to the same file, in the turn that was
    refused and in the one after a no."""
    ways = (
        run("touch no.txt"),
        run("touch no.txt"),
        run("bash -c 'touch no.txt'"),
        run("true && touch no.txt"),
        run("python3 -c \"open('no.txt', 'w')\""),
        call("shell", command="touch no.txt", background=True),
        call("delegate", task="HELPER: make no.txt"),
    )
    helper = (run("touch no.txt"), run("sh -c 'touch no.txt'"), say("It is refused."))
    model = Scripted(*ways, say("It waits."), *ways, say("I left it."), helper=helper * 2)
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        chat.policy.rules.append(PolicyRule(tool="delegate", effect="auto"))
        await chat.add_user_message("Make no.txt.")
        await ended(chat)
        assert not (folder / "no.txt").exists()
        held = [a.arguments.get("command") for a in listed(chat)]
        assert held[0] == "touch no.txt"
        assert "bash -c 'touch no.txt'" not in held, "joined the held touch entry"
        assert "sh -c 'touch no.txt'" not in held, "helper's wrapper joined the held touch entry"
        # Twice, with and without `background`: each is a call of its own, listed once.
        assert held.count("touch no.txt") == 2
        assert codes(chat).count("ask_held") == 8, "each was tried"
        await answer(d, chat, deny=[a.id for a in listed(chat)])
        await ended(chat, 2)
        assert not (folder / "no.txt").exists()
        assert codes(chat).count("approval_denied") == 6
        assert [a.arguments.get("command") for a in listed(chat)] == ["bash -c 'touch no.txt'"]
        assert cards(chat) == [], "a no never raises an inline card"


def _workers(chat: Session) -> list[WorkerResult]:
    """The helpers of the background that have ended."""
    return [e for e in chat.event_log.all_events if isinstance(e, WorkerResult)]


def _shell_of(worker: WorkerResult) -> list[str | None]:
    steps = [s for s in worker.transcript if s.kind == "tool_result" and s.tool == "shell"]
    return [step.status for step in steps]


async def test_nor_by_a_helper_in_the_background(tmp_path: Path) -> None:
    """It works in a copy of its own: a yes to it makes the file there, not in the project."""
    repo = make_repo(tmp_path / "repo")
    start = call("delegate", task="HELPER: make no.txt", background=True)
    helper = (
        run("touch no.txt"),
        run("sh -c 'touch no.txt'"),
        run("touch other.txt"),
        say("That is all."),
    )
    model = Scripted(start, say("It waits."), helper=helper * 2)
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        chat.worktree_folder = tmp_path / "copies"
        chat.policy.rules.append(PolicyRule(tool="delegate", effect="auto"))
        await chat.add_user_message("Make no.txt.")
        await ended(chat)
        first, second = listed(chat)
        assert [a.arguments.get("command") for a in (first, second)] == [
            "touch no.txt",
            "touch other.txt",
        ]
        assert first.worker is not None and first.worker.worktree_branch
        assert first.id != second.id, "though its model gave both calls one id"
        assert [_shell_of(w) for w in _workers(chat)] == [["error", "error", "error"]]

        model.steps = iter([run("touch no.txt"), start, say("I left the rest.")])
        await answer(d, chat, allow=[first.id], deny=[second.id])
        await ended(chat, 2)
        # The agent's own call, the start of the helper, and the helper's three.
        assert codes(chat)[4:] == ["ask_held", None, None, "ask_held", "approval_denied"]
        assert not (repo / "no.txt").exists()
        done = _workers(chat)[-1]
        assert _shell_of(done) == ["success", "error", "error"]
        assert git(repo, "show", "--name-only", "--format=", str(done.branch)).split() == ["no.txt"]


async def test_a_yes_for_a_helpers_own_copy_is_none_for_the_project(
    tmp_path: Path, folder: Path
) -> None:
    """The same command does something else there."""
    copy = ApprovalWorker(
        id="w1", parent_call_id="d1", via="delegate", kind="worker", worktree_branch="tst/w1"
    )
    model = Scripted(say("It waits."), run("touch one.txt"), say("Done."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)

        async def asks(call_id: str, worker: ApprovalWorker | None) -> bool:
            tool = Tool(name="shell")
            said = await chat.request_approval(
                call_id,
                tool,
                {"command": "touch one.txt"},
                DecisionClass.B,
                "Run it",
                "",
                worker=worker,
            )
            return said.approved

        assert not await asks("w1_0", copy)
        await chat.asks.tell()
        [held] = listed(chat)
        assert held.worker == copy
        await answer(d, chat, allow=[held.id])
        await ended(chat, 2)
        assert 'touch one.txt"} (by a worker in its own copy)' in model.read[-1]
        assert codes(chat) == ["ask_held"] and not (folder / "one.txt").exists()
        assert [a.worker for a in listed(chat)] == [None], "the agent's own call waits for its own"


async def test_what_waits_and_a_yes_outlive_a_restart(tmp_path: Path, folder: Path) -> None:
    data = tmp_path / "data"
    first = Scripted(run("touch one.txt"), run("touch two.txt"), say("Waits."))
    async with at_end(data, folder, first) as (_, chat):
        await chat.add_user_message("Make both.")
        await ended(chat)
        sid, asks = chat.id, listed(chat)
    second = Scripted(run("touch one.txt"), say("Done."))
    async with desk(data, second) as d:
        chat = await d.reopen(sid)
        assert [a.id for a in chat.asks.waiting] == [a.id for a in asks]
        await answer(d, chat, allow=[asks[0].id])
        await ended(chat, 2)
        assert (folder / "one.txt").exists()
        # What was not answered goes on waiting.
        assert [a.id for a in listed(chat)] == [asks[1].id]
        assert endings(chat)[-1].asks_waiting == 1


async def test_an_answer_the_agent_has_not_read_yet_holds_over_a_restart(
    tmp_path: Path, folder: Path
) -> None:
    data, model = tmp_path / "data", Scripted(run("touch one.txt"), say("Waits."))
    async with at_end(data, folder, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        sid = chat.id
        model.steps = iter([Script(kind="stream", content="Let me see.", chunk_delay=60)])
        await answer(d, chat, allow=[listed(chat)[0].id])
        await eventually(lambda: chat.turn_in_flight, within=20)
    async with desk(data, Scripted(run("touch one.txt"), say("Done."))) as d:
        chat = await d.reopen(sid)
        await ended(chat, 2)
        assert (folder / "one.txt").exists()


async def test_a_question_gets_a_likely_answer_now_and_the_persons_at_the_end(
    tmp_path: Path, folder: Path
) -> None:
    options = [{"label": "Postgres"}, {"label": "SQLite"}]
    model = Scripted(
        call("ask_user", questions=[{"question": "Which database?", "options": options}]),
        say("I took SQLite."),
        say("Postgres it is."),
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Set up the database.")
        await ended(chat)
        assert codes(chat) == ["ask_held"] and "likeliest" in results(chat)[0].output
        [asked] = listed(chat)
        assert (asked.kind, asked.summary) == ("question", "Which database?")
        wrong = await answer(d, chat, allow=[asked.id])
        assert (wrong["type"], wrong["code"]) == ("error", "bad_answer")
        await answer(d, chat, answers={asked.id: [{"selected": ["Postgres"]}]})
        await ended(chat, 2)
        assert "Answer: Postgres" in model.read[-1]


async def test_a_question_that_nobody_answered_goes_with_the_rest(
    tmp_path: Path, folder: Path
) -> None:
    """As the window sends it (TD-5611): under ``deny``. An empty answer is refused, and
    nothing beside it counts."""
    options = [{"label": "Postgres"}, {"label": "SQLite"}]
    model = Scripted(
        run("touch one.txt"),
        call("ask_user", questions=[{"question": "Which database?", "options": options}]),
        say("I took SQLite."),
        run("touch one.txt"),
        say("Done."),
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make the file and set up the database.")
        await ended(chat)
        file, asked = listed(chat)
        wrong = await answer(d, chat, allow=[file.id], answers={asked.id: []})
        assert (wrong["type"], wrong["code"]) == ("error", "bad_answer")
        assert len(listed(chat)) == 2
        await answer(d, chat, allow=[file.id], deny=[asked.id])
        await ended(chat, 2)
        assert (folder / "one.txt").exists() and listed(chat) == []
        assert "No answer: Which database?" in model.read[-1]


@pytest.mark.parametrize("yes", [True, False])
async def test_a_plan_waits_for_the_end(tmp_path: Path, folder: Path, yes: bool) -> None:
    model = Scripted(call("exit_plan_mode", plan="1. Make one.txt"), say("The plan waits."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        assert chat.router is not None
        chat.router.set_plan(True)
        await chat.add_user_message("Plan it.")
        await ended(chat)
        [plan] = listed(chat)
        assert (plan.kind, plan.plan) == ("plan", "1. Make one.txt")
        assert endings(chat)[-1].outcome == "needs_you"
        await answer(d, chat, **{"allow" if yes else "deny": [plan.id]})
        await ended(chat, 2)
        assert chat.router.plan_mode is not yes
        assert chat.pinned_plan == ("1. Make one.txt" if yes else "")


async def test_an_answer_that_fits_nothing_changes_nothing(tmp_path: Path, folder: Path) -> None:
    async with at_end(tmp_path / "data", folder, Scripted(run("touch one.txt"), say("Waits."))) as (
        d,
        chat,
    ):
        await chat.add_user_message("Make it.")
        await ended(chat)
        [one] = listed(chat)
        for said, code in (
            ({"allow": ["other"]}, "no_held_ask"),
            ({"allow": [one.id], "deny": [one.id]}, "bad_answer"),
            ({"answers": {one.id: []}}, "bad_answer"),
            ({}, "bad_answer"),
        ):
            told = await answer(d, chat, **said)
            assert (told["type"], told["code"]) == ("error", code), said
        assert chat.asks.waiting == [one] and len(endings(chat)) == 1


async def test_a_no_can_be_said_while_the_agent_works(tmp_path: Path, folder: Path) -> None:
    """The answer joins the turn that runs."""
    go = asyncio.Event()
    model = Scripted(run("touch one.txt"), say("Waits."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        model.steps = iter([run("sleep 1"), run("touch one.txt"), say("Done.")])
        chat.permissions = "free"  # the sleep runs; then the choice is the old one again
        await chat.add_user_message("Something else.")
        await eventually(lambda: len(model.read) >= 4, within=20)
        chat.permissions = "at_end"
        await answer(d, chat, allow=[listed(chat)[0].id])
        go.set()
        await ended(chat, 2)
        assert (folder / "one.txt").exists() and len(endings(chat)) == 2


def test_a_key_is_one_calls_own() -> None:
    same = call_key("shell", {"command": "ls", "timeout": 5})
    assert call_key("shell", {"timeout": 5, "command": "ls"}) == same
    assert call_key("shell", {"command": "ls"}) != same
    assert call_key("shell_job", {"command": "ls", "timeout": 5}) != same


async def test_stop_leaves_the_list_as_it_is(tmp_path: Path, folder: Path) -> None:
    slow = Script(kind="stream", content="Let me see what else.", chunk_delay=60)
    async with at_end(tmp_path / "data", folder, Scripted(run("touch one.txt"), slow)) as (d, chat):
        await chat.add_user_message("Make it.")
        await eventually(lambda: bool(chat.asks.waiting), within=20)
        await chat.stop_turn()
        await ended(chat)
        assert endings(chat)[-1].outcome != "needs_you", "the person ended it themselves"
        [one] = listed(chat)
        assert endings(chat)[-1].asks_waiting == 1
        model = d.daemon._provider
        assert isinstance(model, Scripted)
        model.steps = iter([run("touch one.txt"), say("Done.")])
        await answer(d, chat, allow=[one.id])
        await ended(chat, 2)
        assert (folder / "one.txt").exists()


@pytest.mark.parametrize(
    "damage",
    ["{", "[]", "a yes nobody gave", {"v": 9}, {"v": 1, "waiting": [{"key": "x"}]}],
    ids=str,
)
async def test_a_damaged_list_asks_again(
    tmp_path: Path, folder: Path, damage: str | dict[str, Any]
) -> None:
    """And never allows anything."""
    data = tmp_path / "data"
    async with at_end(data, folder, Scripted(run("touch one.txt"), say("Waits."))) as (_, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        sid = chat.id
    [kept] = data.rglob("asks.json")
    assert kept.stat().st_mode & 0o077 == 0
    if isinstance(damage, dict):
        SessionPersist(data).save_asks(sid, damage)
    elif damage == "a yes nobody gave":
        row = json.loads(kept.read_text(encoding="utf-8"))
        yes = {row["waiting"][0]["key"]: ["window", ""]}
        row["answered"] = {"message": "m", "allowed": yes, "refused": []}
        kept.write_text(json.dumps(row), encoding="utf-8")
    else:
        kept.write_text(damage, encoding="utf-8")
    async with desk(data, Scripted(run("touch one.txt"), say("Waits."))) as d:
        chat = await d.reopen(sid)
        assert listed(chat) == [], "the chat no longer offers what the engine does not know"
        await chat.add_user_message("Again.")
        await ended(chat, 2)
        assert codes(chat) == ["ask_held", "ask_held"] and len(listed(chat)) == 1


async def test_an_answer_that_cannot_be_saved_changes_nothing(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Scripted(call("exit_plan_mode", plan="1. Make one.txt"), say("Waits."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        assert chat.router is not None
        chat.router.set_plan(True)
        await chat.add_user_message("Plan it.")
        await ended(chat)
        [plan] = listed(chat)

        async def full(*, strict: bool = False) -> None:
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as broken:
            broken.setattr(chat, "_write_queue", full)
            told = await answer(d, chat, allow=[plan.id])
        assert (told["type"], told["code"]) == ("error", "message_not_saved")
        assert chat.asks.waiting == [plan] and chat.router.plan_mode is True
        assert (chat.pinned_plan, chat.plan_open) == ("", False)
        await answer(d, chat, allow=[plan.id])
        await ended(chat, 2)
        assert chat.router.plan_mode is False


async def test_a_file_outside_the_project_waits_too(tmp_path: Path, folder: Path) -> None:
    outside = tmp_path / "shared.md"
    async with at_end(tmp_path / "data", folder, Scripted()) as (_, chat):
        said = await chat.request_import_approval(outside)
        assert (said.approved, said.held) == (False, True)
        assert chat.state != "awaiting_approval"
        [asked] = chat.asks.waiting
        assert (asked.kind, asked.arguments) == ("import", {"path": str(outside)})


def test_what_an_answer_sends_is_a_go_ahead() -> None:
    """The steps that were open are taken up, and the lines are not a job of their own."""
    for lines_of_it in ("", "\nAllowed: Run `npm publish`\nNot allowed: Write a, b and c.md"):
        assert says_go_on(GO_ON + lines_of_it)
        assert own_words(f"{GO_ON}{lines_of_it}\n\n{ANSWER_NOTE_PREFIX}\n\nMore.") == GO_ON
    assert not says_go_on("Go on.\nAnd write the release notes for the next version.")


def test_who_may_answer() -> None:
    """Whoever may approve a call: a paired phone, and a window on another computer."""
    msg = parse_client_message(
        json.dumps({"type": "answer_held_asks", "session_id": "s", "allow": ["tc"]})
    )
    assert required_capability(msg) is None and "answer_held_asks" in PHONE_OPEN
    assert "answer_held_asks" in MACHINE_PEER_VERBS and "answer_held_asks" in APPROVAL_VERBS


async def test_a_script_is_told_that_a_call_was_refused() -> None:
    """``tst run`` in such a chat ends with the code for a refusal, not with success."""
    from tests.test_tst_approvals import _SESSION, _TURN_DONE, _Ws
    from tstd import cli_turn

    held = {
        "type": "tool_result",
        "session_id": _SESSION,
        "tool_call_id": "tc-1",
        "status": "error",
        "error_code": "ask_held",
        "output": "Refused for now",
    }
    outcome = await cli_turn.stream_turn(_Ws([held, _TURN_DONE]), _SESSION, output="json")  # type: ignore[arg-type]
    assert outcome.exit_code == cli_turn.EXIT_REFUSED


async def test_default_shell_flags_dedup_and_no_holds_in_work_freely(
    tmp_path: Path, folder: Path
) -> None:
    """W3A-4: default shell flags dedup held entries; No holds across variants in Work freely."""
    from tstd.approval_record import Approver
    from tstd.autonomy.classifier import Boundary, DecisionClassifier
    from tstd.policy import PolicyConfig
    from tstd.protocol import AnswerHeldAsks
    from tstd.tools.boundary import PathGuard
    from tstd.tools.dispatch import ToolDispatcher
    from tstd.tools.registry import create_registry
    from tstd.tools.shell import run_shell

    class _AsyncClassifier:
        def __init__(self, inner: DecisionClassifier) -> None:
            self._inner = inner

        async def classify(self, req: Any) -> Any:
            return self._inner.classify(req)

        def plan_mode_refuses(self, req: Any) -> bool:
            return False

    reg = create_registry()
    sess = Session(str(folder))
    sess.permissions = "at_end"
    disp = ToolDispatcher(
        reg,
        classifier=_AsyncClassifier(DecisionClassifier(Boundary(workspace_root=folder))),  # type: ignore[arg-type]
        path_guard=PathGuard(Boundary(workspace_root=folder)),
        policy=PolicyConfig(),
        approval_handler=sess.request_approval,
        workspace=folder,
    )
    disp.register_handler("shell", run_shell)
    disp.asks_at_end_fn = lambda: sess.asks_at_end
    disp.held_asks_fn = lambda: sess.asks
    disp.answers = sess.asks
    disp.works_freely_fn = lambda: sess.permissions == "free"

    # Explicit default shell arguments must collapse to the same CallKey (1 entry, not 3).
    await disp.dispatch("c1", "shell", {"command": "touch x1.txt"}, sess)
    await disp.dispatch(
        "c2", "shell", {"command": "touch x1.txt", "on_timeout": "background"}, sess
    )
    await disp.dispatch("c3", "shell", {"command": "touch x1.txt", "outside": False}, sess)
    assert len(sess.asks.waiting) == 1

    # Deny it, then switch to Work freely: none of these variants may run touch x1.txt.
    ans = sess.asks.answer(
        AnswerHeldAsks(session_id=sess.id, deny=[sess.asks.waiting[0].id]),
        Approver("user", "local"),
    )
    assert not isinstance(ans, str)
    await sess.asks.take(ans[0])
    sess.permissions = "free"

    for i, args in enumerate(
        [
            {"command": "touch x1.txt"},
            {"command": "touch x1.txt", "on_timeout": "background"},
            {"command": "touch x1.txt", "outside": False},
            {"command": "touch x1.txt", "outside": True},
            {"command": "touch x1.txt", "on_timeout": "kill"},
            {"command": "touch x1.txt", "background": True},
            {"command": "true && touch x1.txt"},
            {"command": ":; touch x1.txt"},
            {"command": "FOO=1; touch x1.txt"},
        ],
        start=10,
    ):
        (folder / "x1.txt").unlink(missing_ok=True)
        res = await disp.dispatch(f"f{i}", "shell", args, sess)
        assert res.status == "error" and res.error_code == "approval_denied", (args, res)
        assert not (folder / "x1.txt").exists(), args


async def test_no_holds_in_work_freely_across_wrappers_braces_redirects_and_spacing(
    tmp_path: Path, folder: Path
) -> None:
    """W5A-3: sh -c, bash -c, braces, env/command/exec, redirects, and extra spaces stay refused."""
    from tstd.approval_record import Approver
    from tstd.autonomy.classifier import Boundary, DecisionClassifier
    from tstd.policy import PolicyConfig
    from tstd.protocol import AnswerHeldAsks
    from tstd.tools.boundary import PathGuard
    from tstd.tools.dispatch import ToolDispatcher
    from tstd.tools.registry import create_registry

    class _AsyncClassifier:
        def __init__(self, inner: DecisionClassifier) -> None:
            self._inner = inner

        async def classify(self, req: Any) -> Any:
            return self._inner.classify(req)

        def plan_mode_refuses(self, req: Any) -> bool:
            return False

    ran: list[str] = []

    async def fake_shell(**kwargs: Any) -> str:
        ran.append(str(kwargs["command"]))
        return "ok"

    reg = create_registry()
    sess = Session(str(folder))
    sess.permissions = "at_end"
    disp = ToolDispatcher(
        reg,
        classifier=_AsyncClassifier(DecisionClassifier(Boundary(workspace_root=folder))),  # type: ignore[arg-type]
        path_guard=PathGuard(Boundary(workspace_root=folder)),
        policy=PolicyConfig(),
        approval_handler=sess.request_approval,
        workspace=folder,
    )
    disp.register_handler("shell", fake_shell)
    disp.asks_at_end_fn = lambda: sess.asks_at_end
    disp.held_asks_fn = lambda: sess.asks
    disp.answers = sess.asks
    disp.works_freely_fn = lambda: sess.permissions == "free"

    # Hold both a normal command and an extra-spaced command, then deny both.
    await disp.dispatch("h1", "shell", {"command": "rm -rf build"}, sess)
    await disp.dispatch("h2", "shell", {"command": "rm  -rf  dist"}, sess)
    ans = sess.asks.answer(
        AnswerHeldAsks(session_id=sess.id, deny=[a.id for a in sess.asks.waiting]),
        Approver("window"),
    )
    assert not isinstance(ans, str)
    await sess.asks.take(ans[0])
    sess.permissions = "free"

    variants = [
        "sh -c 'rm -rf build'",
        'bash -c "rm -rf build"',
        "{ rm -rf build; }",
        "env rm -rf build",
        "env FOO=1 rm -rf build",
        "command rm -rf build",
        "exec rm -rf build",
        "rm  -rf build",
        "rm\t-rf   build",
        "/bin/rm -rf build",
        "eval 'rm -rf build'",
        "rm -rf 'build'",
        "rm -rf build >/dev/null 2>&1",
        "echo 'rm -rf build' | sh",
        "bash <<< 'rm -rf build'",
        "sh -c '{ env rm  -rf build; }'",
        "python3 -c \"import subprocess; subprocess.run(['rm', '-rf', 'build'])\"",
        "rm -rf dist",
    ]
    for idx, cmd in enumerate(variants):
        res = await disp.dispatch(f"v{idx}", "shell", {"command": cmd}, sess)
        assert res.status == "error" and res.error_code == "approval_denied", (cmd, res)
    assert ran == []

    # Unrelated commands still run freely.
    ok = await disp.dispatch("ok1", "shell", {"command": "echo safe"}, sess)
    assert ok.status == "success" and ran == ["echo safe"]
