"""A model with a small window starts with little and finds the rest (TD-5595).

What the app says before the user's first word took four fifths of what a request to a
16,000 token model may hold. The tools it starts with, the names of the others and the map
of the project have to leave room for the work.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_core_tools import _names, _offer, _search_text
from tests.test_delegate import _parent_dispatcher
from tests.test_loop import mock_factory, wait_for_turn
from tests.test_size_recovery import _config
from tstd.compaction import budget_threshold, estimate_tokens
from tstd.config import TierConfig, load_config
from tstd.context import PromptAssembler
from tstd.context.manifest import WorkspaceManifest, manifest_config_for_window
from tstd.context.tokens import CHARS_PER_TOKEN, HeuristicTokenCounter
from tstd.loop import agent_loop
from tstd.mcp.deferral import CORE_TOOLS, NOT_YET, core_tools
from tstd.mock import MockProvider, Script
from tstd.model_setup import default_max_output
from tstd.provider import ChatMessage
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.shell_sandbox import SandboxSection
from tstd.small_window import (
    FOLDERS_WINDOW_PERCENT,
    PURPOSES,
    SMALL_CORE_TOOLS,
    SMALL_WINDOW,
)
from tstd.todo_loop import worded_for
from tstd.tools.registry import Tool
from tstd.tools.shell_offer import shell_offered

pytestmark = pytest.mark.core_tools

AREAS = ["billing", "invoices", "messages", "orders", "reports", "search", "settings", "stock"]


def _tier(window: int) -> TierConfig:
    return TierConfig(
        slug="m",
        base_url="http://127.0.0.1:9/v1",
        input_price=0,
        output_price=0,
        cache_read_price=0,
        context_window=window,
        max_output_tokens=default_max_output(window),
    )


@pytest.fixture(scope="module")
def large(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A git project of 3,000 files in 200 folders."""
    root = tmp_path_factory.mktemp("large")
    for area in AREAS:
        for part in range(25):
            folder = root / "src" / area / f"part_{part:02d}"
            folder.mkdir(parents=True)
            for number in range(15):
                (folder / f"{area}_{number:02d}.py").touch()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


# ── The first request ───────────────────────────────────────────────────


@pytest.mark.parametrize(("window", "most"), [(8_000, 90), (16_000, 50), (SMALL_WINDOW, 35)])
@pytest.mark.parametrize("closed_space", [False, True])
def test_the_first_request_leaves_room_for_the_work(
    large: Path, window: int, most: int, closed_space: bool
) -> None:
    """Where commands run in a closed-off space, the shell tool says so: a bit more (TD-5592)."""
    config, tier, offer = load_config(), _tier(window), _offer()
    prompt = PromptAssembler(large, manifest_config=manifest_config_for_window(window))
    chat = Session(str(large))
    chat.boundary_config.sandbox = SandboxSection(
        enabled=closed_space, auto_allow=True, network="allowlist"
    )
    offered = shell_offered(
        worded_for(offer(tier=tier), config.loop.enforcement, config.loop.review), chat
    )
    messages = [
        ChatMessage(role="system", content=prompt.assemble_sync("brain").text),
        ChatMessage(role="user", content="hi"),
    ]
    tokens, _ = estimate_tokens(messages, HeuristicTokenCounter(), offered)
    share = 100 * tokens / budget_threshold(tier)
    most += 4 * closed_space
    assert share < most, f"{tokens} tokens, {share:.0f} % of what a request may hold"


# ── The tools ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("window", [8_000, 16_000, SMALL_WINDOW])
def test_a_small_window_starts_with_the_main_tools(window: int) -> None:
    offer = _offer()
    defs = offer(tier=_tier(window))
    assert set(_names(defs)) == SMALL_CORE_TOOLS | {"tool_search"}
    # Each of the others can be found: its name stands once, with what it is for.
    text = _search_text(defs)
    every = {tool.name for tool in offer.registry.list_tools()}
    named = [
        name.strip()
        for line in text.splitlines()
        if line.startswith("- ")
        for name in line.partition(": ")[2].split(",")
    ]
    assert sorted(named) == sorted(every - SMALL_CORE_TOOLS - NOT_YET - {"tool_search"})
    assert set(offer.session.deferred_builtin_tools) == set(named)
    assert "- search the web, read a page as text: web_search, web_fetch" in text


def test_a_larger_window_starts_as_before() -> None:
    assert core_tools(SMALL_WINDOW + 1) == CORE_TOOLS
    text = _search_text(_offer()(tier=_tier(SMALL_WINDOW + 1)))
    assert "by what they are for" not in text and "- session_search: Search what" in text


def test_every_purpose_names_a_tool_there_is() -> None:
    every = {tool.name for tool in _offer().registry.list_tools()}
    for purpose, patterns in PURPOSES:
        for pattern in patterns:
            start = pattern.removesuffix("*")
            fits = [n for n in every if n == pattern or (start != pattern and n.startswith(start))]
            assert fits, f"{purpose}: {pattern}"


def test_a_tool_without_a_purpose_keeps_its_own_line() -> None:
    offer = _offer()
    offer.registry.register(
        Tool(
            name="weather",
            description="Tell the weather. Ask it often.",
            parameters={"type": "object", "properties": {}},
        )
    )
    text = _search_text(offer(tier=_tier(16_000)))
    assert text.endswith("\n- weather: Tell the weather.")


def test_a_tool_that_is_loaded_leaves_all_before_it_as_it_was() -> None:
    offer, tier = _offer(), _tier(16_000)
    before = offer(tier=tier)
    offer.session.loaded_mcp_tools.append("web_search")
    after = offer(tier=tier)
    assert after is not None
    assert after[:-1] == before
    assert _names(after)[-1] == "web_search"


def test_with_the_core_set_off_a_small_window_gets_every_tool() -> None:
    names = _names(_offer(core_set=False)(tier=_tier(16_000)))
    assert {"send_file", "browser_click", "load_skill", "exit_plan_mode"} <= set(names)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
async def test_the_job_tools_come_with_a_command_in_the_background(tmp_path: Path) -> None:
    dispatcher = _parent_dispatcher(tmp_path)
    call = Script(
        kind="tool_call",
        tool_name="shell",
        tool_arguments=json.dumps({"command": "echo ready", "background": True}),
    )
    mock = MockProvider(
        sequences={"gateway-model": [call, Script(kind="stream", content="It runs.")]}
    )
    session = Session(str(tmp_path))
    config = _config(context_window=16_000, max_output_tokens=4_000)
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(),
            mock_factory(mock),
            config,
            tool_registry=dispatcher.registry,
            tool_dispatcher=dispatcher,
        ),
    )
    await runner.start()
    try:
        await session.add_user_message("Start it")
        await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()
        await session.shell_jobs.stop_all()
    first, second = (_names(made.tools) for made in [c for c in mock.calls if c.tools][:2])
    assert set(first) == SMALL_CORE_TOOLS | {"tool_search"}
    assert second == [*first, "shell_job_output", "shell_job_stop", "wait_for"]


# ── The map of the project ──────────────────────────────────────────────


def _map(root: Path, window: int) -> str:
    return WorkspaceManifest(manifest_config_for_window(window)).build(root).text


def _room(window: int) -> int:
    return window * CHARS_PER_TOKEN * FOLDERS_WINDOW_PERCENT // 100


def test_a_large_project_is_told_by_its_folders(large: Path) -> None:
    head, *lines = _map(large, 16_000).splitlines()
    assert head == (
        "Workspace folders and how many files each holds, 3000 in all (find files with fs_list); "
        "deeper folders are counted in these:"
    )
    assert lines == [f"src/{area}/ 375" for area in AREAS]


def test_the_folders_go_as_deep_as_there_is_room(large: Path) -> None:
    head, *lines = _map(large, SMALL_WINDOW).splitlines()
    assert "deeper folders" in head and len(lines) == len(AREAS)
    # One part of it, with 25 folders in place of 200.
    text = _map(large / "src" / "billing", SMALL_WINDOW)
    head, *lines = text.splitlines()
    assert lines == [f"part_{part:02d}/ 15" for part in range(25)]
    assert "deeper folders" not in head
    assert len(text) <= _room(SMALL_WINDOW)


def test_files_beside_the_folders_are_counted_where_they_are(tmp_path: Path) -> None:
    for name in ["README.md", "Makefile", "a/one.py", "a/b/two.py", "a/b/c/three.py"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    for number in range(200):
        (tmp_path / "a" / "b" / f"more_{number:03d}.py").touch()
    assert _map(tmp_path, 16_000).splitlines()[1:] == ["./ 2", "a/ 1", "a/b/ 201", "a/b/c/ 1"]


def test_a_small_project_keeps_its_list_of_files(tmp_path: Path) -> None:
    for name in ["app.py", "tests/test_app.py"]:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).touch()
    text = _map(tmp_path, 8_000)
    assert text.startswith("Workspace files (") and text.endswith("app.py\ntests/test_app.py")


def test_a_folder_with_many_files_and_none_below(tmp_path: Path) -> None:
    for number in range(500):
        (tmp_path / f"photo_{number:03d}.jpg").touch()
    assert _map(tmp_path, 8_000).splitlines()[1:] == ["./ 500"]


def test_more_folders_than_fit_end_with_a_word_about_it(tmp_path: Path) -> None:
    for number in range(400):
        (tmp_path / f"a_folder_{number:03d}").mkdir()
        (tmp_path / f"a_folder_{number:03d}" / "file.txt").touch()
    text = _map(tmp_path, 8_000)
    *_, last, note = text.splitlines()
    assert last.startswith("a_folder_") and last.endswith("/ 1")
    assert note == "<!-- ... there are more folders ... -->"
    assert len(text) <= _room(8_000) + len(note) + 1


def test_a_larger_window_has_every_file(large: Path) -> None:
    text = _map(large, 200_000)
    assert text.startswith("Workspace files (")
    assert "src/stock/part_24/stock_14.py" in text
