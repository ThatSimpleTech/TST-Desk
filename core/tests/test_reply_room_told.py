"""The agent knows how long one reply may be, and that a saved file counts (TD-5557).

An agent asked to "return the complete file" spent a fifth of its turn making a page
smaller so that it would fit into a reply whose limit it did not know. The standing
instructions name the limit now, and say where longer work goes. The words must be the
same bytes in every call of a chat, or the provider's prompt cache is lost behind them.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from tests.test_app_goal import _offered
from tests.test_cap_enforcement import make_echo_session
from tests.test_dispatch import start_loop, wait_for_turn
from tests.test_loop import _fs_dispatcher
from tests.test_output_cap import _parent_dispatcher, _workspace, _zero_arg_factory
from tests.test_thinking_cap_retry import _CAP, _RAISED, _config, _thinks_to_cap
from tstd import scratch
from tstd.boundary_config import BoundaryConfig
from tstd.config import ModelConfig, TierConfig
from tstd.context import PromptAssembler
from tstd.context.prompt import BASE_SYSTEM_PROMPT
from tstd.cost import CostTracker
from tstd.mock import MockProvider, Script
from tstd.output_cap import cut_call_note, reply_room_words
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools.delegate import DelegateRuntime, run_worker_child

#: The start of the words, whatever number they name.
_OPENING = reply_room_words(_CAP).split(f"{_CAP:,}")[0]

_MET = Script(kind="stream", content="Goal: met")
_SAID = Script(kind="stream", content="It is done.")


def _write(path: str = "page.html") -> Script:
    arguments = json.dumps({"path": path, "content": "x\n"})
    return Script(kind="tool_call", tool_name="fs_write", tool_arguments=arguments)


def _with(config: ModelConfig, tier: str = "brain", **changed: object) -> ModelConfig:
    """*config* with other settings for one tier's model."""
    preset = config.presets["test"]
    model = getattr(preset, tier).model_copy(update=changed)
    return config.model_copy(
        update={"presets": {"test": preset.model_copy(update={tier: model})}},
    )


async def _chat(
    workspace: Path,
    scripts: dict[str, list[Script]],
    *,
    messages: tuple[str, ...] = ("Build the page.",),
    configs: tuple[ModelConfig, ...] = (),
    lead_turns: int = 80,
    plan: bool = False,
) -> tuple[Session, list[tuple[str, str]], MockProvider]:
    """One turn for each message, the n-th with the n-th config: the chat, and the model
    and system message of each call that a turn made."""
    session = Session(str(workspace))
    mock = MockProvider(sequences=scripts, default=_MET)
    registry, dispatcher = _fs_dispatcher(workspace)
    first = configs[0] if configs else _config()
    router = TierRouter(lead_turns=lead_turns)
    router.set_plan(plan)
    runner = await start_loop(session, router, mock, first, registry, dispatcher)
    try:
        for n, message in enumerate(messages, start=1):
            if n <= len(configs):
                session.config = configs[n - 1]
            await session.add_user_message(message)
            await wait_for_turn(session, n, 20.0)
    finally:
        await runner.cancel()
    calls = [
        (call.model, content_as_text(call.messages[0].content))
        for call in mock.calls
        if call.model != "test-validator" and call.messages[0].role == "system"
    ]
    return session, calls, mock


# ── What the words say ───────────────────────────────────────────────────


@pytest.mark.parametrize(("limit", "named"), [(4_096, "4,096"), (128_000, "128,000")])
def test_the_words_name_the_limit_and_where_longer_work_goes(limit: int, named: str) -> None:
    words = reply_room_words(limit)
    assert f"room for at least {named} tokens" in words
    assert "thinking" in words and "tool calls" in words and "cut off" in words
    assert "a file in the project" in words and "says where it is" in words
    # A file is one tool call, and that has the same limit.
    assert "in several calls" in words
    assert "counts as handed in" in words and "return the complete file" in words
    assert "Never make work smaller" in words
    assert "if the user asked to be given the file, send it too" in words
    assert "\n" not in words and len(words.split()) < 140


def test_what_fits_stays_in_the_reply() -> None:
    words = reply_room_words(_CAP)
    fits = words.split("What fits belongs in the reply itself: ")[1].split(".")[0]
    for kind in ("answer", "command", "snippet", "text to read", "whole file"):
        assert kind in fits
    assert "A question needs no file" in words


async def test_the_agent_that_runs_the_turn_is_told_its_own_limit(tmp_path: Path) -> None:
    """Between the part that chats share and the chat's own folder, once, for each model."""
    config = _with(_config(), "worker", max_output_tokens=32_768)
    session, calls, _ = await _chat(
        tmp_path,
        {"test-brain": [_write()], "test-worker": [_SAID, _MET]},
        configs=(config,),
        lead_turns=1,
    )
    assert {model for model, _ in calls} == {"test-brain", "test-worker"}
    folder = scratch.prompt_line(session.scratch_path)
    for model, system in calls:
        limit = _CAP if model == "test-brain" else 32_768
        assert system.startswith(BASE_SYSTEM_PROMPT)
        assert f"\n\n{reply_room_words(limit)}\n\n{folder}" in system
        assert system.count(_OPENING) == 1


# ── The same bytes ───────────────────────────────────────────────────────


async def test_a_learned_limit_does_not_change_the_words(tmp_path: Path) -> None:
    """A learned limit shrinks as the prompt grows (TD-5461), so naming it would change the
    first message in call after call."""
    script = [_thinks_to_cap(), _write(), _write("two.html"), _SAID, _MET, _SAID]
    session, calls, mock = await _chat(
        tmp_path, {"test-brain": script}, messages=("Build it.", "Thanks.")
    )
    assert list(session.reply_limits.learned.values()) == [_RAISED]
    caps = [call.max_tokens for call in mock.calls if call.model == "test-brain"]
    assert caps == [_CAP, *[_RAISED] * 5]
    assert len({system for _, system in calls[:5]}) == 1
    # The next turn has its files in the workspace map; the words are as they were.
    for _, system in calls:
        assert system.count(reply_room_words(_CAP)) == system.count(_OPENING) == 1


@pytest.mark.goal_gate
async def test_a_request_that_offers_only_the_list_has_the_same_words(tmp_path: Path) -> None:
    script = [_write() for _ in range(4)]
    message = "Write page.html with a header, a menu and a footer, and check it in a browser."
    _, calls, mock = await _chat(tmp_path, {"test-brain": script}, messages=(message,))
    assert "list" in _offered(mock)
    assert len({system for _, system in calls}) == 1
    assert _OPENING in calls[0][1]


async def test_another_setting_changes_the_number_and_nothing_else(tmp_path: Path) -> None:
    larger = _with(_config(), max_output_tokens=16_384)
    _, calls, _ = await _chat(
        tmp_path,
        {"test-brain": [_SAID, _SAID, _SAID]},
        messages=("One.", "Two.", "Three."),
        configs=(_config(), _config(), larger),
    )
    first, second, third = (system for _, system in calls)
    assert first == second
    assert reply_room_words(_CAP) in first
    assert third == first.replace(reply_room_words(_CAP), reply_room_words(16_384))


async def test_a_skill_that_joins_mid_turn_leaves_the_words_in(tmp_path: Path) -> None:
    """The system message is put together anew when a message sent mid-turn names a skill."""
    skill = tmp_path / ".tst" / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\ndescription: Review a page\n---\nREVIEW-SKILL-BODY\n")
    session = Session(str(tmp_path))
    mock = MockProvider(sequences={"test-brain": [_write(), _SAID, _MET]}, default=_MET)
    registry, dispatcher = _fs_dispatcher(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()

    async def held(**_: object) -> str:
        started.set()
        await release.wait()
        return "written"

    dispatcher.register_handler("fs_write", held)
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, _config(), registry, dispatcher
    )
    try:
        await session.add_user_message("Build the page.")
        await asyncio.wait_for(started.wait(), 5)
        await session.add_user_message("/review the page", steer=True)
        release.set()
        await wait_for_turn(session, 1, 20.0)
    finally:
        await runner.cancel()
    systems = [
        content_as_text(call.messages[0].content)
        for call in mock.calls
        if call.model == "test-brain"
    ]
    skilled = ["REVIEW-SKILL-BODY" in system for system in systems]
    assert skilled[0] is False and all(skilled[1:]) and len(skilled) > 1
    assert all(system.count(reply_room_words(_CAP)) == 1 for system in systems)


async def test_a_backup_is_told_its_own_limit_from_its_first_call(tmp_path: Path) -> None:
    own = _config().tier("brain")
    small = own.model_copy(
        update={
            "slug": "test-backup",
            "base_url": "http://backup.local/v1",
            "max_output_tokens": 2_048,
        }
    )
    config = _with(_config(retries=0), fallbacks=[TierConfig.model_validate(small)])
    down = Script(kind="error", error_code="server_error", status_code=503, content="down")
    _, calls, _ = await _chat(
        tmp_path,
        {"test-brain": [down, _SAID], "test-backup": [_write(), _SAID, _MET]},
        messages=("Build it.", "Thanks."),
        configs=(config, config),
    )
    assert [model for model, _ in calls] == ["test-brain", *["test-backup"] * 3, "test-brain"]
    own_words, small_words = reply_room_words(_CAP), reply_room_words(2_048)
    systems = [system for _, system in calls]
    assert own_words in systems[0] and own_words in systems[4]
    # Only the number: the memory, the map and the rest are those of the turn.
    assert systems[1:4] == [systems[0].replace(own_words, small_words)] * 3


# ── Nobody is told what is not so ────────────────────────────────────────


async def test_a_helper_is_not_told(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    for kind in ("research", "worker"):
        parent = Session(str(ws))
        mock = MockProvider(
            sequences={
                "test-worker": [
                    Script(kind="text", content="Three bugs. The", finish_reason="length"),
                    Script(kind="text", content="first is in the parser."),
                    Script(kind="text", content="Goal: met"),
                ]
            }
        )
        config = _config()
        parent.cost_tracker = CostTracker(config)
        parent.delegate_runtime = DelegateRuntime(
            provider_factory=_zero_arg_factory(mock),
            config=config,
            dispatcher=_parent_dispatcher(ws),
            assembler=PromptAssembler(ws, scratch_id="chat-1"),
            session_start=time.time(),
            iterations=0,
        )
        await run_worker_child(parent=parent, task="Review the parser", kind=kind)
        first, second, *_ = mock.calls
        assert "Scratch folder" in content_as_text(first.messages[0].content)
        assert _OPENING not in content_as_text(first.messages[0].content)
        assert "a file in the project" not in content_as_text(second.messages[-1].content)


async def test_an_agent_with_no_tool_for_files_is_not_told(tmp_path: Path) -> None:
    session, dispatcher = make_echo_session(tmp_path, BoundaryConfig())
    mock = MockProvider(sequences={"test-brain": [_SAID]}, default=_MET)
    runner = await start_loop(session, TierRouter(lead_turns=80), mock, _config(), None, dispatcher)
    try:
        await session.add_user_message("Hello.")
        await wait_for_turn(session, 1)
    finally:
        await runner.cancel()
    assert _OPENING not in content_as_text(mock.calls[0].messages[0].content)


# ── What a cut reply is told agrees with it ──────────────────────────────


@pytest.mark.parametrize("plan", [False, True], ids=["at work", "planning"])
async def test_a_cut_reply_is_told_where_the_rest_goes(tmp_path: Path, plan: bool) -> None:
    cut = Script(kind="stream", content="<!doctype html>", finish_reason="length")
    session, _, _ = await _chat(tmp_path, {"test-brain": [cut, _SAID, _MET]}, plan=plan)
    notes = [str(m.content) for m in session.conversation if m.role == "user" and m.check]
    assert "go on from where it stopped" in notes[0]
    # Plan mode refuses a write, so nobody is sent to make one.
    assert ("save the whole of it as a file in the project instead" in notes[0]) is not plan


def test_a_cut_call_is_told_how_a_long_file_is_written() -> None:
    """The standing words say "in several calls"; this note says with which."""
    assert "fs_write a skeleton, then fs_edit" in cut_call_note(_CAP)
