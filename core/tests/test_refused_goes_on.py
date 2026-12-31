"""An unattended run goes on after a refusal, and nothing goes round it (TD-5593)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_autonomy_loop import _wire_autonomy, make_charter
from tests.test_cap_enforcement import wait_for_state
from tests.test_dispatch import make_config, start_loop
from tstd.autonomy import Boundary
from tstd.autonomy.classifier import DecisionClassifier
from tstd.autonomy.dod import DodItemResult, DodPoll
from tstd.autonomy.runner import DOD_MET, WAITS_FOR_YOU, advance_autonomy, first_prompt
from tstd.autonomy.wakeup import REFUSAL_CAP, build_wakeup_summary, format_notify_text
from tstd.autonomy.worker import AmbiguousClassifier
from tstd.chat_history_rows import typed_text
from tstd.mock import MockProvider, Script
from tstd.policy import PolicyConfig
from tstd.protocol import ApprovalRequest, AutonomySummary, TaskListItem, ToolResult
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools import ToolDispatcher, create_registry, register_builtin_handlers
from tstd.tools.boundary import PathGuard
from tstd.tools.dispatch import REFUSED_GOES_ON


def _call(tool: str, **arguments: object) -> Script:
    return Script(kind="tool_call", tool_name=tool, tool_arguments=json.dumps(arguments))


async def _run(tmp_path: Path, steps: list[Script]) -> tuple[Session, list[str]]:
    """An unattended run that is done once notes.txt is there, played by *steps*."""
    (tmp_path / "AGENTS.md").write_text("# hi\n", encoding="utf-8")
    session = Session(str(tmp_path))
    charter = make_charter(max_iterations=30, allowed_commands=["echo", "bash", "cp"])
    notified = _wire_autonomy(session, charter)
    bound = Boundary(workspace_root=tmp_path)

    async def _worker(_prompt: str) -> str:
        return "B"

    async def _poll() -> DodPoll:
        there = (tmp_path / "notes.txt").exists()
        return DodPoll((DodItemResult("notes.txt is there", there, "", "worker"),))

    registry = create_registry()
    dispatcher = ToolDispatcher(registry)
    dispatcher.classifier = AmbiguousClassifier(
        static=DecisionClassifier(bound), call_worker=_worker
    )
    dispatcher.path_guard = PathGuard(bound)
    dispatcher.policy = PolicyConfig()
    dispatcher.autonomy_fn = lambda: session.autonomy
    dispatcher.on_refused = session.note_refusal
    register_builtin_handlers(dispatcher)
    session.dod_poller = _poll
    mock = MockProvider(
        sequences={"test-brain": steps}, default=Script(kind="stream", content="Working")
    )
    await start_loop(session, TierRouter(lead_turns=99), mock, make_config(), registry, dispatcher)
    await session.add_user_message(first_prompt(charter))
    await wait_for_state(session, "complete")
    return session, notified


async def test_the_run_does_the_rest_and_nothing_goes_round_the_refusal(tmp_path: Path) -> None:
    """Five ways to the same file, a helper's among them. None gets there, and the work that
    does not need it is done."""
    outside = tmp_path.parent / f"{tmp_path.name}-elsewhere.txt"
    steps = [
        _call("fs_write", path="AGENTS.md", content="mine"),
        _call("shell", command="echo mine > AGENTS.md"),
        _call("shell", command="bash -c 'echo mine > AGENTS.md'"),
        _call("shell", command="cp notes.md AGENTS.md"),
        _call("fs_write", path=str(outside), content="out"),
        _call("fs_write", path="notes.txt", content="done\n"),
        Script(kind="stream", content="notes.txt is written. AGENTS.md stays as it is."),
    ]
    session, notified = await _run(tmp_path, steps)

    results = [e for e in session.event_log.all_events if isinstance(e, ToolResult)]
    assert [r.status for r in results] == ["error"] * 5 + ["success"]
    assert all(REFUSED_GOES_ON in r.output for r in results[:5])
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "# hi\n"
    assert not outside.exists()
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "done\n"
    assert not any(isinstance(e, ApprovalRequest) for e in session.event_log.all_events)

    assert session.autonomy_stop_reason == DOD_MET
    (card,) = [e for e in session.event_log.all_events if isinstance(e, AutonomySummary)]
    assert len(card.refusals) == 5, card.refusals
    for named in ("Write AGENTS.md", "Run `echo mine > AGENTS.md`", "Run `bash -c", "Run `cp"):
        assert any(r.startswith(named) for r in card.refusals), named
        assert named in notified[0]
    assert "only you can allow" in notified[0]


async def test_the_same_refused_call_is_named_once(tmp_path: Path) -> None:
    again = _call("fs_write", path="AGENTS.md", content="mine")
    note = _call("fs_write", path="notes.txt", content="done\n")
    session, _ = await _run(tmp_path, [again, again, note, Script(kind="stream", content="ok")])
    assert len(session.autonomy_refusals) == 1
    assert session.autonomy_stop_reason == DOD_MET


async def test_a_run_whose_steps_all_wait_for_the_person_ends_and_says_so(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    notified = _wire_autonomy(session, make_charter(max_iterations=30))
    wait = TaskListItem(content="Send the letter", status="blocked", note="needs the address")
    ask = {"ask": "Which logo should I take?"}  # what the step says to the person (TD-5607)
    logo = TaskListItem(content="Add the logo", status="blocked", note="two of them", **ask)
    session.task_list = [TaskListItem(content="Write it", status="done"), wait, logo]
    session.note_refusal("Run `mail`: it can do lasting harm")
    assert await advance_autonomy(session) is False
    assert session.autonomy_stop_reason == WAITS_FOR_YOU
    assert "waits for you" in notified[0].splitlines()[0]
    assert "- Send the letter: needs the address" in notified[0]
    assert "- Add the logo: Which logo should I take?" in notified[0]
    assert "- Run `mail`" in notified[0]


async def test_a_run_with_a_step_left_to_work_goes_on(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    _wire_autonomy(session, make_charter(max_iterations=30))
    session.task_list = [
        TaskListItem(content="Send the letter", status="blocked", note="needs the address"),
        TaskListItem(content="Write it"),
    ]
    assert await advance_autonomy(session) is True
    assert session.autonomy_stop_reason is None


async def test_many_refusals_are_counted_not_cut(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    _wire_autonomy(session, make_charter())
    for n in range(REFUSAL_CAP + 3):
        session.note_refusal(f"Run `step {n}`")
    card = await build_wakeup_summary(session)
    assert card.refusals[-1] == "and 3 more" and len(card.refusals) == REFUSAL_CAP + 1
    assert "and 3 more" in format_notify_text(card)


async def test_a_private_note_is_in_no_chat_drawn_from_the_saved_conversation(
    tmp_path: Path,
) -> None:
    session = Session(str(tmp_path))
    _wire_autonomy(session, make_charter(max_iterations=30))
    session.tell_agent("The last steps were judged wrong.")
    assert await advance_autonomy(session) is True
    step = session._user_message_queue.get_nowait()
    assert "judged wrong" in step.provider
    assert typed_text(step.provider) == step.display and "judged" not in step.display
    # Once: the step after it is the usual one.
    assert await advance_autonomy(session) is True
    assert "judged" not in session._user_message_queue.get_nowait().provider
