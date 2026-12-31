"""Text the agent types is never kept, only how much of it there was (CU-08).

``desktop_type``, ``browser_type`` and the ``type`` steps of ``browser_check``
put text into a window: a password, a token, a reply. The tool call that
carries it was written in full to the event log, the saved conversation, the
audit log and the workspace's decisions ledger. Every one of those now records
``[26 characters typed]`` instead. The call that runs keeps the real text: only
what is recorded changes.
"""

from __future__ import annotations

import json
from typing import Any

#: Tool name (or name suffix, for an MCP server's tool) to its text argument.
_TYPED = {"desktop_type": "text", "browser_type": "text"}
_MCP_SUFFIX = "type_text"
#: Its ``steps`` hold the text, each as ``{"type": "..."}`` (TD-5591).
_IN_STEPS = "browser_check"


def _field(name: str) -> str | None:
    if name in _TYPED:
        return _TYPED[name]
    if name == _MCP_SUFFIX or name.endswith("__" + _MCP_SUFFIX):
        return "text"
    return None


def types_text(name: str) -> bool:
    """Whether *name* types text, which is never shown back."""
    return name == _IN_STEPS or _field(name) is not None


def typed_marker(text: str) -> str:
    return f"[{len(text)} characters typed]"


def mask_typed_text(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """*arguments* with the typed text replaced by its length, when *name* types."""
    if name == _IN_STEPS and isinstance(steps := arguments.get("steps"), list):
        return {**arguments, "steps": [_masked_step(step) for step in steps]}
    field = _field(name)
    value = arguments.get(field) if field else None
    if field is None or not isinstance(value, str):
        return arguments
    return {**arguments, field: typed_marker(value)}


def _masked_step(step: Any) -> Any:
    text = step.get("type") if isinstance(step, dict) else None
    return {**step, "type": typed_marker(text)} if isinstance(text, str) else step


def mask_typed_json(name: str, arguments: str) -> str:
    """The same for a tool call's JSON argument string, as the conversation holds it."""
    if not types_text(name):
        return arguments
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError:
        return arguments
    if not isinstance(parsed, dict):
        return arguments
    return json.dumps(mask_typed_text(name, parsed), ensure_ascii=False)
