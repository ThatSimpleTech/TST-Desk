"""The small checks carry instructions of their own (TD-5514).

A server can run a request that has no system message through an assistant
of its own, with that assistant's instructions and tools. The one-word
worker checks and the drift check of an unattended run went out as a bare
question, so there they were answered by that assistant. Both now start
with a system message. The question itself, the cap, the temperature and
the tier's extras are what they were.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_cap_enforcement import make_echo_session
from tests.test_dispatch import start_loop as start_dispatch_loop
from tests.test_loop import wait_for_turn
from tests.test_verdict_extra_body import _config, _run_dod
from tstd.autonomy.dod import dod_worker_prompt
from tstd.autonomy.judgment import CHECK_SYSTEM_PROMPT
from tstd.autonomy.runner import DOD_MET
from tstd.autonomy.supervisor import attach_drift_check, run_drift_check
from tstd.autonomy.worker import CLASSIFIER_INSTRUCTION
from tstd.boundary_config import BoundaryConfig
from tstd.cost import CostTracker
from tstd.mock import MockProvider, Script
from tstd.provider import ChatCompletionRequest, content_as_text
from tstd.router import TierRouter
from tstd.seen_checks import seen_checks
from tstd.session import Session

_CLEAN = '{"serves_objective": true, "class_a_drifted": false, "progress_real": true}'


def _question(call: ChatCompletionRequest) -> str:
    """The check's question, once its shape on the wire is as expected."""
    sent = call.to_dict()["messages"]
    assert [message["role"] for message in sent] == ["system", "user"]
    assert CHECK_SYSTEM_PROMPT.strip()
    assert sent[0]["content"] == CHECK_SYSTEM_PROMPT
    assert not call.tools
    return content_as_text(call.messages[1].content)


async def test_a_definition_of_done_check_carries_instructions(tmp_path: Path) -> None:
    session, mock = await _run_dod(tmp_path, _config(), Script(kind="text", content="GREEN"))
    assert session.autonomy_stop_reason == DOD_MET
    assert session.charter is not None

    checks = [call for call in mock.calls if call.model == "test-worker"]
    assert checks
    items = session.charter.definition_of_done
    seen = seen_checks(session)
    expected = {
        dod_worker_prompt(item, session.charter.objective, "Working", seen) for item in items
    }
    assert {_question(call) for call in checks} <= expected


async def test_a_classifier_check_carries_instructions(tmp_path: Path) -> None:
    session, dispatcher = make_echo_session(tmp_path, BoundaryConfig())
    mock = MockProvider(
        scripts={"test-worker": Script(kind="text", content="A")},
        sequences={
            "test-brain": [
                Script(kind="tool_call", tool_name="echo", tool_arguments='{"message": "hi"}'),
                Script(kind="stream", content="Done"),
            ]
        },
    )
    runner = await start_dispatch_loop(
        session, TierRouter(lead_turns=80), mock, _config(), None, dispatcher
    )
    try:
        await session.add_user_message("echo hi")
        await wait_for_turn(session, 1, 8.0)
    finally:
        await runner.cancel()

    checks = [call for call in mock.calls if call.model == "test-worker"]
    assert len(checks) == 1
    question = _question(checks[0])
    assert question.startswith(CLASSIFIER_INSTRUCTION)
    assert question.endswith("Class:")


async def test_a_drift_check_carries_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def _assembled(_session: Session) -> str:
        asked.append("is this run still on task?")
        return asked[-1]

    monkeypatch.setattr("tstd.autonomy.supervisor.assemble_check_prompt", _assembled)
    config = _config()
    validator = config.tier("validator")
    validator.extra_body = {"top_k": 20}
    mock = MockProvider(scripts={"test-validator": Script(kind="text", content=_CLEAN)})

    async def client_for(_tier: object) -> MockProvider:
        return mock

    session = Session(str(tmp_path))
    attach_drift_check(session, config=config, client_for=client_for, tracker=CostTracker(config))
    result = await run_drift_check(session)

    assert result.serves_objective is True
    assert result.drift_detected is False
    (call,) = mock.calls
    assert [_question(call)] == asked
    assert call.temperature == 0.0
    assert call.max_tokens == validator.max_output_tokens
    assert call.to_dict()["top_k"] == 20
