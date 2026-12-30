"""The names models use for our tools and arguments (TD-5498).

Models learn other tools' names, so ``read``, ``bash`` or ``todo_write`` comes
back for ``fs_read``, ``shell`` or ``task_list``, and ``file_path`` for
``path``. Each such call used to fail and cost a round. :func:`rename_calls`
gives it its real name before anything looks at it, so the goal gate, the
classifier, the rules, the hooks, the log and the conversation all judge and
show the tool that runs. A name some registered tool has is that tool's: an
alias only ever fills in for a name nobody has.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ..logging import get_logger
from .arguments import RAW, parse_arguments
from .registry import Tool, ToolRegistry
from .write import EDIT_ITEM_KEYS

log = get_logger("tstd.tools.aliases")


def _key(name: str) -> str:
    """*name* as letters and digits, so ``TodoWrite`` and ``todo_write`` are one."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


#: Our tool to the names it goes by elsewhere, as :func:`_key` writes them.
_TOOL_NAMES: dict[str, str] = {
    "fs_read": "read readfile fileread view viewfile openfile cat readmedia viewimage",
    "fs_write": "write writefile filewrite createfile",
    "fs_edit": "edit editfile fileedit multiedit strreplace searchreplace replaceinfile",
    "fs_grep": "grep grepsearch searchfiles searchcontent ripgrep rg",
    "fs_list": "ls list listdir listdirectory listfiles glob globsearch findfiles",
    "shell": "bash sh terminal runshell shellcommand runcommand runterminalcmd "
    "executecommand execcommand bashtool",
    "task_list": "todo todos todowrite todolist writetodos updatetodos tasklist",
    "web_search": "websearch searchweb",
    "web_fetch": "webfetch fetch fetchurl",
}
_TOOLS = {alias: real for real, names in _TOOL_NAMES.items() for alias in names.split()}

_PATHS = dict.fromkeys(
    ("file_path", "filePath", "filepath", "file", "filename", "file_name"), "path"
)
_FOLDERS = dict.fromkeys(("directory", "dir", "dir_path", "folder"), "path")

#: Each tool's arguments by the names they go by elsewhere.
_ARGUMENTS: dict[str, dict[str, str]] = {
    "fs_read": {
        **_PATHS,
        **dict.fromkeys(("start_line", "line_start", "start"), "offset"),
        **dict.fromkeys(("num_lines", "line_count", "max_lines", "lines"), "limit"),
    },
    "fs_write": {
        **_PATHS,
        **dict.fromkeys(("contents", "text", "file_text"), "content"),
    },
    "fs_edit": {
        **_PATHS,
        **dict.fromkeys(("old_str", "old_text", "oldString"), "old_string"),
        **dict.fromkeys(("new_str", "new_text", "newString"), "new_string"),
        "replaceAll": "replace_all",
    },
    "fs_grep": {
        **_PATHS,
        **_FOLDERS,
        **dict.fromkeys(("query", "regex"), "pattern"),
        **dict.fromkeys(("include", "file_pattern"), "glob"),
        **dict.fromkeys(("ignore_case", "-i"), "case_insensitive"),
        **dict.fromkeys(("-C", "-A", "-B", "context_before", "context_after"), "context"),
        "head_limit": "max_results",
        "limit": "max_results",
    },
    "fs_list": {
        **_PATHS,
        **_FOLDERS,
        **dict.fromkeys(("glob", "glob_pattern"), "pattern"),
    },
    "shell": {
        **dict.fromkeys(("cmd", "script"), "command"),
        **dict.fromkeys(("timeout", "timeout_seconds", "timeout_sec"), "timeout_secs"),
        **dict.fromkeys(("run_in_background", "is_background"), "background"),
    },
    "browser_check": {
        **dict.fromkeys((*_PATHS, "path", "url", "page", "address"), "open"),
        **dict.fromkeys(("root", "directory", "dir"), "folder"),
        **dict.fromkeys(("viewports", "viewport_sizes"), "sizes"),
        "actions": "steps",
        **dict.fromkeys(("timeout", "timeout_seconds", "timeout_sec"), "timeout_secs"),
    },
    "task_list": {"todos": "tasks", "items": "tasks"},
    "web_search": {"q": "query", "search_term": "query"},
    "web_fetch": {"prompt": "question"},
}

#: What an item of ``edits`` holds, by every spelling of it.
_EDIT_ITEM = {_key(real): real for real in EDIT_ITEM_KEYS} | {
    _key(alias): real for alias, real in _ARGUMENTS["fs_edit"].items() if real in EDIT_ITEM_KEYS
}

#: A to-do item's ``status`` by the word other harnesses use.
_STATUSES = {"completed": "done", "cancelled": "dropped", "canceled": "dropped"}

#: Lines before and lines after a match: ``context`` is both, so the larger
#: one shows every line that was asked for.
_WIDEST = frozenset({"-C", "-A", "-B", "context_before", "context_after"})

#: What a number counts when its name says so: ``limit_chars`` is not ``limit``,
#: which is lines. The call gets the names there are, and nothing is guessed.
_UNITS = frozenset(
    {"byte", "bytes", "kb", "mb", "char", "chars", "character", "characters"}
    | {"word", "words", "token", "tokens", "ms", "secs", "seconds", "page", "pages"}
)

#: ``timeout`` is milliseconds in the tool that name comes from. From here up
#: it cannot be told apart from seconds, so the call is asked to say which.
_CLEARLY_SECONDS = 1000


def _real_name(registry: ToolRegistry, name: str) -> str:
    """The registered tool *name* stands for, or *name* when there is none."""
    if registry.get(name) is not None:
        return name
    key = _key(name)
    spelled = [tool for tool in registry.list_tools() if _key(tool.name) == key]
    if spelled:
        # Another spelling of a real tool. An MCP server's or a plugin's is
        # suggested, not run: only our own tools go by other names.
        return spelled[0].name if spelled[0].provenance is None else name
    target = registry.get(_TOOLS.get(key, ""))
    return target.name if target is not None and target.provenance is None else name


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _by_first_part(tool: Tool, argument: str) -> str | None:
    """``limit`` for ``limit_by``: a whole-number argument with a word added.

    Only for a tool that reads: a wrong guess there shows other lines, and
    one on a write would write something else.
    """
    if tool.mutates:
        return None
    for name, schema in tool.parameters.get("properties", {}).items():
        if schema.get("type") == "integer" and argument.startswith(f"{name}_"):
            added = argument.removeprefix(f"{name}_").lower().split("_")
            return None if _UNITS.intersection(added) else str(name)
    return None


def _real_arguments(tool: Tool, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """*arguments* under *tool*'s own names; an unclear one is left as sent."""
    known = tool.parameters.get("properties", {})
    aliases = _ARGUMENTS.get(tool.name, {})
    meant: dict[str, list[str]] = {}
    for sent, value in arguments.items():
        if sent in known:
            continue
        target = aliases.get(sent)
        if target is None:
            target = _by_first_part(tool, sent) if _whole(value) else None
        if sent == "timeout" and not (_whole(value) and value < _CLEARLY_SECONDS):
            target = None
        if target is not None and target in known and target not in arguments:
            meant.setdefault(target, []).append(sent)

    renamed: dict[str, str] = {}
    widest: dict[str, Any] = {}
    for target, names in meant.items():
        if len(names) == 1:
            renamed[names[0]] = target
        elif _WIDEST.issuperset(names) and all(_whole(arguments[n]) for n in names):
            renamed |= dict.fromkeys(names, target)
            widest[target] = max(arguments[n] for n in names)
    real = {renamed.get(sent, sent): value for sent, value in arguments.items()} | widest
    if tool.name == "task_list":
        return _real_items(real)
    if tool.name == "fs_edit":
        return _real_edits(real)
    return _line_range(real) if tool.name == "fs_read" else real


def _real_items(arguments: dict[str, Any]) -> dict[str, Any]:
    """The to-do list with each item as we read it, and one rule as a list of one (TD-5597).
    A lifted rule without the user's words is one all the same: the answer asks for them."""
    for name in ("rules", "lifted"):
        if name in arguments:
            sent = arguments[name]
            arguments = arguments | {name: [sent] if isinstance(sent, str | dict) else sent or []}
    lifted = arguments.get("lifted")
    if isinstance(lifted, list):
        named = [{"rule": one} if isinstance(one, str) else one for one in lifted]
        arguments = arguments | {"lifted": named}
    tasks = arguments.get("tasks")
    if not isinstance(tasks, list):
        return arguments
    return arguments | {"tasks": [_real_item(item) for item in tasks]}


def _real_item(item: object) -> object:
    """A to-do item with its ``status`` under our word for it, and its number as one: small
    models send "3", or null for what they leave out (TD-5589)."""
    if not isinstance(item, dict):
        return item
    real = {name: value for name, value in item.items() if value is not None}
    status, n = real.get("status"), real.get("n")
    if isinstance(status, str):
        real["status"] = _STATUSES.get(status, status)
    if isinstance(n, str) and n.strip().isdecimal():
        real["n"] = int(n)
    return real


def _real_edits(arguments: dict[str, Any]) -> dict[str, Any]:
    """Each item of ``edits`` under the names a single edit goes by."""
    edits = arguments.get("edits")
    if not isinstance(edits, list):
        return arguments
    return arguments | {"edits": [_real_edit(item) for item in edits]}


def _real_edit(item: object) -> object:
    if not isinstance(item, dict):
        return item
    real: dict[str, Any] = {}
    for sent, value in item.items():
        name = _EDIT_ITEM.get(_key(str(sent)))
        real[sent if name is None or name in item or name in real else name] = value
    return real


def _line_range(arguments: dict[str, Any]) -> dict[str, Any]:
    """``end_line`` as the ``limit`` that ends the read there."""
    end, first = arguments.get("end_line"), arguments.get("offset", 1)
    if "limit" in arguments or not _whole(end) or not _whole(first):
        return arguments
    limit = end - max(first, 1) + 1
    if limit < 1:
        return arguments
    return {k: v for k, v in arguments.items() if k != "end_line"} | {"limit": limit}


def resolve_call(
    registry: ToolRegistry, name: str, arguments: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """The call as our own tool knows it: its real name and argument names.

    A call to an MCP or plugin tool, and one nothing here explains, comes back
    as it was sent.
    """
    real = _real_name(registry, name)
    tool = registry.get(real)
    if tool is None or tool.provenance is not None or RAW in arguments:
        return real, arguments
    return real, _real_arguments(tool, arguments)


def real_call(registry: ToolRegistry, call_id: str, name: str, raw: str) -> tuple[str, str]:
    """A call the model sent, name and arguments as text, under its real names.

    One that already has them keeps the text the model sent.
    """
    sent = parse_arguments(raw)
    real, arguments = resolve_call(registry, name, sent)
    if real != name or arguments != sent:
        log.info(
            "tool call renamed",
            extra={
                "extra_fields": {
                    "tool_call_id": call_id,
                    "sent": name,
                    "tool": real,
                    "arguments": sorted(set(sent) - set(arguments)),
                }
            },
        )
    if arguments != sent or _is_other_json(raw, sent):
        raw = json.dumps(arguments, ensure_ascii=False)
    return real, raw


def rename_calls(registry: ToolRegistry, tool_calls: Mapping[int, dict[str, str | int]]) -> None:
    """Give each streamed call its real names, in place; its id stays."""
    for call in tool_calls.values():
        call["name"], call["arguments"] = real_call(
            registry, str(call["id"]), str(call["name"]), str(call["arguments"])
        )


def _is_other_json(raw: str, sent: Mapping[str, Any]) -> bool:
    """Whether *raw* is JSON but not an object.

    What reads a call's arguments takes an object, and a list or a bare string
    would end the turn. It goes on under ``_raw`` like text that is not JSON,
    and the dispatcher says what was wrong with it.
    """
    if sent.get(RAW) != raw:
        return False
    try:
        json.loads(raw)
    except json.JSONDecodeError:
        return False
    return True


def _nearest(name: str, known: Iterable[str]) -> str | None:
    by_key = {_key(k): k for k in known}
    found = difflib.get_close_matches(_key(name), by_key, n=1)
    return by_key[found[0]] if found else None


def unknown_tool(registry: ToolRegistry, name: str, has_handler: Callable[[str], bool]) -> str:
    """What a call to a tool that is not there gets back."""
    names = [tool.name for tool in registry.list_tools()]
    meant = _nearest(name, filter(has_handler, names))
    hint = f" Did you mean '{meant}'?" if meant is not None else ""
    return f"Unknown tool '{name}'.{hint} Available tools: {', '.join(names)}"


def unknown_arguments(tool: Tool, unknown: Iterable[str]) -> str:
    """What a call with arguments *tool* does not have gets back."""
    known: dict[str, Any] = tool.parameters.get("properties", {})
    required = tool.parameters.get("required", [])
    aliases = _ARGUMENTS.get(tool.name, {})
    parts: list[str] = []
    for sent in unknown:
        meant = aliases.get(sent) or _by_first_part(tool, sent) or _nearest(sent, known)
        parts.append(f"'{sent}'" + (f" (did you mean '{meant}'?)" if meant else ""))
    valid = ", ".join(f"{k} (required)" if k in required else k for k in known) or "none"
    return (
        f"Invalid arguments for '{tool.name}': there is no {', '.join(parts)}. "
        f"Nothing was run. Valid arguments: {valid}."
    )
