"""Grok review rounds, quiet replies, ending cards, and undo coverage (TD-5604)."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.test_grok_loop import FakeAcp
from tests.undo_chat import attach_undo
from tstd.config import LoopConfig
from tstd.grok_acp import GrokEngineError
from tstd.grok_loop import grok_loop
from tstd.protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    CostUpdate,
    GoalCheck,
    TodoLoop,
    TurnComplete,
    UserTurn,
)
from tstd.provider import shown_text
from tstd.result_files import said_in
from tstd.session import Session
from tstd.turn_owner import OWNS_REQUEST
from tstd.undo_calls import ChatUndo


class ScriptedAcp(FakeAcp):
    """Fake ACP client that replays a sequence of prompt handlers."""

    def __init__(
        self,
        steps: list[Callable[[ScriptedAcp, str], Any]],
    ) -> None:
        super().__init__()
        self._steps = list(steps)
        self._step_idx = 0

    async def say(self, text: str) -> None:
        assert self._update is not None
        await self._update(
            {
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                }
            }
        )

    async def tool(self, call_id: str, title: str, raw_input: dict[str, Any] | None = None) -> None:
        assert self._update is not None
        await self._update(
            {
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": call_id,
                    "title": title,
                    "rawInput": raw_input or {},
                }
            }
        )
        await self._update(
            {
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": call_id,
                    "status": "completed",
                    "rawOutput": "ok",
                }
            }
        )

    async def prompt(
        self,
        session_id: str,
        text: str,
        images: list[tuple[str, bytes, str]] | None = None,
        files: list[tuple[str, str, str]] | None = None,
    ) -> dict[str, Any]:
        self.prompts.append((session_id, text))
        idx = self._step_idx
        self._step_idx += 1
        handler = self._steps[idx] if idx < len(self._steps) else self._steps[-1]
        result = await handler(self, text)
        return result if isinstance(result, dict) else {"stopReason": "end_turn"}


def _session(tmp_path: Path) -> tuple[Session, Path, ChatUndo]:
    top = tmp_path / "work"
    top.mkdir(parents=True, exist_ok=True)
    session = Session(str(top))
    session.engine = "grok"
    undo = attach_undo(session, tmp_path / "data")
    return session, top, undo


async def _wait_for_turn_complete(session: Session) -> None:
    done = asyncio.Event()
    if any(isinstance(e, TurnComplete) for e in session.event_log.events_from(1)):
        return

    async def on_event(event: Any, _log: Any) -> None:
        if isinstance(event, TurnComplete):
            done.set()

    session.event_log.subscribe(on_event)
    if any(isinstance(e, TurnComplete) for e in session.event_log.events_from(1)):
        return
    async with asyncio.timeout(15.0):
        await done.wait()


async def _run_turn(
    session: Session,
    acp: FakeAcp,
    message: str,
    *,
    loop: LoopConfig | None = None,
) -> list[Any]:
    await session.set_state("running")
    kwargs: dict[str, Any] = {"client": acp, "binary": ""}
    if loop is not None:
        kwargs["loop"] = loop
    task = asyncio.create_task(grok_loop(session, **kwargs))
    await session.add_user_message(message)
    await _wait_for_turn_complete(session)
    await session.cancel()
    await asyncio.wait_for(task, timeout=10)
    return list(session.event_log.events_from(1))


@pytest.mark.asyncio
async def test_grok_runs_review_followup_after_file_changes_and_sums_cost(tmp_path: Path) -> None:
    """After a Grok turn that changed files, send the review note until Goal: met,
    hiding Goal: met from shown chat and summing tokens/cost across prompts."""
    session, top, _ = _session(tmp_path)

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.tool("tc-1", "Write", {"path": "index.html"})
        (top / "index.html").write_text("<h1>Hello</h1>\n")
        await acp.say("Created index.html with a greeting.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 100, "cost": 0.01}}

    async def review_clean(acp: ScriptedAcp, text: str) -> dict[str, Any]:
        assert "Review round 1" in text
        assert "Goal: met" in text
        await acp.say("Goal: met")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 40, "cost": 0.005}}

    acp = ScriptedAcp([initial, review_clean])
    events = await _run_turn(session, acp, "Write index.html with a greeting.")

    assert len(acp.prompts) == 2
    deltas = "".join(e.delta for e in events if isinstance(e, AssistantDelta))
    assert "Created index.html with a greeting." in deltas
    assert "Goal: met" not in deltas
    assert "Goal:" not in said_in(events)
    assert all("Goal:" not in shown_text(m) for m in session.conversation if m.role == "assistant")

    for_app = "".join(e.delta for e in events if isinstance(e, AssistantReasoning) and e.for_app)
    assert "Goal: met" in for_app

    todos = [e for e in events if isinstance(e, TodoLoop)]
    assert [(t.kind, t.round, t.round_limit) for t in todos] == [
        ("review_started", 1, 5),
        ("review_clean", 1, 5),
    ]
    assert todos[0].result == ["index.html"]
    assert todos[0].asks_goal is True

    goals = [e for e in events if isinstance(e, GoalCheck)]
    assert len(goals) == 1
    assert goals[0].scope == "goal" and goals[0].answer == "closer"

    costs = [e for e in events if isinstance(e, CostUpdate)]
    assert costs and costs[-1].turn_cost == pytest.approx(0.015)

    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.tokens == 140
    assert end.cost == pytest.approx(0.015)
    assert end.outcome == "checked"
    assert end.card is not None and end.card.state == "done" and end.card.line is None
    assert end.result == ["index.html"]
    assert end.changed_count == 1


@pytest.mark.asyncio
async def test_grok_multi_round_review_lays_out_before_files_and_covers_undo(
    tmp_path: Path,
) -> None:
    """Round 1 edits trigger round 2 with before/ files, undo attributes all rounds to this chat,
    and scratch/before is cleaned up when the turn ends."""
    session, top, undo = _session(tmp_path)
    (top / "page.html").write_text("<p>original</p>\n")
    before_seen: list[str] = []

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "page.html").write_text("<p>v1 typo</p>\n")
        await acp.say("Updated page.html.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 50, "cost": 0.01}}

    async def round_one(acp: ScriptedAcp, text: str) -> dict[str, Any]:
        assert "Review round 1" in text
        (top / "page.html").write_text("<p>v2 fixed</p>\n")
        await acp.say("Fixed typo in page.html.\n\nGoal: met")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 30, "cost": 0.005}}

    async def round_two(acp: ScriptedAcp, text: str) -> dict[str, Any]:
        assert "Review round 2" in text
        assert "Changed since the last review round: page.html" in text
        older = session.scratch_path / "before" / "page.html"
        assert older.is_file()
        before_seen.append(older.read_text())
        await acp.say("Goal: met")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 20, "cost": 0.002}}

    acp = ScriptedAcp([initial, round_one, round_two])
    events = await _run_turn(session, acp, "Update page.html.")
    await undo.settle()

    assert len(acp.prompts) == 3
    assert before_seen == ["<p>v1 typo</p>\n"]
    assert not (session.scratch_path / "before").exists()

    deltas = "".join(e.delta for e in events if isinstance(e, AssistantDelta))
    assert "Fixed typo in page.html." in deltas
    assert "Goal: met" not in deltas

    todos = [e for e in events if isinstance(e, TodoLoop)]
    assert [(t.kind, t.round) for t in todos] == [
        ("review_started", 1),
        ("review_started", 2),
        ("review_clean", 2),
    ]
    assert todos[0].result == ["page.html"]
    assert todos[1].result == []

    # Undo store covers edits from BOTH prompt 0 and round 1 under "this" chat.
    (turn,) = [e for e in events if isinstance(e, UserTurn)]
    anchor = await undo.anchor(turn.seq)
    assert anchor is not None
    now = await asyncio.to_thread(anchor.store.point, session.id, undo.seq, "look", "")
    assert now is not None
    changes = await asyncio.to_thread(anchor.store.changed, anchor.point, now)
    assert {c.path: (c.how, c.by) for c in changes} == {"page.html": ("changed", "this")}

    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.tokens == 100
    assert end.cost == pytest.approx(0.017)
    assert end.outcome == "checked"


@pytest.mark.asyncio
async def test_grok_put_in_and_taken_out_starts_no_further_round(tmp_path: Path) -> None:
    """Changes put in and reverted within a review round count as no change (Row 4.4)."""
    session, top, _ = _session(tmp_path)

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "app.py").write_text("x = 1\n")
        await acp.say("Wrote app.py.")
        return {"stopReason": "end_turn"}

    async def round_one(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "app.py").write_text("x = 2\n")
        (top / "app.py").write_text("x = 1\n")
        await acp.say("Goal: met")
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([initial, round_one])
    events = await _run_turn(session, acp, "Write app.py.")

    assert len(acp.prompts) == 2
    todos = [e for e in events if isinstance(e, TodoLoop)]
    assert [(t.kind, t.round) for t in todos] == [("review_started", 1), ("review_clean", 1)]


@pytest.mark.asyncio
async def test_grok_caps_at_five_review_rounds_and_never_stops_for_progress(tmp_path: Path) -> None:
    """Grok gets the same 5 review rounds as normal chats and never stops early for want of
    progress, even if every round repeats the same edit or says Goal: not met."""
    session, top, _ = _session(tmp_path)
    counter = [0]

    async def always_changes(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        n = counter[0]
        counter[0] += 1
        # Oscillate between two contents so every round really changes the file.
        (top / "app.py").write_text(f"val = {n % 2}\n")
        await acp.say(f"Pass {n}.\n\nGoal: met" if n > 0 else "Created app.py.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 10, "cost": 0.01}}

    acp = ScriptedAcp([always_changes])
    events = await _run_turn(session, acp, "Write app.py.")

    # 1 initial prompt + 5 review rounds = 6 prompts.
    assert len(acp.prompts) == 6
    todos = [e for e in events if isinstance(e, TodoLoop)]
    assert [(t.kind, t.round, t.round_limit) for t in todos] == [
        ("review_started", 1, 5),
        ("review_started", 2, 5),
        ("review_started", 3, 5),
        ("review_started", 4, 5),
        ("review_started", 5, 5),
        ("review_limit", 5, 5),
    ]
    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.tokens == 60
    assert end.cost == pytest.approx(0.06)
    assert end.outcome == "unchecked"
    assert end.card is not None and end.card.state == "unchecked"


@pytest.mark.asyncio
async def test_grok_not_met_retries_up_to_five_rounds_and_ends_not_finished(tmp_path: Path) -> None:
    """When Grok says Goal: not met without changing files, follow-up rounds run up to 5
    without ever stopping early for want of progress."""
    session, top, _ = _session(tmp_path)

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "page.html").write_text("<p>draft</p>\n")
        await acp.say("Drafted page.html.")
        return {"stopReason": "end_turn"}

    async def not_met(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say("The footer is still missing.\n\nGoal: not met, Footer is still missing.")
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([initial, not_met])
    events = await _run_turn(session, acp, "Build page.html with a footer.")

    assert len(acp.prompts) == 6
    deltas = "".join(e.delta for e in events if isinstance(e, AssistantDelta))
    assert "Goal: not met" not in deltas
    todos = [e for e in events if isinstance(e, TodoLoop)]
    assert todos[-1].kind == "review_limit" and todos[-1].round == 5
    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.card is not None
    assert end.card.state == "not_finished"
    assert end.card.line == "Footer is still missing."


@pytest.mark.asyncio
@pytest.mark.parametrize("cmd", ["/compact", "/review", "/clear"])
async def test_grok_skips_review_after_slash_commands(tmp_path: Path, cmd: str) -> None:
    """Slash commands never get review follow-ups, even if files change."""
    session, top, _ = _session(tmp_path)

    async def touches_file(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "note.txt").write_text("touched\n")
        await acp.say("Command done.")
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([touches_file])
    events = await _run_turn(session, acp, cmd)

    assert len(acp.prompts) == 1
    assert [e for e in events if isinstance(e, TodoLoop)] == []
    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.outcome is None and end.card is None


@pytest.mark.asyncio
async def test_grok_skips_review_when_no_files_changed(tmp_path: Path) -> None:
    """A turn that changed no project files gets no review follow-up and no card."""
    session, top, _ = _session(tmp_path)
    (top / "readme.md").write_text("hello\n")

    async def read_only(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.tool("tc-1", "Read", {"path": "readme.md"})
        await acp.say("The file says hello.")
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([read_only])
    events = await _run_turn(session, acp, "What does readme.md say?")

    assert len(acp.prompts) == 1
    assert [e for e in events if isinstance(e, TodoLoop)] == []
    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.outcome is None and end.card is None


@pytest.mark.asyncio
async def test_grok_ignores_gitignored_files_for_review_trigger(tmp_path: Path) -> None:
    """Writing only gitignored build/cache files does not trigger a review round."""
    session, top, _ = _session(tmp_path)
    await asyncio.to_thread(subprocess.run, ["git", "init", "-q"], cwd=top, check=True)
    (top / ".gitignore").write_text("*.log\n")
    (top / "main.py").write_text("print('ok')\n")

    async def runs_test(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "run.log").write_text("passed\n")
        await acp.say("Tests passed.")
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([runs_test])
    events = await _run_turn(session, acp, "Run the tests.")

    assert len(acp.prompts) == 1
    assert [e for e in events if isinstance(e, TodoLoop)] == []


@pytest.mark.asyncio
async def test_grok_quiet_reply_hides_progress_lines_and_supports_new_reply(tmp_path: Path) -> None:
    """TD-5607: progress talk and Goal: lines never leak into shown chat; New reply: emits
    a corrected AssistantModel cleanly."""
    session, top, _ = _session(tmp_path)

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "report.md").write_text("Total: 42\n")
        await acp.say("Wrote report.md with total 40.")
        return {"stopReason": "end_turn"}

    async def review_corrects(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say(
            "New reply:\nStep 2 of 2 is done.\nWrote report.md with total 42.\n\nGoal: met"
        )
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([initial, review_corrects])
    events = await _run_turn(session, acp, "Write report.md.")

    models = [e for e in events if isinstance(e, AssistantModel)]
    assert any(m.corrects for m in models)
    assert all(m.clean for m in models)
    deltas = "".join(e.delta for e in events if isinstance(e, AssistantDelta))
    assert "Wrote report.md with total 42." in deltas
    assert "Goal: met" not in deltas
    assert "New reply:" not in deltas
    assert "Step 2 of 2 is done." not in deltas
    assert "Wrote report.md with total 42." in said_in(events)
    assert "Goal:" not in said_in(events)


@pytest.mark.asyncio
async def test_grok_needs_user_and_waiting_cards(tmp_path: Path) -> None:
    """Goal: needs the user and Goal: waiting produce honest one-sentence TD-5607 cards."""
    session, top, _ = _session(tmp_path)

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "cfg.yaml").write_text("host: pending\n")
        await acp.say("Created cfg.yaml.")
        return {"stopReason": "end_turn"}

    async def needs(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say(
            "Which database host should I put in cfg.yaml?\n\n"
            "Goal: needs the user, Which database host should I put in cfg.yaml?"
        )
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([initial, needs])
    events = await _run_turn(session, acp, "Configure cfg.yaml.")

    deltas = "".join(e.delta for e in events if isinstance(e, AssistantDelta))
    assert "Goal: needs the user" not in deltas
    assert "Which database host should I put in cfg.yaml?" in deltas
    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.outcome == "needs_you"
    assert end.card is not None
    assert end.card.state == "needs_you"
    assert end.card.line == "Which database host should I put in cfg.yaml?"

    # Waiting case on a second session.
    session2, top2, _ = _session(tmp_path / "w")

    async def initial2(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top2 / "deploy.txt").write_text("triggered\n")
        await acp.say("Triggered deploy.")
        return {"stopReason": "end_turn"}

    async def waiting(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say(
            "Deploy is running in CI.\n\nGoal: waiting, Waiting for the CI deploy to finish."
        )
        return {"stopReason": "end_turn"}

    events2 = await _run_turn(session2, ScriptedAcp([initial2, waiting]), "Trigger deploy.")
    (end2,) = [e for e in events2 if isinstance(e, TurnComplete)]
    assert end2.card is not None
    assert end2.card.state == "waiting"
    assert end2.card.line == "Waiting for the CI deploy to finish."
    assert end2.card.wakes is False


@pytest.mark.asyncio
async def test_grok_stop_and_good_enough_during_review_round(tmp_path: Path) -> None:
    """Clicking 'Good enough, stop here' during a review round stops cleanly with a card and
    names what changed after the first version."""
    session, top, _ = _session(tmp_path)
    in_review = asyncio.Event()
    release = asyncio.Event()

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "site.html").write_text("<h1>v1</h1>\n")
        await acp.say("Built site.html.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 50, "cost": 0.01}}

    async def hanging_review(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "site.html").write_text("<h1>v2</h1>\n")
        in_review.set()
        await release.wait()
        return {"stopReason": "cancelled"}

    acp = ScriptedAcp([initial, hanging_review])
    orig_cancel = acp.cancel

    async def cancel_and_release(sid: str) -> None:
        await orig_cancel(sid)
        release.set()

    acp.cancel = cancel_and_release  # type: ignore[method-assign]
    await session.set_state("running")
    task = asyncio.create_task(grok_loop(session, client=acp, binary=""))  # type: ignore[arg-type]
    await session.add_user_message("Build site.html.")
    await asyncio.wait_for(in_review.wait(), timeout=15)
    await session.stop_turn(good_enough=True)
    await _wait_for_turn_complete(session)
    await session.cancel()
    await asyncio.wait_for(task, timeout=10)

    events = list(session.event_log.events_from(1))
    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.failed is False
    assert end.error_code == "stopped"
    assert end.card is not None and end.card.state == "unchecked"
    assert end.card.line == "site.html was changed after the first version."
    assert end.result == ["site.html"]
    assert end.tokens == 50 and end.cost == pytest.approx(0.01)


@pytest.mark.asyncio
async def test_grok_error_during_review_keeps_initial_work_as_unchecked(tmp_path: Path) -> None:
    """An engine error on a review follow-up ends cleanly as Done, not checked instead of
    failing the whole turn."""
    session, top, _ = _session(tmp_path)

    async def initial(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "app.py").write_text("ok = True\n")
        await acp.say("Created app.py.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 25, "cost": 0.005}}

    async def boom(_acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        raise GrokEngineError("agent_exited", "grok exited during review")

    events = await _run_turn(session, ScriptedAcp([initial, boom]), "Create app.py.")
    (end,) = [e for e in events if isinstance(e, TurnComplete)]
    assert end.failed is False
    assert end.outcome == "unchecked"
    assert end.card is not None and end.card.state == "unchecked"
    assert end.tokens == 25 and end.cost == pytest.approx(0.005)


@pytest.mark.asyncio
async def test_grok_respects_loop_config_and_owns_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LoopConfig(enforcement='off') and OWNS_REQUEST['grok']=False disable review rounds;
    enforcement='end_check' runs 1 round."""
    session, top, _ = _session(tmp_path / "off")

    async def writes(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "a.py").write_text("x = 1\n")
        await acp.say("Wrote a.py.")
        return {"stopReason": "end_turn"}

    acp = ScriptedAcp([writes])
    await _run_turn(session, acp, "Write a.py.", loop=LoopConfig(enforcement="off"))
    assert len(acp.prompts) == 1

    session2, top2, _ = _session(tmp_path / "ec")
    n = [0]

    async def writes2(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        n[0] += 1
        (top2 / "b.py").write_text(f"x = {n[0]}\n")
        await acp.say(f"Pass {n[0]}.")
        return {"stopReason": "end_turn"}

    acp2 = ScriptedAcp([writes2])
    await _run_turn(session2, acp2, "Write b.py.", loop=LoopConfig(enforcement="end_check"))
    assert len(acp2.prompts) == 2

    monkeypatch.setattr("tstd.turn_owner.OWNS_REQUEST", {**OWNS_REQUEST, "grok": False})
    session3, top3, _ = _session(tmp_path / "no-own")

    async def writes3(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top3 / "c.py").write_text("x = 1\n")
        await acp.say("Wrote c.py.")
        return {"stopReason": "end_turn"}

    acp3 = ScriptedAcp([writes3])
    await _run_turn(session3, acp3, "Write c.py.")
    assert len(acp3.prompts) == 1


@pytest.mark.asyncio
async def test_grok_ask_again_keeps_last_check_and_hides_repeats_and_confirmations(
    tmp_path: Path,
) -> None:
    """W5B-7: follow-up goal asks (ask_again/met_but/named_not_done) do not emit
    TodoLoop(sent_back, asks_goal=True), so sides.noted stays True and repeats/confirmations
    stay out of visible AssistantDelta both live and on sort_log replay."""
    from tstd.reply_sides import sort_log

    # 1. Repeated report on ask_again stays suppressed.
    session, top, _ = _session(tmp_path / "repeat")
    report = (
        "I created calculator.py with add, subtract, multiply, and divide functions, "
        "and added comprehensive unit tests in test_calculator.py."
    )

    async def s0(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "calculator.py").write_text("def add(a, b): return a + b\n")
        await acp.say(report)
        return {"stopReason": "end_turn"}

    async def s1(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say("Checked calculator.py and tests.")
        return {"stopReason": "end_turn"}

    async def s2(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say(f"{report}\n\nGoal: met")
        return {"stopReason": "end_turn"}

    events = await _run_turn(session, ScriptedAcp([s0, s1, s2]), "Build calculator.py")
    deltas = "".join(e.delta for e in events if isinstance(e, AssistantDelta))
    assert deltas.count("I created calculator.py with add") == 1
    assert not any(isinstance(e, TodoLoop) and e.kind == "sent_back" for e in events)
    old_events = [
        e.model_copy(update={"clean": False}) if e.type == "assistant_model" else e for e in events
    ]
    replayed = "".join(e.delta for e in sort_log(old_events, top) if isinstance(e, AssistantDelta))
    assert replayed.count("I created calculator.py with add") == 1

    # 2. Short unchanged review confirmation stays quiet on ask_again.
    session2, top2, _ = _session(tmp_path / "confirm")

    async def b0(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top2 / "app.py").write_text("print('hi')\n")
        await acp.say("Created app.py that prints hi.")
        return {"stopReason": "end_turn"}

    async def b1(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say("Verified app.py runs cleanly.")
        return {"stopReason": "end_turn"}

    async def b2(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say("Everything matches your request with no issues found.\n\nGoal: met")
        return {"stopReason": "end_turn"}

    events2 = await _run_turn(session2, ScriptedAcp([b0, b1, b2]), "Create app.py")
    deltas2 = "".join(e.delta for e in events2 if isinstance(e, AssistantDelta))
    assert "Everything matches your request" not in deltas2


@pytest.mark.asyncio
async def test_grok_followup_interrupting_review_keeps_cost_and_pops_check_note(
    tmp_path: Path,
) -> None:
    """W5B-4: queued follow-up interrupting a Grok review round records accumulated cost,
    persists conversation, and pops the dangling check=True review note."""
    from tstd.protocol import CostUpdate

    session, top, _ = _session(tmp_path / "followup")
    r2_started = asyncio.Event()
    saves = 0

    async def _on_saved() -> None:
        nonlocal saves
        saves += 1

    session._conversation_hook = _on_saved

    async def s0(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "index.html").write_text("<h1>v1</h1>\n")
        await acp.say("Created index.html.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 1000, "cost": 0.05}}

    async def s1(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        (top / "index.html").write_text("<h1>v2</h1>\n")
        await acp.say("Polished index.html.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 500, "cost": 0.03}}

    async def s2(_acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        r2_started.set()
        await asyncio.sleep(5.0)
        return {"stopReason": "end_turn", "usage": {"total_tokens": 200, "cost": 0.02}}

    async def s3(acp: ScriptedAcp, _text: str) -> dict[str, Any]:
        await acp.say("Explained how it works.")
        return {"stopReason": "end_turn", "usage": {"total_tokens": 100, "cost": 0.01}}

    acp = ScriptedAcp([s0, s1, s2, s3])
    await session.set_state("running")
    task = asyncio.create_task(grok_loop(session, client=acp, loop=LoopConfig()))
    try:
        await session.add_user_message("Make index.html")
        await asyncio.wait_for(r2_started.wait(), timeout=10.0)
        saves_before = saves
        await session.add_user_message("Actually just explain how it works")
        done = asyncio.Event()

        async def _sub(ev: Any, _log: Any) -> None:
            if isinstance(ev, TurnComplete):
                done.set()

        session.event_log.subscribe(_sub)
        if not any(isinstance(e, TurnComplete) for e in session.event_log.all_events):
            await asyncio.wait_for(done.wait(), timeout=10.0)
    finally:
        await session.cancel()
        await asyncio.wait_for(task, timeout=5.0)

    costs = [e for e in session.event_log.all_events if isinstance(e, CostUpdate)]
    assert costs and costs[-1].session_cost == pytest.approx(0.09)
    assert saves > saves_before
    assert not any(
        session.conversation[i].role == "user"
        and session.conversation[i].check
        and i + 1 < len(session.conversation)
        and session.conversation[i + 1].role == "user"
        for i in range(len(session.conversation))
    )
