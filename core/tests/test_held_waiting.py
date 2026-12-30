"""No push while waiting: waiting note, Needed: pruning, hidden prefix (TD-5593, round 4)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import desk, ended
from tests.test_asks_at_end import at_end, call, endings, listed, run, say
from tstd.asks_note import (
    WAITING_HEAD,
    NeededPrefix,
    asks_for_needed,
    parse_needed,
    split_needed,
    waiting_note,
    without_needed,
)
from tstd.mock import MockProvider, Script
from tstd.protocol import AssistantDelta, AssistantReasoning, HeldAsk
from tstd.provider import ChatCompletionRequest, ChatMessage, Delta, StreamChunk, content_as_text
from tstd.reply_sides import show_again


class RawScripted(MockProvider):
    """Exact turn-by-turn script without auto-answering waiting notes or goal questions."""

    def __init__(self, *steps: Script | str) -> None:
        super().__init__()
        self.steps = iter(steps)
        self.seen_last: list[str] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk]:
        texts = [content_as_text(m.content) for m in request.messages if m.role != "system"]
        self.seen_last.append(texts[-1] if texts else "")
        step = next(self.steps, say("Done."))
        if isinstance(step, str):
            # Stream 1 character per chunk to stress-test NeededPrefix buffering.
            for ch in step:
                yield StreamChunk(id="char", delta=Delta(content=ch))
            yield StreamChunk(
                id="char", delta=Delta(), finish_reason="stop", usage=Script(kind="text").usage
            )
            return
        self._default = step
        async for chunk in super().chat_completion_stream(request):
            yield chunk


def _todo(*items: tuple[str, str, str] | tuple[str, str], goal: str | None = None) -> Script:
    rows = []
    for item in items:
        row: dict[str, Any] = {"content": item[0], "status": item[1], "check": "Look at it"}
        if len(item) == 3:
            row["note"] = item[2]
        rows.append(row)
    args: dict[str, Any] = {"tasks": rows}
    if goal is not None:
        args["goal"] = {"request": goal, "quality": "It is right", "check": "Look"}
    return call("task_list", **args)


def _visible_deltas(events: list[Any]) -> str:
    return "".join(e.delta for e in events if isinstance(e, AssistantDelta))


def _app_thoughts(events: list[Any]) -> str:
    return "".join(e.delta for e in events if isinstance(e, AssistantReasoning) and e.for_app)


# ── Unit tests: asks_note & NeededPrefix ──────────────────────────────────


@pytest.mark.parametrize(
    ("text", "count", "want"),
    [
        ("Needed: 1\nWaiting.", 3, frozenset({1})),
        ("Needed: 1, 3\nWaiting.", 3, frozenset({1, 3})),
        ("Needed: 1 and 2\nWaiting.", 2, frozenset({1, 2})),
        ("Needed: #1, #2.", 2, frozenset({1, 2})),
        ("**Needed:** `1`, `2`\nWaiting.", 2, frozenset({1, 2})),
        ("Needed: 1, 2 — both still needed\nWaiting.", 2, frozenset({1, 2})),
        ("Needed: 2 (only the push)\nWaiting.", 2, frozenset({2})),
        ("Needed: none\nAll done.", 2, frozenset()),
        ("Needed: None.\nAll done.", 2, frozenset()),
        ("Needed: none (already finished)\nAll done.", 2, frozenset()),
        ("Waiting without a header.", 2, None),
        ("Needed:\nMissing numbers.", 2, None),
        ("Needed: 0\nOut of range.", 2, None),
        ("Needed: -1\nNegative.", 2, None),
        ("Needed: 3\nOut of range.", 2, None),
        ("Needed: 1, 3\nOne out of range keeps all.", 2, None),
        ("Needed: 1, none\nMixed keeps all.", 2, None),
        ("Needed: first\nWord keeps all.", 2, None),
    ],
)
def test_parse_needed(text: str, count: int, want: frozenset[int] | None) -> None:
    assert parse_needed(text, count) == want


def test_waiting_note_numbers_entries_and_marks_ahead() -> None:
    asks = [
        HeldAsk(
            id="a",
            kind="call",
            tool_name="shell",
            summary="Run `./fetch_rate.sh`",
            parts=["./fetch_rate.sh"],
        ),
        HeldAsk(id="b", kind="call", tool_name="shell", summary="Run `./send_mail.sh`", ahead=True),
    ]
    note = waiting_note(asks)
    assert asks_for_needed(note)
    assert note.startswith(WAITING_HEAD)
    assert "1. Run `./fetch_rate.sh`" in note
    assert "2. Run `./send_mail.sh` (asked ahead)" in note
    assert "Begin your reply with Needed: <numbers> (or Needed: none)" in note
    assert "`ask_ahead: true`" in note


@pytest.mark.parametrize(
    ("raw", "want_app", "want_user"),
    [
        (
            "Needed: 1, 2\n\nI drafted a provisional file.",
            "Needed: 1, 2\n\n",
            "I drafted a provisional file.",
        ),
        ("**Needed:** 1\nWaiting for you.", "**Needed:** 1\n", "Waiting for you."),
        ("Needed: none", "Needed: none", ""),
        ("Need to check one more file.", "", "Need to check one more file."),
        ("Needed your confirmation on the date.", "", "Needed your confirmation on the date."),
        ("No problem, waiting for your go-ahead.", "", "No problem, waiting for your go-ahead."),
    ],
)
def test_needed_prefix_streams_char_by_char(raw: str, want_app: str, want_user: str) -> None:
    prefix = NeededPrefix()
    app, user = [], []
    for ch in raw:
        thought, rest = prefix.feed(ch)
        if thought:
            app.append(thought)
        if rest:
            user.append(rest)
    thought, rest = prefix.close()
    if thought:
        app.append(thought)
    if rest:
        user.append(rest)
    assert "".join(app) == want_app
    assert "".join(user) == want_user
    if want_app:
        assert split_needed(raw) == (want_app, want_user)
        assert without_needed(raw) == want_user
    else:
        assert split_needed(raw) is None
        assert without_needed(raw) == raw


def test_show_again_strips_needed_on_replay() -> None:
    note = waiting_note(
        [HeldAsk(id="a", kind="call", tool_name="shell", summary="Run `./fetch.sh`")]
    )
    convo = [
        ChatMessage(role="user", content="Do the job."),
        ChatMessage(role="user", content=note, steer=True, check=True),
        ChatMessage(role="assistant", content="Needed: 1\nProvisional draft is ready."),
    ]
    show_again(convo)
    assert convo[-1].shown == "Provisional draft is ready."


# ── Full-daemon tests: todo loop, Needed: pruning, streaming, edge cases ─


async def test_open_steps_get_waiting_note_not_carry_on_and_needed_prunes_invisibly(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "office"
    folder.mkdir()
    model = RawScripted(
        _todo(
            ("Fetch rate", "in_progress"),
            ("Write draft", "pending"),
            ("Send mail", "pending"),
            goal="Fetch rate, draft and send",
        ),
        run("./fetch_rate.sh"),
        run("git remote -v"),
        call("shell", command="./send_mail.sh", ask_ahead=True),
        say("Fetch and send wait for your yes."),
        # Answer the waiting note 1 char at a time: drop entry #2 (git remote -v), keep 1 and 3.
        "Needed: 1, 3\nProvisional draft can wait for the rate.",
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Fetch the rate, write the draft and send it.")
        await ended(chat)

        assert len(chat.task_list) == 3, "open steps really existed on the list"
        waiting_notes = [m for m in model.seen_last if asks_for_needed(m)]
        assert len(waiting_notes) == 1
        assert "You ended the turn with" not in "\n".join(model.seen_last)
        assert "Carry on" not in "\n".join(model.seen_last)
        assert "Review round" not in "\n".join(model.seen_last)

        assert [a.arguments["command"] for a in listed(chat)] == [
            "./fetch_rate.sh",
            "./send_mail.sh",
        ]
        assert endings(chat)[-1].asks_waiting == 2

        # Needed: NEVER reached AssistantDelta or ChatMessage.shown.
        visible = _visible_deltas(chat.event_log.all_events)
        assert "Needed:" not in visible
        assert "Provisional draft can wait for the rate." in visible
        assert "Needed: 1, 3" in _app_thoughts(chat.event_log.all_events)
        for msg in chat.conversation:
            if msg.role == "assistant" and "Needed:" in content_as_text(msg.content):
                assert msg.shown is not None and "Needed:" not in msg.shown


@pytest.mark.parametrize(
    "reply", ["Waiting for your go-ahead.", "Needed: 0\nBad.", "Needed: 1, 9\nBad."]
)
async def test_missing_or_out_of_range_needed_keeps_all_entries(tmp_path: Path, reply: str) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    model = RawScripted(
        run("touch one.txt"),
        run("touch two.txt"),
        say("Both wait."),
        say(reply),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Make both files.")
        await ended(chat)
        assert [a.arguments["command"] for a in listed(chat)] == ["touch one.txt", "touch two.txt"]
        assert "Needed:" not in _visible_deltas(chat.event_log.all_events)


async def test_working_after_waiting_note_repeats_only_when_new_entry_added(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "office"
    folder.mkdir()
    # Part A: agent writes a provisional file after the waiting note without adding any new entry.
    model_a = RawScripted(
        _todo(("Fetch", "in_progress"), ("Draft", "pending"), goal="Fetch and draft"),
        run("./fetch_rate.sh"),
        say("Fetch is held."),
        # Responds to waiting note with work (no new held entry), then finishes.
        call("fs_write", path="draft.md", content="PROVISIONAL\n"),
        say("Needed: 1\nWrote provisional draft.md."),
    )
    async with at_end(tmp_path / "data-a", folder, model_a) as (_, chat):
        await chat.add_user_message("Fetch and draft.")
        await ended(chat)
        assert len(chat.task_list) == 2
        waiting_notes = [m for m in model_a.seen_last if asks_for_needed(m)]
        assert len(waiting_notes) == 1
        assert (folder / "draft.md").read_text(encoding="utf-8") == "PROVISIONAL\n"
        assert [a.arguments["command"] for a in listed(chat)] == ["./fetch_rate.sh"]

    # Part B: agent adds a new entry via ask_ahead after the waiting note -> note comes once more.
    folder_b = tmp_path / "office-b"
    folder_b.mkdir()
    model_b = RawScripted(
        _todo(("Fetch", "in_progress"), ("Send", "pending"), goal="Fetch and send"),
        run("./fetch_rate.sh"),
        say("Fetch is held."),
        call("shell", command="./send_mail.sh", ask_ahead=True),
        say("Queued send_mail.sh as well."),
        say("Needed: 1, 2"),
    )
    async with at_end(tmp_path / "data-b", folder_b, model_b) as (_, chat):
        await chat.add_user_message("Fetch and send.")
        await ended(chat)
        assert len(chat.task_list) == 2
        waiting_notes = [m for m in model_b.seen_last if asks_for_needed(m)]
        assert len(waiting_notes) == 2
        assert "2. Run `./send_mail.sh` (asked ahead)" in waiting_notes[1]
        assert [a.arguments["command"] for a in listed(chat)] == [
            "./fetch_rate.sh",
            "./send_mail.sh",
        ]
        assert "Needed:" not in _visible_deltas(chat.event_log.all_events)


async def test_needed_none_drops_all_and_resumes_todo_loop(tmp_path: Path) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    model = RawScripted(
        _todo(("Write note", "in_progress"), goal="Write note.txt"),
        run("git remote -v"),
        say("Stopped for a moment."),
        # Drop the unneeded held entry: nothing waits anymore, so the open step sends us back!
        say("Needed: none"),
        call("fs_write", path="note.txt", content="hello\n"),
        _todo(("Write note", "done", "wrote note.txt")),
        say("Yes, note.txt is written.\nWrote note.txt."),
        call("shell", command="cat note.txt"),
        say("Wrote note.txt.\nGoal: met"),
        say("Goal: met"),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Write note.txt.")
        await ended(chat)
        assert listed(chat) == []
        assert endings(chat)[-1].asks_waiting == 0
        assert (folder / "note.txt").read_text(encoding="utf-8") == "hello\n"
        assert any("You ended the turn with" in m for m in model.seen_last)
        assert "Needed:" not in _visible_deltas(chat.event_log.all_events)


async def test_needed_on_tool_call_reply_is_honored_when_no_new_entry_added(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "office"
    folder.mkdir()
    model = RawScripted(
        run("touch one.txt"),
        run("touch two.txt"),
        say("Two calls wait."),
        Script(
            kind="tool_call",
            narration="Needed: 1\nSaving a note first.",
            tool_name="fs_write",
            tool_arguments=json.dumps({"path": "memo.txt", "content": "provisional\n"}),
        ),
        say("Saved memo.txt and waiting for your yes on touch one.txt."),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Do it.")
        await ended(chat)
        assert [a.arguments["command"] for a in listed(chat)] == ["touch one.txt"]
        assert "Needed:" not in _visible_deltas(chat.event_log.all_events)


async def test_no_answer_after_waiting_note_keeps_all_entries_and_ends_cleanly(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    model = RawScripted(
        run("touch one.txt"),
        say("touch one.txt waits."),
        Script(kind="error", content="provider unavailable", status_code=400),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Make one.txt.")
        await ended(chat)
        [end] = endings(chat)
        assert not end.failed
        assert end.asks_waiting == 1
        assert [a.arguments["command"] for a in listed(chat)] == ["touch one.txt"]


async def test_scheduled_at_end_run_gets_waiting_note_and_prunes(tmp_path: Path) -> None:
    folder = tmp_path / "nightly"
    folder.mkdir()
    model = RawScripted(
        _todo(("Fetch", "in_progress"), ("Send", "pending"), goal="Nightly sync"),
        run("./fetch.sh"),
        run("git remote -v"),
        say("Waiting for approval."),
        say("Needed: 1\nOnly fetch.sh is needed."),
    )
    async with desk(tmp_path / "data", model) as d:
        chat = await d.chat(folder)
        chat.scheduled_run = True
        chat.permissions = "at_end"
        await chat.add_user_message("Run nightly sync.")
        await ended(chat)
        assert len(chat.task_list) == 2
        assert any(asks_for_needed(m) for m in model.seen_last)
        assert not any("You ended the turn with" in m for m in model.seen_last)
        assert [a.arguments["command"] for a in listed(chat)] == ["./fetch.sh"]
        assert "Needed:" not in _visible_deltas(chat.event_log.all_events)


async def test_needed_pruning_honored_when_ask_ahead_adds_entry(tmp_path: Path) -> None:
    """Needed: 1 beside ask_ahead prunes #2 before re-listing #1 and the new entry (W3B-6)."""
    folder = tmp_path / "deploy"
    folder.mkdir()
    model = RawScripted(
        run("./build.sh"),
        run("./unused.sh"),
        say("Waiting on build and unused."),
        Script(
            kind="tool_call",
            narration="Needed: 1\nDropping unused and asking ahead for deploy.",
            tool_name="shell",
            tool_arguments=json.dumps({"command": "./deploy.sh", "ask_ahead": True}),
        ),
        say("Ready for approval."),
        say("Needed: 1, 2\nBoth build and deploy are needed."),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Build and deploy.")
        await ended(chat)
        commands = [a.arguments["command"] for a in listed(chat)]
        assert commands == ["./build.sh", "./deploy.sh"]
        waiting_notes = [m for m in model.seen_last if asks_for_needed(m)]
        assert len(waiting_notes) == 2
        assert "./unused.sh" not in waiting_notes[1]
        assert "Needed:" not in _visible_deltas(chat.event_log.all_events)


async def test_needed_pruning_survives_compaction_and_folded_reply(tmp_path: Path) -> None:
    """Compaction or fold shrinking messages below _asks_noted_at still honors Needed: (W3B-6)."""
    from tstd.held_asks import call_key
    from tstd.session import Session
    from tstd.todo_loop import TurnTodoLoop
    from tstd.tools.results import ToolResult

    # Case 1: messages compacted below _asks_noted_at, assistant Needed: message still present.
    sess = Session(tmp_path)
    loop = TurnTodoLoop(sess, "deploy")
    a1 = HeldAsk(id="a1", kind="call", tool_name="shell", summary="Run `./keep.sh`")
    a2 = HeldAsk(id="a2", kind="call", tool_name="shell", summary="Run `./drop.sh`")
    await sess.asks.hold(a1, call_key("shell", {"command": "./keep.sh"}, folder=tmp_path))
    await sess.asks.hold(a2, call_key("shell", {"command": "./drop.sh"}, folder=tmp_path))
    msgs = [ChatMessage(role="user", content="deploy")]
    for i in range(4):
        msgs.append(ChatMessage(role="assistant", content=f"step {i}"))
        msgs.append(ChatMessage(role="user", content=f"ok {i}"))
    msgs.append(ChatMessage(role="assistant", content="Waiting."))
    assert await loop.at_turn_end(msgs, "r1") == "retry"
    folded = [
        ChatMessage(role="user", content="[compacted summary]"),
        ChatMessage(role="assistant", content="Needed: 1\nChecking files first."),
        ChatMessage(role="tool", content="ok", tool_call_id="tc-read"),
        ChatMessage(role="assistant", content="Finished checking."),
    ]
    assert len(folded) < loop._asks_noted_at
    assert await loop.at_turn_end(folded, "r2") == "end"
    assert [a.summary for a in sess.asks.waiting] == ["Run `./keep.sh`"]

    # Case 2: even the assistant message carrying Needed: was folded away after after_batch.
    sess2 = Session(tmp_path)
    loop2 = TurnTodoLoop(sess2, "deploy")
    await sess2.asks.hold(a1, call_key("shell", {"command": "./keep.sh"}, folder=tmp_path))
    await sess2.asks.hold(a2, call_key("shell", {"command": "./drop.sh"}, folder=tmp_path))
    msgs2 = [
        ChatMessage(role="user", content="deploy"),
        ChatMessage(role="assistant", content="W."),
    ]
    assert await loop2.at_turn_end(msgs2, "r1") == "retry"
    msgs2.append(ChatMessage(role="assistant", content="Needed: 1\nChecking."))
    msgs2.append(ChatMessage(role="tool", content="ok", tool_call_id="tc-read"))
    await loop2.after_batch(
        msgs2,
        [("fs_read", {"path": "a.txt"})],
        [ToolResult(tool_call_id="tc-read", name="fs_read", status="success", output="ok")],
    )
    folded2 = [
        ChatMessage(role="user", content="[folded turn summary]"),
        ChatMessage(role="assistant", content="Done checking."),
    ]
    assert await loop2.at_turn_end(folded2, "r2") == "end"
    assert [a.summary for a in sess2.asks.waiting] == ["Run `./keep.sh`"]


@pytest.mark.parametrize(
    "prose",
    [
        "Needed: 3 cups of flour\nMix well and bake at 350F.",
        "Needed:\n- 3 cups of flour\n- 1 tsp salt",
    ],
)
def test_non_numeric_needed_prose_is_not_hidden(prose: str) -> None:
    """Only numeric/none Needed: lines are stripped; user-facing prose stays visible (W3B-9)."""
    assert parse_needed(prose, 2) is None
    assert split_needed(prose) is None
    assert without_needed(prose) == prose
    prefix = NeededPrefix()
    app, shown = prefix.feed(prose)
    end_app, end_shown = prefix.close()
    assert (app or "") + (end_app or "") == ""
    assert shown + end_shown == prose


def test_show_again_clears_needed_after_plain_assistant_reply() -> None:
    """show_again stops hiding Needed: after the assistant answers without tool calls (W3B-9)."""
    convo = [
        ChatMessage(role="user", content="Give me a recipe"),
        ChatMessage(role="user", content=f"{WAITING_HEAD}\n1. Run `./a.sh`", check=True),
        ChatMessage(role="assistant", content="Needed: 1\nWaiting on approval."),
        ChatMessage(role="assistant", content="Needed: 1\nSecond plain reply."),
        ChatMessage(role="assistant", content="Needed: 3 cups of flour\nMix well."),
    ]
    show_again(convo)
    assert convo[2].shown == "Waiting on approval."
    assert convo[3].shown is None
    assert convo[4].shown is None


async def test_needed_none_after_hidden_goal_on_non_job_turn_asks_for_answer(
    tmp_path: Path,
) -> None:
    """A non-job turn whose only lines were hidden (Goal: + Needed: none) asks for an answer."""
    folder = tmp_path / "office"
    folder.mkdir()
    model = RawScripted(
        # Turn 1: job that runs review so ReplySides.goal becomes True.
        _todo(("Write note", "in_progress"), goal="Write a.txt"),
        call("fs_write", path="a.txt", content="hello\n"),
        _todo(("Write note", "done", "wrote a.txt")),
        say("Yes, a.txt is written.\nWrote a.txt."),
        call("shell", command="cat a.txt"),
        say("Wrote a.txt.\nGoal: met"),
        say("Goal: met"),
        # Turn 2: non-job turn holds ask_user, emits Goal: line (hidden by earlier=True),
        # then drops the ask with Needed: none (hidden by NeededPrefix) -> must ask_for_answer.
        call(
            "ask_user",
            questions=[
                {
                    "question": "Continue?",
                    "options": [{"label": "Yes"}, {"label": "No"}],
                }
            ],
        ),
        say("Goal: not met, missing confirmation"),
        say("Needed: none"),
        say("All done, no confirmation was needed."),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Write a.txt.")
        await ended(chat, turns=1)
        assert chat.reply_sides is not None and chat.reply_sides.goal is True
        before = len(chat.event_log.all_events)
        await chat.add_user_message("Quick check without tasks.")
        await ended(chat, turns=2)
        turn2_events = chat.event_log.all_events[before:]
        visible = _visible_deltas(turn2_events)
        assert "All done, no confirmation was needed." in visible
        assert endings(chat)[-1].asks_waiting == 0
