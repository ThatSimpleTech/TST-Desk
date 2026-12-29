"""TD-5483: a core tool set in every request, the rest loaded on demand.

With ``tools.core_set`` on (the default) a request carries the core
builtins, the browser tools while the browser is there, and
``tool_search``, whose description names every other tool with a
one-line summary. A tool the model loads, or one plan mode, Ultracode or
an ``@worker`` message asks for, joins the end of the list and stays for
the session. Off sends every tool, as before.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

import tstd.cu_gate as cu_gate
from tests.machine_helpers import eventually
from tests.test_artifacts import _open, _shutdown
from tests.test_two_daemons import _Steps
from tstd.config import (
    GithubConnectorConfig,
    McpToolSearchConfig,
    ModelConfig,
    TierConfig,
    load_config,
)
from tstd.connectors.github_classify import GITHUB_TOOLS
from tstd.context.tokens import HeuristicTokenCounter
from tstd.daemon import Daemon
from tstd.loop import _cu_offered
from tstd.mcp.deferral import (
    CORE_TOOLS,
    SMALL_WINDOW,
    SUMMARY_CHARS,
    McpToolDeferral,
    core_tools,
    flow_tools,
)
from tstd.mock import Script
from tstd.protocol import TurnComplete
from tstd.provider import ChatMessage, FunctionCall, ToolCall, ToolDefinition
from tstd.session import Session
from tstd.tools import create_registry
from tstd.tools.registry import ToolRegistry
from tstd.tools.tool_search import TOOL_SEARCH_DESCRIPTION, TOOL_SEARCH_NAME, tool_search

pytestmark = pytest.mark.core_tools

TIER = TierConfig(
    slug="m",
    base_url="http://127.0.0.1:9/v1",
    input_price=0,
    output_price=0,
    cache_read_price=0,
    context_window=200_000,
    max_output_tokens=100,
)


def _names(defs: list[ToolDefinition] | None) -> list[str]:
    return [d.function.name for d in defs or () if d.function is not None]


def _search_text(defs: list[ToolDefinition] | None) -> str:
    found = [d for d in defs or () if d.function and d.function.name == TOOL_SEARCH_NAME]
    assert found and found[0].function is not None
    return found[0].function.description


@dataclass
class Offer:
    registry: ToolRegistry
    deferral: McpToolDeferral
    session: Session
    said: list[ChatMessage] = field(
        default_factory=lambda: [ChatMessage(role="user", content="hi")]
    )

    def __call__(
        self,
        wanted: list[str] | None = None,
        tier: TierConfig = TIER,
        keep: Callable[[str], bool] = lambda _name: True,
    ) -> list[ToolDefinition] | None:
        defs = [d for d in self.registry.to_provider_definitions() if keep(_names([d])[0])]
        return self.deferral.offer(
            defs,
            session=self.session,
            tier="brain",
            tier_cfg=tier,
            counter=HeuristicTokenCounter(),
            messages=self.said,
            wanted=wanted or [],
        )


def _offer(core_set: bool = True) -> Offer:
    registry = create_registry()
    deferral = McpToolDeferral(registry, McpToolSearchConfig(), core_set=core_set)
    return Offer(registry, deferral, Session("/tmp/ws"))


# ── The setting ─────────────────────────────────────────────────────────


def test_the_core_set_is_on_by_default_even_with_tiers_written_out(tmp_path: Path) -> None:
    assert ModelConfig().tools.core_set is True
    # A config written before the setting: its tier spells out an empty
    # deferred_tools, and there is no tools section.
    path = tmp_path / "config.yaml"
    tier = {
        "slug": "m",
        "base_url": "http://127.0.0.1:9/v1",
        "input_price": 0,
        "output_price": 0,
        "cache_read_price": 0,
        "context_window": 8192,
        "max_output_tokens": 100,
        "deferred_tools": [],
    }
    preset = {"brain": tier, "worker": tier, "validator": tier}
    path.write_text(json.dumps({"presets": {"p": preset}, "active_preset": "p"}))
    assert load_config(path).tools.core_set is True
    path.write_text(json.dumps({"presets": {"p": preset}, "tools": {"core_set": False}}))
    assert load_config(path).tools.core_set is False


# ── What one call sends ─────────────────────────────────────────────────


def _browser_names(registry: ToolRegistry) -> list[str]:
    return sorted(t.name for t in registry.list_tools() if t.name.startswith("browser_"))


def test_a_request_carries_the_core_set_and_names_the_rest() -> None:
    offer = _offer()
    defs = offer()
    browser = _browser_names(offer.registry)
    assert len(browser) == 9
    assert set(_names(defs)) == CORE_TOOLS | {TOOL_SEARCH_NAME} | set(browser)
    # The browser is there: its tools follow the core set, none waits.
    assert _names(defs)[-9:] == browser
    text = _search_text(defs)
    assert "browser_" not in text
    assert text.startswith("Load tools that are not in your tool list yet.")
    # Every other tool is named with the first sentence of its description.
    assert "- session_search: Search what was said in earlier sessions" in text
    assert "- github_merge: Merge a pull request.\n" in text
    # "e.g." does not end the sentence; a long one is cut with an ellipsis.
    assert "- desktop_press_keys: Press a key or keyboard shortcut chord" in text
    assert "e.g. 'ctrl+s'" in text
    for line in text.splitlines():
        if line.startswith("- "):
            assert len(line.split(": ", 1)[1]) <= SUMMARY_CHARS, line
    every = {t.name for t in offer.registry.list_tools()} - CORE_TOOLS - {TOOL_SEARCH_NAME}
    every -= set(browser)
    # Of no use yet, and not named: no plan mode, no skill (TD-5595).
    assert "exit_plan_mode" not in text and "load_skill" not in text
    every -= {"exit_plan_mode", "load_skill"}
    assert set(offer.session.deferred_builtin_tools) == every
    assert all(f"- {name}: " in text for name in every)


def test_the_tool_that_hands_over_files_is_there_from_the_start() -> None:
    """TD-5588: looked up at the end of the work, it changed the start of the request, and
    the provider read the whole chat again. A small window has no room for it."""
    offer = _offer()
    roomy = offer()
    assert "send_file" in _names(roomy) and "- send_file: " not in _search_text(roomy)
    for window, there in ((SMALL_WINDOW, False), (SMALL_WINDOW + 1, True)):
        defs = offer(tier=TIER.model_copy(update={"context_window": window}))
        assert ("send_file" in _names(defs)) is there
        assert ("send_file" in _search_text(defs)) is not there
        assert core_tools(window) - {"send_file"} <= set(_names(defs))


def test_a_file_handed_over_leaves_the_tool_list_as_it_was() -> None:
    offer = _offer()
    before = offer()
    called = ChatMessage(
        role="assistant",
        tool_calls=[ToolCall(id="c1", function=FunctionCall(name="send_file", arguments="{}"))],
    )
    offer.said.append(called)
    assert offer() == before


def test_off_sends_every_tool_as_before() -> None:
    offer = _offer(core_set=False)
    defs = offer()
    every = [n for n in _names(offer.registry.to_provider_definitions()) if n != TOOL_SEARCH_NAME]
    assert _names(defs) == every
    assert offer.session.deferred_builtin_tools == []
    # With a tier pattern deferring something, the rest keep today's order.
    patterned = offer(tier=TIER.model_copy(update={"deferred_tools": ["github_*"]}))
    kept = [n for n in every if not n.startswith("github_")]
    assert [n for n in _names(patterned) if n != TOOL_SEARCH_NAME] == kept


def test_a_tier_pattern_still_defers_a_core_tool() -> None:
    tier = TIER.model_copy(update={"deferred_tools": ["web_*"]})
    defs = _offer()(tier=tier)
    assert "web_search" not in _names(defs) and "fs_read" in _names(defs)
    assert "- web_search: Search the public web." in _search_text(defs)


async def test_tool_search_loads_a_deferred_builtin_at_the_end() -> None:
    offer = _offer()
    before = offer()
    out = await tool_search(
        registry=offer.registry, session=offer.session, query="select:session_search"
    )
    assert "Loaded 1 tool(s)" in out
    after = offer()
    assert after is not None and before is not None
    assert _names(after)[-1] == "session_search"
    # Loading appends: every earlier definition is the same, in the same order.
    assert after[:-1] == before
    # A later call still has it.
    assert _names(offer())[-1] == "session_search"


async def test_keywords_find_a_deferred_builtin() -> None:
    offer = _offer()
    offer()
    out = await tool_search(
        registry=offer.registry, session=offer.session, query="earlier sessions said"
    )
    assert "session_search" in out.splitlines()[1]


async def test_tool_search_words_cover_more_than_mcp() -> None:
    assert "MCP" not in TOOL_SEARCH_DESCRIPTION
    offer = _offer()
    offer()
    out = await tool_search(registry=offer.registry, session=offer.session, query="zebra")
    assert out.startswith("No tool matched 'zebra'.")
    none = await tool_search(registry=offer.registry, session=Session("/tmp/ws"), query="issue")
    assert none == "There are no tools waiting to be loaded."


def test_the_browser_is_core_while_there_and_joins_the_end_when_it_comes() -> None:
    offer = _offer()
    browser = _browser_names(offer.registry)

    def call(there: bool) -> list[ToolDefinition] | None:
        return offer.deferral.offer(
            _cu_offered(offer.registry.to_provider_definitions(), browser=None if there else ()),
            session=offer.session,
            tier="brain",
            tier_cfg=TIER,
            counter=HeuristicTokenCounter(),
            messages=[],
        )

    cu_gate.bind(lambda: "off")
    # No browser (tst run, no window): none of its tools, none named.
    start = call(False)
    assert not any(n.startswith("browser_") for n in _names(start))
    assert "browser_" not in _search_text(start)
    offer.session.loaded_mcp_tools.append("session_search")
    before = call(False)
    assert before is not None and _names(before)[-1] == "session_search"
    # The browser comes mid-session: its tools go after everything already sent.
    came = call(True)
    assert came is not None and came[: len(before)] == before
    assert _names(came)[len(before) :] == browser
    assert "browser_" not in _search_text(came)
    # It goes, and comes back: at the end again, after a tool loaded meanwhile.
    gone = call(False)
    assert gone is not None and _names(gone) == _names(before)
    offer.session.loaded_mcp_tools.append("consult")
    back = call(True)
    assert back is not None
    assert _names(back) == [*_names(before), "consult", *browser]


def test_a_tier_pattern_still_defers_the_browser() -> None:
    tier = TIER.model_copy(update={"deferred_tools": ["browser_*"]})
    defs = _offer()(tier=tier)
    assert not any(n.startswith("browser_") for n in _names(defs))
    assert "- browser_read: Read the page as text" in _search_text(defs)


# ── The loop's own flows ────────────────────────────────────────────────


def test_plan_mode_loads_exit_plan_mode_and_it_stays() -> None:
    offer = _offer()
    assert "exit_plan_mode" not in _names(offer())
    before = offer()
    planning = flow_tools(plan_mode=True, ultracode=False, workers_named=False)
    planned = offer(planning)
    assert planned is not None and _names(planned)[-1] == "exit_plan_mode"
    # All before it is as it was, the names in tool_search too (TD-5595).
    assert planned[:-1] == before
    # Plan mode over: still sent, so the list never shrinks mid-session.
    assert _names(offer())[-1] == "exit_plan_mode"


def test_a_skill_that_comes_brings_load_skill_to_the_end() -> None:
    """TD-5595: without a skill there is nothing it could load."""
    offer = _offer()
    before = offer()
    assert "load_skill" not in _names(before)
    there = flow_tools(plan_mode=False, ultracode=False, workers_named=False, skills=True)
    assert there == ["load_skill"]
    after = offer(there)
    assert after is not None and _names(after)[-1] == "load_skill"
    assert after[:-1] == before
    # The last skill is gone: still sent.
    assert offer() == after


def test_a_plan_called_for_before_a_restart_keeps_its_tool() -> None:
    offer = _offer()
    call = ToolCall(id="c1", function=FunctionCall(name="exit_plan_mode", arguments="{}"))
    offer.said.append(ChatMessage(role="assistant", tool_calls=[call]))
    assert _names(offer())[-1] == "exit_plan_mode"


def test_ultracode_and_a_named_worker_load_workflow_and_delegate() -> None:
    offer = _offer()
    ultra = flow_tools(plan_mode=False, ultracode=True, workers_named=False)
    assert _names(offer(ultra))[-4:] == ["workflow", "delegate", "delegate_output", "delegate_stop"]
    named = flow_tools(plan_mode=False, ultracode=False, workers_named=True)
    assert named == ["delegate", "delegate_output", "delegate_stop"]
    fresh = _offer()
    assert _names(fresh(named))[-3:] == named


def test_a_flow_never_adds_a_tool_the_call_does_not_offer() -> None:
    # A delegate child is never offered delegate or workflow (TD-5195).
    offer = _offer()
    child = {"delegate", "workflow", "delegate_output", "delegate_stop"}
    wanted = flow_tools(plan_mode=True, ultracode=True, workers_named=True)
    names = _names(offer(wanted, keep=lambda n: n not in child))
    assert not child & set(names) and names[-1] == "exit_plan_mode"
    assert "delegate" not in _search_text(offer(keep=lambda n: n not in child))


async def test_computer_use_tools_wait_until_asked_and_the_switch_still_hides_them() -> None:
    offer = _offer()

    def desktop() -> list[ToolDefinition] | None:
        return offer.deferral.offer(
            _cu_offered(offer.registry.to_provider_definitions()),
            session=offer.session,
            tier="brain",
            tier_cfg=TIER,
            counter=HeuristicTokenCounter(),
            messages=[],
        )

    cu_gate.bind(lambda: None)
    defs = desktop()
    assert not any(n.startswith("desktop_") for n in _names(defs))
    assert "- desktop_screenshot: Capture the desktop" in _search_text(defs)
    await tool_search(
        registry=offer.registry,
        session=offer.session,
        query="select:desktop_screenshot,desktop_click,desktop_type",
    )
    assert _names(desktop())[-3:] == ["desktop_screenshot", "desktop_click", "desktop_type"]
    # Computer use switched off: loaded or not, they are neither sent nor named.
    cu_gate.bind(lambda: "off")
    closed = desktop()
    assert not any(n.startswith("desktop_") for n in _names(closed))
    assert "desktop_" not in _search_text(closed)


# ── A real turn ─────────────────────────────────────────────────────────


@dataclass
class Run:
    daemon: Daemon
    provider: _Steps
    sid: str

    def tools(self, call: int) -> list[str]:
        return _names(self.provider.calls[call].tools)

    async def send(self, frame: dict[str, Any]) -> None:
        await self.daemon._handle_message(json.dumps({"session_id": self.sid, **frame}), None)

    async def turn(self, content: str) -> None:
        done = len(self._complete())
        await self.send({"type": "user_message", "content": content})
        await eventually(lambda: len(self._complete()) > done, within=20)

    def _complete(self) -> list[Any]:
        session = self.daemon.session_registry.get(self.sid)
        assert session is not None
        return [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]


@pytest.fixture
async def make_run(tmp_path: Path) -> AsyncIterator[Any]:
    runs: list[Run] = []

    async def make(steps: list[Script], core_set: bool = True) -> Run:
        provider = _Steps(steps)
        daemon = Daemon(data_dir=tmp_path / f"data{len(runs)}", provider=provider)
        daemon.config.tools.core_set = core_set
        ws = tmp_path / f"ws{len(runs)}"
        ws.mkdir()
        run = Run(daemon, provider, await _open(daemon, ws))
        runs.append(run)
        return run

    yield make
    for run in runs:
        await _shutdown(run.daemon, run.sid)


def _call(tool: str, **arguments: Any) -> Script:
    return Script(kind="tool_call", tool_name=tool, tool_arguments=json.dumps(arguments))


async def test_with_the_app_the_browser_comes_mid_session_at_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tstd.browser.panel as panel
    from tests.browser_host import FakeHost, ok, short_socket_path
    from tests.test_browser_panel_tools import _panel_dispatcher
    from tests.test_loop import make_config, mock_factory, wait_for_turn
    from tstd.loop import agent_loop
    from tstd.mock import MockProvider
    from tstd.router import TierRouter
    from tstd.session import SessionRunner

    # Each turn asks again whether the app answers.
    monkeypatch.setattr(panel, "AVAILABLE_TTL_S", 0.0)
    path, cleanup = short_socket_path(tmp_path)
    dispatcher = _panel_dispatcher(tmp_path, path)
    mock = MockProvider(default=Script(kind="stream", content="done"))
    session = Session(str(tmp_path))
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(),
            mock_factory(mock),
            make_config(),
            tool_registry=dispatcher.registry,
            tool_dispatcher=dispatcher,
        ),
    )
    host = FakeHost(path, lambda r: ok(platform="macos", tabs=[]))
    await runner.start()
    try:
        await session.add_user_message("no window yet")
        await wait_for_turn(session, 1, 10.0)
        await host.start()
        await session.add_user_message("look something up")
        await wait_for_turn(session, 2, 10.0)
    finally:
        await runner.cancel()
        await host.stop()
        if cleanup is not None:
            shutil.rmtree(cleanup, ignore_errors=True)
    # Side calls (the classifier, memory) carry no tools; the turns' calls do.
    first, second = (_names(call.tools) for call in mock.calls if call.tools)
    assert set(first) == CORE_TOOLS | {TOOL_SEARCH_NAME}
    # The panel alone: browser_check needs a Chrome (TD-5591).
    browser = [n for n in _browser_names(dispatcher.registry) if n != "browser_check"]
    assert second == [*first, *browser]


async def test_a_turn_sends_the_core_set_and_a_loaded_tool_joins_the_end(make_run: Any) -> None:
    run: Run = await make_run(
        [
            _call(TOOL_SEARCH_NAME, query="select:session_search"),
            Script(kind="stream", content="Done."),
            Script(kind="stream", content="Again."),
        ]
    )
    await run.turn("find what we said")
    first = run.tools(0)
    assert set(first) == CORE_TOOLS | {TOOL_SEARCH_NAME}
    assert run.tools(1) == [*first, "session_search"]
    # The next message's request keeps it, in the same place.
    await run.turn("and again")
    assert run.tools(-1) == [*first, "session_search"]


async def test_with_the_setting_off_a_turn_sends_every_tool(make_run: Any) -> None:
    run: Run = await make_run([Script(kind="stream", content="Done.")], core_set=False)
    await run.turn("hello")
    names = run.tools(0)
    assert {"send_file", "session_search", "delegate", "exit_plan_mode"} <= set(names)
    assert TOOL_SEARCH_NAME not in names


async def test_a_planning_turn_is_sent_exit_plan_mode(make_run: Any) -> None:
    run: Run = await make_run([Script(kind="stream", content="Planned.")])
    await run.send({"type": "set_plan", "on": True})
    await run.turn("plan a greeting")
    assert run.tools(0)[-1] == "exit_plan_mode"


async def test_a_chat_is_sent_load_skill_when_there_is_a_skill(make_run: Any) -> None:
    run: Run = await make_run(
        [Script(kind="stream", content="Hello."), Script(kind="stream", content="Done.")]
    )
    await run.turn("hello")
    session = run.daemon.session_registry.get(run.sid)
    assert session is not None
    skill = Path(session.workspace_path) / ".tst" / "skills" / "greet"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: greet\ndescription: Say hello\n---\nWave.", encoding="utf-8"
    )
    await run.turn("greet me")
    assert "load_skill" not in run.tools(0)
    assert run.tools(-1) == [*run.tools(0), "load_skill"]


async def test_an_ultracode_turn_is_sent_workflow_and_delegate(make_run: Any) -> None:
    run: Run = await make_run([Script(kind="stream", content="Done.")])
    await run.send({"type": "set_ultracode", "on": True})
    await run.turn("build it")
    assert run.tools(0)[-4:] == ["workflow", "delegate", "delegate_output", "delegate_stop"]


async def test_naming_a_worker_sends_delegate(make_run: Any) -> None:
    agents = Path.home() / ".tstdesk" / "agents"
    agents.mkdir(parents=True)
    (agents / "helper.md").write_text("---\ndescription: helps\n---\nHelp.", encoding="utf-8")
    run: Run = await make_run([Script(kind="stream", content="Done.")])
    await run.turn("@helper look at this")
    assert run.tools(0)[-3:] == ["delegate", "delegate_output", "delegate_stop"]


async def test_the_github_tools_come_with_a_sign_in(
    make_run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    run: Run = await make_run(
        [
            Script(kind="stream", content="Hello."),
            _call("fs_list", path="."),
            Script(kind="stream", content="Done."),
        ],
        core_set=False,
    )

    # Somebody signs in while the second turn's first call runs.
    async def stored() -> bool:
        return len(run.provider.calls) >= 2

    monkeypatch.setattr("tstd.keychain.github_oauth_is_stored", stored)
    run.daemon.config.connectors.github = GithubConnectorConfig(
        client_id="Iv1.test", api_host="api.github.test", web_host="github.test"
    )
    await run.turn("hello")
    await run.turn("list the files")
    assert not GITHUB_TOOLS & {*run.tools(0), *run.tools(1)}
    assert set(run.tools(2)) >= GITHUB_TOOLS


async def test_the_github_tools_stay_away_while_github_is_not_set_up(
    make_run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stored() -> bool:
        raise AssertionError("the key store was asked")

    monkeypatch.setattr("tstd.keychain.github_oauth_is_stored", stored)
    run: Run = await make_run(
        [
            _call(TOOL_SEARCH_NAME, query="select:github_merge"),
            Script(kind="stream", content="Not there."),
        ]
    )
    await run.turn("merge it")
    assert "github_" not in _search_text(run.provider.calls[0].tools)
    assert "github_merge" not in run.tools(1)
