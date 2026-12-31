"""Always allow this tool: one yes for an MCP or plugin tool, whatever it is given (TD-5586).

"Always allow" saves the narrowest rule there is, this tool with exactly
this input. A tool from outside is never given the same input twice (a
title, a text), so its rule answered only the call it was made from and
the card came back every time.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import eventually
from tests.test_always_allow_stricter import _card, _daemon, _rule
from tests.test_approval_flow import _open_workspace, _park, _recv_until
from tstd.autonomy.classifier import DecisionClass
from tstd.policy import (
    PolicyConfig,
    load_policy,
    propose_allow_tool,
    propose_always_allow,
    resolve,
    save_policy,
)
from tstd.protocol import ApprovalWorker
from tstd.tools import Tool

B, C = DecisionClass.B, DecisionClass.C
ADD_NOTE = Tool(name="mcp__notes__add", provenance="mcp:notes")
SHELL = Tool(name="shell")
FIRST, SECOND = {"title": "Monday", "text": "milk"}, {"title": "Tuesday", "text": "bread"}
WHOLE = _rule("mcp__notes__add", "**", "auto")


# ── The rule ───────────────────────────────────────────────────────────


def test_the_narrow_rule_answers_only_its_own_call_the_whole_one_every_call(
    tmp_path: Path,
) -> None:
    narrow = propose_always_allow(ADD_NOTE, FIRST, B, tmp_path)
    whole = propose_allow_tool(PolicyConfig(), ADD_NOTE, FIRST, B, tmp_path)
    assert narrow is not None and whole == WHOLE
    for rule, second in ((narrow, "ask"), (whole, "auto")):
        config = PolicyConfig(rules=[rule])
        assert resolve(config, ADD_NOTE, FIRST, B, tmp_path) == "auto"
        assert resolve(config, ADD_NOTE, SECOND, B, tmp_path) == second
    # That tool, not its server's others, and not one that starts alike.
    config = PolicyConfig(rules=[WHOLE])
    for name in ("mcp__notes__delete", "mcp__notes__add_all"):
        other = Tool(name=name, provenance="mcp:notes")
        assert resolve(config, other, FIRST, B, tmp_path) == "ask"


@pytest.mark.parametrize(
    ("tool", "cls"), [(SHELL, B), (Tool(name="fs_write", path_fields=("path",)), B), (ADD_NOTE, C)]
)
def test_not_for_the_apps_own_tools_and_not_for_class_c(
    tool: Tool, cls: DecisionClass, tmp_path: Path
) -> None:
    arguments = {"command": "ls", "path": "a.txt"}
    assert propose_allow_tool(PolicyConfig(), tool, arguments, cls, tmp_path) is None


@pytest.mark.parametrize(
    "guard",
    [
        ("mcp__notes__add", "**", "ask"),
        ("mcp__notes__*", "**", "ask"),
        ("mcp__notes__add", "**", "never"),
        ("mcp__*", "**", "never"),
    ],
)
def test_not_where_a_rule_of_the_person_would_win(
    guard: tuple[str, str, str], tmp_path: Path
) -> None:
    config = PolicyConfig(rules=[_rule(*guard)])
    assert propose_allow_tool(config, ADD_NOTE, FIRST, B, tmp_path) is None
    assert config.rules == [_rule(*guard)], "asking what the rule would do saves nothing"


def test_a_never_rule_for_one_input_still_wins_over_the_whole_tool(tmp_path: Path) -> None:
    config = PolicyConfig(rules=[WHOLE, _rule("mcp__notes__add", "*secret*", "never")])
    assert resolve(config, ADD_NOTE, FIRST, B, tmp_path) == "auto"
    assert resolve(config, ADD_NOTE, {"title": "secret"}, B, tmp_path) == "never"


# ── Over the wire ──────────────────────────────────────────────────────


async def _send(ws: Any, session_id: str, kind: str = "always_allow_tool") -> None:
    await ws.send(json.dumps({"type": kind, "session_id": session_id, "tool_call_id": "tc-1"}))


async def test_the_card_offers_it_and_one_yes_saves_it(tmp_path: Path) -> None:
    other = _rule("shell", "git push*", "never")
    async with _daemon(tmp_path) as daemon:
        ws, session = await _open_workspace(daemon, tmp_path)
        parked = await _park(session, "tc-1", ADD_NOTE, FIRST, B)
        card = _card(session)
        assert card.proposed_allow_tool is not None
        assert (card.proposed_allow_tool.tool, card.proposed_allow_tool.args) == (
            "mcp__notes__add",
            "**",
        )
        # The narrow one is offered as before.
        assert card.proposed_always_allow is not None and card.proposed_always_allow.args != "**"
        save_policy(tmp_path, PolicyConfig(rules=[other]))  # by hand, while the card waits
        await _send(ws, session.id)
        assert (await asyncio.wait_for(parked, 5)).approved
        assert load_policy(tmp_path).rules == [other, WHOLE]
        assert session.policy.rules == [other, WHOLE]
        await ws.close()


async def test_the_narrow_request_still_saves_the_narrow_rule(tmp_path: Path) -> None:
    async with _daemon(tmp_path) as daemon:
        ws, session = await _open_workspace(daemon, tmp_path)
        parked = await _park(session, "tc-1", ADD_NOTE, FIRST, B)
        await _send(ws, session.id, "always_allow")
        assert (await asyncio.wait_for(parked, 5)).approved
        [rule] = load_policy(tmp_path).rules
        assert rule.args not in ("*", "**")
        await ws.close()


async def test_a_command_is_not_offered_it_and_the_request_changes_nothing(
    tmp_path: Path,
) -> None:
    async with _daemon(tmp_path) as daemon:
        ws, session = await _open_workspace(daemon, tmp_path)
        parked = await _park(session, "tc-1", SHELL, {"command": "ls"}, B)
        assert _card(session).proposed_allow_tool is None
        await _send(ws, session.id)
        told = await _recv_until(ws, "error")
        assert told["code"] == "not_always_allowable" and "MCP server" in told["message"]
        assert load_policy(tmp_path).rules == [] and not parked.done()
        session.resolve_approval("tc-1", False)
        await parked
        await ws.close()


async def test_a_helpers_card_does_not_offer_it(tmp_path: Path) -> None:
    async with _daemon(tmp_path) as daemon:
        ws, session = await _open_workspace(daemon, tmp_path)
        waiting = asyncio.create_task(
            session.request_approval(
                "tc-1",
                ADD_NOTE,
                FIRST,
                B,
                "Add a note",
                "asks",
                worker=ApprovalWorker(id="w1", parent_call_id="p1", via="delegate", kind="worker"),
            )
        )
        await eventually(lambda: session.state == "awaiting_approval")
        assert _card(session).proposed_allow_tool is None
        await _send(ws, session.id)
        assert (await _recv_until(ws, "error"))["message"].startswith("Approved once.")
        assert (await asyncio.wait_for(waiting, 5)).approved
        assert load_policy(tmp_path).rules == []
        await ws.close()


async def test_a_config_that_is_not_trusted_is_not_written(tmp_path: Path) -> None:
    config = tmp_path / ".tst" / "config.yaml"
    config.parent.mkdir()
    loose = "policy:\n  rules:\n    - {tool: shell, args: '**', effect: auto}\n"
    config.write_text(loose, encoding="utf-8")
    async with _daemon(tmp_path) as daemon:
        ws, session = await _open_workspace(daemon, tmp_path)
        parked = await _park(session, "tc-1", ADD_NOTE, FIRST, B)
        assert _card(session).proposed_allow_tool is None
        await _send(ws, session.id)
        assert (await _recv_until(ws, "error"))["code"] == "workspace_config_untrusted"
        assert (await asyncio.wait_for(parked, 5)).approved
        assert config.read_text(encoding="utf-8") == loose
        await ws.close()
