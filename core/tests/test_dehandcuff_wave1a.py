"""Focused regression tests for Commit 1 (core loop, caching, skills, defaults)."""

from __future__ import annotations

from pathlib import Path

from tests.test_loop import make_config, mock_factory, start_loop, wait_for_turn
from tstd.autonomy import AmbiguousClassifier
from tstd.autonomy.classifier import Boundary, DecisionClass, DecisionClassifier, DecisionRequest
from tstd.compaction_model import usable_summary
from tstd.config import (
    AutonomyConfig,
    CompactionConfig,
    ComputerUseConfig,
    ModelConfig,
    Preset,
    ProviderRetryConfig,
    TierConfig,
    WorktreeConfig,
)
from tstd.context.prompt import PromptAssembler
from tstd.fallback import backup_wanted
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.policy import ApprovalOutcome
from tstd.reply_retry import StreamResult
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.registry import Tool, ToolRegistry


def _single_model_config() -> ModelConfig:
    tier = TierConfig(
        slug="single-model",
        base_url="http://mock.local/v1",
        input_price=1.0,
        output_price=2.0,
        cache_read_price=0.5,
        context_window=128000,
        max_output_tokens=32768,
    )
    return ModelConfig(
        presets={"single": Preset(brain=tier, worker=tier, validator=tier)},
        active_preset="single",
    )


async def test_single_model_preset_stays_on_brain_after_lead_turns(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    router = TierRouter(lead_turns=2)
    mock = MockProvider(scripts={"single-model": Script(kind="stream", content="Reply")})
    runner = await start_loop(session, router, mock, _single_model_config())
    try:
        for i in range(1, 5):
            await session.add_user_message(f"Turn {i}")
            tc = await wait_for_turn(session, i)
            assert tc.tier == "brain"
    finally:
        await runner.cancel()
    assert len({call.messages[0].content for call in mock.calls}) == 1


async def test_worker_system_prompt_is_cache_stable_across_user_messages(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    router = TierRouter(lead_turns=1)
    mock = MockProvider(
        scripts={
            "test-brain": Script(kind="stream", content="Brain"),
            "test-worker": Script(kind="stream", content="Worker"),
        }
    )
    runner = await start_loop(session, router, mock, make_config())
    try:
        await session.add_user_message("first message")
        await wait_for_turn(session, 1)
        await session.add_user_message("second message with unique text")
        await wait_for_turn(session, 2)
        await session.add_user_message("third message completely different")
        await wait_for_turn(session, 3)
    finally:
        await runner.cancel()
    assert mock.calls[1].messages[0].content == mock.calls[2].messages[0].content


async def test_assistant_prose_preserved_alongside_tool_calls(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    registry = ToolRegistry()
    registry.register(
        Tool(
            name="ping",
            description="ping",
            parameters={"type": "object", "properties": {}},
            side_effect_class="auto",
        )
    )

    async def _approve(*_args: object) -> ApprovalOutcome:
        return ApprovalOutcome(approved=True)

    async def _always_a(_prompt: str) -> str:
        return "A"

    classifier = AmbiguousClassifier(
        static=DecisionClassifier(Boundary(workspace_root=tmp_path)),
        call_worker=_always_a,
    )
    dispatcher = ToolDispatcher(registry, classifier=classifier, approval_handler=_approve)

    async def _ping(session: object, tool_call_id: str = "") -> str:
        return "pong"

    dispatcher.register_handler("ping", _ping)
    mock = MockProvider(
        sequences={
            "single-model": [
                Script(
                    kind="tool_call",
                    narration="Let me check that first.",
                    tool_name="ping",
                    tool_arguments="{}",
                ),
                Script(kind="stream", content="All good."),
            ]
        }
    )
    factory = mock_factory(mock)
    router = TierRouter(lead_turns=5)
    cfg = _single_model_config()
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s, router, factory, cfg, tool_registry=registry, tool_dispatcher=dispatcher
        ),
    )
    await runner.start()
    try:
        await session.add_user_message("run ping")
        await wait_for_turn(session, 1)
    finally:
        await runner.cancel()

    tool_turn = next(m for m in session.conversation if m.role == "assistant" and m.tool_calls)
    assert tool_turn.content == "Let me check that first."


def test_worker_prompt_retains_loaded_skill_bodies(tmp_path: Path) -> None:
    skill = tmp_path / ".tst" / "skills" / "deploy" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\ndescription: Deploy app\n---\nRUN DEPLOY STEPS\n", encoding="utf-8")
    worker = PromptAssembler(tmp_path, home_dir=tmp_path / "home").assemble_sync(
        "worker", loaded_skills=["deploy"]
    )
    assert "RUN DEPLOY STEPS" in worker.text
    assert "## Skills" not in worker.text


def test_load_skill_classified_as_class_a(tmp_path: Path) -> None:
    decision = DecisionClassifier(Boundary(workspace_root=tmp_path)).classify(
        DecisionRequest(tool_name="load_skill", side_effect_class="auto")
    )
    assert decision.decision_class is DecisionClass.A
    assert decision.rule is not None and decision.rule.id == "load-skill"


def test_backup_wanted_on_asked_to_wait() -> None:
    res = StreamResult(
        content="",
        tool_calls={},
        failed=True,
        error_code="asked_to_wait",
        error_msg="wait",
        raw_detail="",
        finish_reason=None,
        reasoning_details=None,
        retryable=False,
        began=False,
    )
    assert backup_wanted(res) is True


def test_usable_summary_accepts_heading_variants() -> None:
    text = (
        "Sure, here is the summary:\n"
        "### Goal:\nShip feature\n"
        "**Decisions:**\nUse SQLite\n"
        "## files touched\nfoo.py\n"
        "### OPEN ITEMS\nnone\n"
    )
    cleaned = usable_summary(text, custom_prompt=False)
    assert cleaned is not None
    assert cleaned.startswith("### Goal:")


def test_sensible_defaults() -> None:
    assert ComputerUseConfig().max_prompt_images == -1
    assert AutonomyConfig().verify == "off"
    assert WorktreeConfig().enabled is False
    assert CompactionConfig().summary == "model"
    assert CompactionConfig().summary_max_tokens == 4096
    assert ProviderRetryConfig().max_retries == 5
