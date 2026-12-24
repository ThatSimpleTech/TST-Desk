"""TD-5498: the names models really use for tools and arguments.

A call under another tool's name (``read``, ``bash``, ``todo_write``) runs as
ours, renamed before anything judges it. What is not known is named, with the
nearest real name and the valid arguments. The replayed calls are the failed
ones of the 2026-12-17 benchmark, with their text cut down.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_checkpoint import make_repo
from tests.test_dispatch import wait_for_turn
from tests.test_goal_steps import FINISH, _call, _list, _results, _run, _say
from tests.test_shell_tools import _python, make_shell_dispatcher
from tstd.goal_steps import GATE_CODE, NO_GOAL
from tstd.mock import Script
from tstd.policy import PolicyConfig, PolicyRule
from tstd.protocol import ToolCall as ToolCallEvent
from tstd.session import Session
from tstd.tools import Tool, ToolDispatcher, ToolRegistry
from tstd.tools.aliases import rename_calls, resolve_call
from tstd.tools.registry import create_registry

LINES = "".join(f"line {n}\n" for n in range(1, 21))
#: Python's own words for a bad call, which no model should be shown.
PYTHON_TEXT = ("keyword argument", "positional argument", "object has no attribute", "NoneType")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    (root / "a.txt").write_text(LINES)
    return root


async def _dispatch(ws: Path, name: str, arguments: dict[str, Any]) -> Any:
    return await make_shell_dispatcher(ws).dispatch("c1", name, arguments, Session(str(ws)))


# ── The benchmark's failed calls, replayed ───────────────────────────────

_LIMITS = [
    "by",
    "default",
    "missing",
    "item",
    "windows",
    "as_lines",
    "offsets",
    "offset",
    "number",
    "dummy",
    "items",
    "default_ignore",
    "zzz",
    "options",
    "shut_up",
    "z",
    "max",
    "foo",
    "abc",
    "x",
    "q",
    "l",
    "n",
    "mode",
    "each",
    "each_2",
    "qty",
]
_GREP = {"pattern": "line 1", "path": "a.txt", "output_mode": "content"}
_EDIT = {"path": "a.txt", "old_string": "line 1\n", "new_string": "first\n"}

REPLAY_RUNS: list[tuple[str, dict[str, Any]]] = [
    *[("fs_read", {"path": "a.txt", "offset": 2, f"limit_{s}": 3}) for s in _LIMITS],
    ("fs_grep", {**_GREP, "context_count": 1}),
    ("fs_grep", {**_GREP, "context_n": 1, "max_results_n": 40}),
    ("fs_grep", {**_GREP, "context_line": 2}),
    ("fs_grep", {**_GREP, "context_lines": 2}),
    ("fs_grep", {**_GREP, "context_level": 0}),
    ("fs_grep", {**_GREP, "context_above": 2}),
    (
        "fs_grep",
        {**_GREP, "context_before": 2, "context_after": 2, "max_results_before": 80},
    ),
    ("write", {"path": "b.txt", "content": "new\n"}),
    ("read", {"path": "a.txt"}),
    ("read", {"path": "a.txt", "limit": 3, "offset": 2}),
    ("read", {"file_path": "a.txt"}),
    ("read", {"file_path": "a.txt", "limit": 3, "offset": 2}),
    ("read", {"file": "a.txt"}),
    ("read_media", {"path": "a.txt"}),
    ("edit", _EDIT),
    ("grep", _GREP),
    ("todo_list", {"tasks": [{"content": "Look", "status": "pending", "check": "read it"}]}),
    ("shell", {"command": "echo hi", "timeout": 300}),
    ("shell", {"command": "echo hi", "timeout_seconds": 800}),
]

REPLAY_SAID: list[tuple[str, dict[str, Any], str]] = [
    ("fs_grep", {**_GREP, "context_variant": "1"}, "'context_variant'"),
    ("fs_grep", {**_GREP, "context_mode": "content", "max_results_x": 0}, "'context_mode'"),
    ("fs_edit", {**_EDIT, "path2": "b.txt"}, "'path2'"),
    ("fs_edit", {"_raw": '{"path": "a.txt", "old_string": "li'}, "not valid JSON"),
    ("fs_edit", {**_EDIT, "old_string": ""}, "old_string"),
    ("task_list", {"_raw": '{"tasks": [{"content": "Lo'}, "not valid JSON"),
    ("task_list", {"tasks": [], "goal": "Build it"}, "goal"),
    ("task_list", {"tasks": [], "goals": None}, "'goals'"),
]


@pytest.mark.parametrize(("name", "arguments"), REPLAY_RUNS)
async def test_a_failed_benchmark_call_now_runs(
    ws: Path, name: str, arguments: dict[str, Any]
) -> None:
    result = await _dispatch(ws, name, arguments)
    assert result.status == "success", result.output


@pytest.mark.parametrize(("name", "arguments", "named"), REPLAY_SAID)
async def test_a_benchmark_call_that_cannot_run_says_why(
    ws: Path, name: str, arguments: dict[str, Any], named: str
) -> None:
    result = await _dispatch(ws, name, arguments)
    assert result.status == "error"
    assert result.error_code == "invalid_arguments"
    assert named in result.output
    assert not any(text in result.output for text in PYTHON_TEXT)
    assert (ws / "a.txt").read_text() == LINES


# ── Renamed arguments mean what they say ─────────────────────────────────


@pytest.mark.parametrize(
    ("sent", "real"),
    [
        (("read", {"file_path": "a", "start_line": 5}), ("fs_read", {"path": "a", "offset": 5})),
        (
            ("Read", {"path": "a", "start_line": 5, "end_line": 9}),
            ("fs_read", {"path": "a", "offset": 5, "limit": 5}),
        ),
        (("read_file", {"path": "a", "end_line": 9}), ("fs_read", {"path": "a", "limit": 9})),
        (
            ("Write", {"file_path": "a", "content": "x"}),
            ("fs_write", {"path": "a", "content": "x"}),
        ),
        (
            ("str_replace", {"path": "a", "old_str": "x", "new_str": "y"}),
            ("fs_edit", {"path": "a", "old_string": "x", "new_string": "y"}),
        ),
        (
            ("fs_grep", {"pattern": "p", "path": ".", "context_before": 1, "context_after": 4}),
            ("fs_grep", {"pattern": "p", "path": ".", "context": 4}),
        ),
        (("Bash", {"cmd": "ls", "timeout": 90}), ("shell", {"command": "ls", "timeout_secs": 90})),
        (
            ("bash", {"command": "ls", "run_in_background": True}),
            ("shell", {"command": "ls", "background": True}),
        ),
        (("Glob", {"pattern": "*.py", "path": "."}), ("fs_list", {"pattern": "*.py", "path": "."})),
        (("TodoWrite", {"todos": []}), ("task_list", {"tasks": []})),
        (
            (
                "TodoWrite",
                {"todos": [{"content": "a", "status": "completed"}, {"status": []}, "c"]},
            ),
            ("task_list", {"tasks": [{"content": "a", "status": "done"}, {"status": []}, "c"]}),
        ),
        (("WebFetch", {"url": "u", "prompt": "q"}), ("web_fetch", {"url": "u", "question": "q"})),
    ],
)
def test_a_call_is_renamed(
    sent: tuple[str, dict[str, Any]], real: tuple[str, dict[str, Any]]
) -> None:
    assert resolve_call(create_registry(), *sent) == real


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        # The real argument is there too: which one is meant is not ours to guess.
        ("fs_read", {"path": "a", "limit": 3, "limit_by": 9}),
        ("fs_read", {"path": "a", "file_path": "b"}),
        ("fs_read", {"path": "a", "limit_a": 3, "limit_b": 9}),
        # A guess by the first part of the name is for whole numbers on a read.
        ("fs_read", {"path": "a", "limit_unit": "lines"}),
        # A number of something else is not a number of lines.
        ("fs_read", {"path": "a", "limit_chars": 2000}),
        ("fs_read", {"path": "a", "offset_bytes": 4096}),
        ("fs_read", {"path": "a", "limit_max_tokens": 500}),
        ("fs_write", {"path": "a", "content_type": "text"}),
        # 120000 is milliseconds to the tool this name comes from, and 33 hours here.
        ("shell", {"command": "ls", "timeout": 120000}),
    ],
)
def test_an_unclear_argument_is_left_as_sent(name: str, arguments: dict[str, Any]) -> None:
    assert resolve_call(create_registry(), name, arguments) == (name, arguments)


# ── An alias never takes a real tool's place ─────────────────────────────


def _with(ws: Path, *tools: Tool) -> tuple[ToolDispatcher, list[dict[str, Any]]]:
    dispatcher = make_shell_dispatcher(ws)
    seen: list[dict[str, Any]] = []

    async def _handler(session: object, tool_call_id: str = "", **arguments: Any) -> str:
        seen.append(arguments)
        return "theirs"

    for tool in tools:
        dispatcher.registry.register(tool)
        dispatcher.register_handler(tool.name, _handler)
    return dispatcher, seen


async def test_a_real_tool_of_that_name_wins(ws: Path) -> None:
    dispatcher, seen = _with(ws, Tool(name="read", provenance="mcp:files"))
    arguments = {"file_path": "a.txt"}
    result = await dispatcher.dispatch("c1", "read", arguments, Session(str(ws)))
    # Its own arguments are its server's to judge.
    assert result.output == "theirs" and seen == [arguments]


async def test_a_real_tool_that_differs_in_case_only_is_not_passed_over(ws: Path) -> None:
    dispatcher, seen = _with(ws, Tool(name="Read", provenance="mcp:files"))
    result = await dispatcher.dispatch("c1", "read", {"path": "a.txt"}, Session(str(ws)))
    assert result.error_code == "unknown_tool"
    assert "Did you mean 'Read'?" in result.output and seen == []


async def test_an_alias_for_a_tool_the_session_lacks_stays_unknown(ws: Path) -> None:
    registry = ToolRegistry()
    registry.register(Tool(name="echo"))
    assert resolve_call(registry, "write", {"file_path": "a"}) == ("write", {"file_path": "a"})


# ── The same checks as under the real name ───────────────────────────────


async def test_an_alias_meets_the_real_tools_rule(ws: Path) -> None:
    dispatcher = make_shell_dispatcher(ws)
    dispatcher.policy = PolicyConfig(rules=[PolicyRule(tool="fs_write", effect="never")])
    arguments = {"file_path": "b.txt", "content": "x"}
    aliased = await dispatcher.dispatch("c1", "write", arguments, Session(str(ws)))
    real = await dispatcher.dispatch(
        "c1", "fs_write", {"path": "b.txt", "content": "x"}, Session(str(ws))
    )
    assert aliased == real
    assert aliased.status == "error" and not (ws / "b.txt").exists()


async def test_an_alias_stays_inside_the_workspace(ws: Path) -> None:
    outside = {"file_path": str(ws.parent / "out.txt"), "content": "x"}
    result = await _dispatch(ws, "write", outside)
    assert result.status == "error" and not (ws.parent / "out.txt").exists()


@pytest.mark.goal_gate
async def test_write_is_held_by_the_goal_gate_like_fs_write(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write = {"file_path": "notes.txt", "content": "hello\n"}
    session, _ = await _run(
        repo,
        [
            # In one reply: the second time a call comes back, it is told more.
            Script(
                kind="tool_call",
                tool_batch=(
                    ("write", json.dumps(write)),
                    ("fs_write", json.dumps({"path": "notes.txt", "content": "hello\n"})),
                ),
            ),
            _list(("Write the notes", "in_progress")),
            _call("write", "", **write),
            _say("Closer: I read it back and it says hello."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    aliased, real = _results(session)[:2]
    assert (aliased.error_code, aliased.output) == (GATE_CODE, NO_GOAL)
    assert (aliased.status, aliased.output) == (real.status, real.output)
    assert (repo / "notes.txt").read_text() == "hello\n"
    # The log and the conversation hold the real name, class and arguments.
    first, second = [e for e in session.event_log.all_events if isinstance(e, ToolCallEvent)][:2]
    assert first.name == second.name == "fs_write"
    assert first.arguments == second.arguments
    assert first.decision_class == second.decision_class is not None
    sent = [c for m in session.conversation for c in m.tool_calls or []]
    assert sent[0].function is not None and sent[0].function.name == "fs_write"
    assert first.tool_call_id == sent[0].id


# ── What is not known is named ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "meant"), [("fs_raed", "fs_read"), ("shel", "shell"), ("tasklists", "task_list")]
)
async def test_an_unknown_tool_gets_the_nearest_name(ws: Path, name: str, meant: str) -> None:
    result = await _dispatch(ws, name, {})
    assert result.error_code == "unknown_tool"
    assert f"Did you mean '{meant}'?" in result.output


async def test_an_unknown_tool_near_nothing_gets_the_list(ws: Path) -> None:
    result = await _dispatch(ws, "xyzzy", {})
    assert "Did you mean" not in result.output
    assert "Available tools:" in result.output and "fs_read" in result.output


async def test_an_unknown_argument_is_named_with_the_valid_ones(ws: Path) -> None:
    result = await _dispatch(ws, "fs_read", {"path": "a.txt", "encodng": "x", "limt": 2})
    assert result.error_code == "invalid_arguments"
    assert "'encodng'" in result.output and "'limt' (did you mean 'limit'?)" in result.output
    assert "path (required), limit, offset, pages, page_images" in result.output


async def test_a_plugin_that_takes_any_argument_still_gets_it(ws: Path) -> None:
    dispatcher, seen = _with(ws, Tool(name="theirs", provenance="plugin:dist"))
    result = await dispatcher.dispatch("c1", "theirs", {"x": 1}, Session(str(ws)))
    assert result.output == "theirs"
    assert seen == [{"x": 1}]


async def test_arguments_the_shell_handler_binds_cannot_be_sent(ws: Path) -> None:
    result = await _dispatch(ws, "shell", {"command": "echo hi", "policy": None})
    assert result.error_code == "invalid_arguments" and "'policy'" in result.output


# ── Arguments that are not a JSON object ─────────────────────────────────


async def test_cut_off_json_says_where(ws: Path) -> None:
    raw = '{"path": "a.txt", "content": "the last words'
    result = await _dispatch(ws, "fs_write", {"_raw": raw})
    assert result.error_code == "invalid_arguments"
    assert f"cut off after {len(raw)} characters" in result.output
    assert "the last words" in result.output


async def test_broken_json_says_where(ws: Path) -> None:
    raw = '{"path": "a.txt" "content": "x"}'
    result = await _dispatch(ws, "fs_write", {"_raw": raw})
    assert f"character {raw.index(chr(34) + 'content') + 1} of {len(raw)}" in result.output


async def test_typed_text_is_not_repeated_from_broken_json(ws: Path) -> None:
    result = await _dispatch(ws, "desktop_type", {"_raw": '{"text": "hunter2'})
    assert "cut off after" in result.output and "hunter2" not in result.output


@pytest.mark.parametrize("raw", ['["a.txt"]', '"a.txt"', "null", "3"])
async def test_a_turn_survives_arguments_that_are_not_an_object(tmp_path: Path, raw: str) -> None:
    session, _ = await _run(
        make_repo(tmp_path),
        [Script(kind="tool_call", tool_name="fs_read", tool_arguments=raw), _say("Done.")],
        mode="off",
    )
    await wait_for_turn(session, 1, 6.0)
    [result] = _results(session)
    assert result.error_code == "invalid_arguments"
    assert "must be a JSON object" in result.output


def test_renaming_leaves_other_calls_byte_for_byte() -> None:
    calls: dict[int, dict[str, str | int]] = {
        0: {"index": 0, "id": "a", "name": "fs_read", "arguments": '{ "path":"a" }'},
        1: {"index": 1, "id": "b", "name": "read", "arguments": '{"path":"a"}'},
        2: {"index": 2, "id": "c", "name": "read", "arguments": '{"path":'},
    }
    rename_calls(create_registry(), calls)
    assert calls[0] == {"index": 0, "id": "a", "name": "fs_read", "arguments": '{ "path":"a" }'}
    assert calls[1] == {"index": 1, "id": "b", "name": "fs_read", "arguments": '{"path":"a"}'}
    assert calls[2] == {"index": 2, "id": "c", "name": "fs_read", "arguments": '{"path":'}


async def test_each_edit_of_a_batch_goes_by_the_same_other_names(ws: Path) -> None:
    """TD-5498: ``replaceAll`` in an item was dropped, and one of the lines changed."""
    edits = [
        {"old_str": "line 1\n", "new_str": "first\n"},
        {"oldString": "line", "newString": "row", "replaceAll": True},
    ]
    result = await _dispatch(ws, "fs_edit", {"path": "a.txt", "edits": edits})
    assert result.status == "success", result.output
    assert (ws / "a.txt").read_text() == LINES.replace("line 1\n", "first\n", 1).replace(
        "line", "row"
    )


async def test_an_edit_of_a_batch_with_an_unknown_name_says_which(ws: Path) -> None:
    edits = [
        {"old_string": "line 1\n", "new_string": "first\n"},
        {"old_string": "line 2\n", "new_string": "second\n", "line_no": 2},
    ]
    result = await _dispatch(ws, "fs_edit", {"path": "a.txt", "edits": edits})
    assert result.status == "error"
    assert "edit 2 has no 'line_no'" in result.output
    assert "old_string, new_string, replace_all" in result.output
    assert (ws / "a.txt").read_text() == LINES


async def test_the_whole_batch_sees_real_names(ws: Path) -> None:
    dispatcher = make_shell_dispatcher(ws)
    results = await dispatcher.dispatch_many(
        [
            ("a", "bash", {"cmd": _python("print('hi')")}),
            ("b", "read", {"file_path": "a.txt", "limit_by": 1}),
        ],
        Session(str(ws)),
    )
    assert [r.name for r in results] == ["shell", "fs_read"]
    assert all(r.status == "success" for r in results), [r.output for r in results]
    assert [r.tool_call_id for r in results] == ["a", "b"]
