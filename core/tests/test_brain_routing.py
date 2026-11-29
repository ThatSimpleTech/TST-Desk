"""Who answers, said plainly and kept across a restart (JOURNEY1-10).

The Brain answers a chat's first two model calls, then the Worker. That
count used to start again after a restart, so the Brain came back. A
team can choose "Brain opens every message" instead. Every response says
which tier and model wrote it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, ask, recv_until, window
from tstd import e2e_ui
from tstd.mock import MockProvider, Script
from tstd.router import TierRouter


def test_the_count_goes_on_across_messages_unless_the_team_opens_each_one() -> None:
    router = TierRouter(lead_turns=2)
    tiers = []
    for _ in range(2):
        router.begin_user_turn()
        tiers += [router.record_turn_start(), router.record_turn_start()]
    assert tiers == ["brain", "brain", "worker", "worker"]

    every = TierRouter(lead_turns=2)
    every.set_per_message(True)
    tiers = []
    for _ in range(2):
        every.begin_user_turn()
        tiers += [every.record_turn_start(), every.record_turn_start(), every.record_turn_start()]
    assert tiers == ["brain", "brain", "worker", "brain", "brain", "worker"]


def test_a_restored_count_routes_as_before_the_restart() -> None:
    router = TierRouter(lead_turns=2)
    router.restore_turn_count(2)
    router.begin_user_turn()
    assert router.record_turn_start() == "worker"


def test_an_unattended_runs_steps_are_not_new_messages() -> None:
    from tstd.loop import brain_opens_this_message
    from tstd.session import QueuedUserMessage, Session

    session = Session("/tmp/ws")
    session.brain_every_message = lambda: True
    config = object()
    step = QueuedUserMessage(display="go on", provider="go on", autonomy_step=True)
    assert brain_opens_this_message(session, config, step) is False  # type: ignore[arg-type]
    # The person's own message, whenever it comes, opens with the Brain.
    mine = QueuedUserMessage.plain("one more thing")
    assert brain_opens_this_message(session, config, mine) is True  # type: ignore[arg-type]


async def test_the_runner_marks_its_continue_prompt_and_a_restart_keeps_it(
    tmp_path: Path,
) -> None:
    from tests.test_autonomy_loop import _wire_autonomy, make_charter
    from tstd.autonomy.runner import advance_autonomy
    from tstd.queued_messages import messages_from_rows, queue_rows
    from tstd.session import Session

    session = Session(str(tmp_path))
    _wire_autonomy(session, make_charter())
    assert await advance_autonomy(session) is True
    queued = await session.wait_for_user_message()
    assert queued is not None and queued.autonomy_step
    (back,) = messages_from_rows(queue_rows([queued]))
    assert back.autonomy_step, "a held continue prompt is still one after a restart"


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


def _team_folder(tmp_path: Path) -> Path:
    # walk-team: Brain on walk/model-a, Worker on walk/model-b.
    data = tmp_path / "d"
    data.mkdir()
    e2e_ui._seed_config(data)
    text = (data / "config.yaml").read_text(encoding="utf-8")
    (data / "config.yaml").write_text(text + "\nactive_preset: walk-team\n", encoding="utf-8")
    return data


async def _say(ws: Any, sid: str, text: str) -> list[dict[str, Any]]:
    await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": text}))
    await recv_until(ws, lambda f: f.get("type") == "user_turn" and f.get("content") == text)
    frames: list[dict[str, Any]] = []

    def done(frame: dict[str, Any]) -> bool:
        frames.append(frame)
        return frame.get("type") == "turn_complete"

    await recv_until(ws, done)
    return frames


def _models(provider: MockProvider) -> list[str]:
    return [c.model for c in provider.calls if c.model.startswith("walk/")]


async def test_a_restart_does_not_hand_the_chat_back_to_the_brain(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = _team_folder(tmp_path)
    work = tmp_path / "ws"
    work.mkdir()
    first = MockProvider(default=Script(kind="stream", content="ok"))
    daemon = await fleet.start(data, provider=first)
    async with window(daemon) as ws:
        opened = await ask(ws, {"type": "open_workspace", "path": str(work)}, "session_state")
        sid = str(opened["session_id"])
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        for text in ("one", "two", "three"):
            await _say(ws, sid, text)
    assert _models(first) == ["walk/model-a", "walk/model-a", "walk/model-b"]
    await fleet.stop(daemon)

    second = MockProvider(default=Script(kind="stream", content="ok"))
    daemon = await fleet.start(data, provider=second)
    async with window(daemon) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        await _say(ws, sid, "four")
        assert _models(second) == ["walk/model-b"], "the same tier as before the restart"
        # The team's switch, turned on: the Brain opens the next message.
        await ask(
            ws,
            {"type": "set_brain_every_message", "preset": "walk-team", "on": True},
            "setup_state",
        )
        frames = await _say(ws, sid, "five")
    assert _models(second)[-1] == "walk/model-a"
    said = [f for f in frames if f.get("type") == "assistant_model"]
    assert said and said[0]["tier"] == "brain" and said[0]["model"] == "walk/model-a"
    first_text = next(i for i, f in enumerate(frames) if f.get("type") == "assistant_delta")
    assert frames.index(said[0]) < first_text, "who writes it comes before the text"
    assert "brain_every_message: true" in (data / "config.yaml").read_text(encoding="utf-8")
