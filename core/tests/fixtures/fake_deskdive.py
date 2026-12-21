"""A stand-in for ``deskdive mcp``: its stdio wire format, no desktop.

Line-delimited JSON-RPC, the tools ``desktop_observe``, ``desktop_act``,
``session_status``, ``session_stop`` and ``session_resume``, the -32001
(blocked) / -32002 (busy) / -32602 (invalid) errors, and
``since_observation_id`` answered with ``status: unchanged``, all as
DeskDive 0.4.2's ``src/mcp.rs`` has them.

``session_stop`` ends the session for good on this process: nothing over
MCP resumes it, and a new process starts a fresh one. With ``resident`` in
the state, it stands for a resident DeskDive that every ``deskdive mcp``
shares, so the stop is written to the state file and outlives the process.
``stop_fails`` makes ``session_stop`` fail, ``status_fails`` makes
``session_status`` fail, and ``pause_cause`` is what ``session_status`` adds.

Arguments: a state file (JSON, read again on every request, so a test can
pause the session or change the screen between calls) and a log file that
gets one JSON line per tool call, with this process's id and the desktop
pixel a point resolved to by DeskDive's rule:
``bounds.x + round(v * (bounds.width - 1))``.
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import sys
from typing import Any

from PIL import Image

state_path, log_path = sys.argv[1], sys.argv[2]
BLOCKED = ("paused", "terminated", "editing", "reviewing")
OBSERVE_KEYS = {"monitor_id", "max_size", "roi", "since_observation_id"}
ACT_KEYS = {"envelope", "action", "update", "post_action", "return_observation"}
last: dict[str, Any] | None = None
next_id = 0
# With ``stale_after_act`` set, an executed action moves the screen on, and
# the next action is stale until a capture catches up, as DeskDive does.
fresh = True
stopped = False


def state() -> dict[str, Any]:
    with open(state_path, encoding="utf-8") as f:
        loaded: dict[str, Any] = json.load(f)
    if stopped:
        loaded["state"] = "terminated"
    return loaded


def log(entry: dict[str, Any]) -> None:
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({**entry, "pid": os.getpid()}) + "\n")


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.body: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            self.body["data"] = data


def tool_result(data: dict[str, Any], failed: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(data)}],
        "structuredContent": data,
        "isError": failed,
    }


def refuse_if_blocked(s: dict[str, Any]) -> None:
    if s["state"] in BLOCKED:
        raise RpcError(
            -32001,
            f"Action rejected: session is currently {s['state']}.",
            {"state": s["state"]},
        )


def jpeg(width: int, height: int, screen: str) -> str:
    shade = sum(screen.encode()) % 256
    out = io.BytesIO()
    Image.new("RGB", (width, height), (shade, 255 - shade, 128)).save(out, format="JPEG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def observe(args: dict[str, Any]) -> dict[str, Any]:
    global last, next_id, fresh
    if set(args) - OBSERVE_KEYS or any(v is None for v in args.values()):
        raise RpcError(-32602, "Invalid params")
    s = state()
    refuse_if_blocked(s)
    bounds = s["bounds"]
    monitor = args.get("monitor_id")
    if monitor is not None:
        found = [m for m in s["monitors"] if m["id"] == monitor]
        if not found:
            raise RpcError(-32000, f"Unknown monitor {monitor}")
        bounds = found[0]["bounds"]
    width, height = bounds["width"], bounds["height"]
    max_w, max_h = args.get("max_size") or (width, height)
    if width > max_w or height > max_h:
        scale = min(max_w / width, max_h / height)
        width, height = max(1, round(width * scale)), max(1, round(height * scale))
    token = json.dumps([s["screen"], s["window"], monitor, args.get("max_size"), s["pointer"]])
    next_id += 1
    fresh = True
    envelope = {"session_id": "s", "generation_id": 1, "seq": next_id, "command_id": "mcp-1"}
    since = args.get("since_observation_id")
    if last is not None and since == last["id"] and token == last["token"]:
        last["id"] = next_id
        return tool_result({"status": "unchanged", "observation_id": next_id, "envelope": envelope})
    last = {"id": next_id, "token": token, "bounds": bounds}
    pointer = s["pointer"]
    meta = {
        "bounds": bounds,
        "monitors": s["monitors"],
        "active_window": s["window"],
        "pointer": None if pointer is None else {"point": pointer, "left": False, "right": False},
        "width": width,
        "height": height,
        "observation_id": next_id,
        "monitor_id": monitor,
        "max_size": args.get("max_size"),
        "roi": None,
        "envelope": envelope,
    }
    return {
        "content": [
            {"type": "text", "text": json.dumps(meta)},
            {"type": "image", "mimeType": "image/jpeg", "data": jpeg(width, height, s["screen"])},
        ],
        "isError": False,
    }


def pixel(point: dict[str, float]) -> list[int]:
    assert last is not None
    b = last["bounds"]
    if not (0 <= point["x"] <= 1 and 0 <= point["y"] <= 1):
        raise RpcError(-32602, f"point {point}")
    # Rust's f64::round: half away from zero.
    return [
        b["x"] + math.floor(point["x"] * (b["width"] - 1) + 0.5),
        b["y"] + math.floor(point["y"] * (b["height"] - 1) + 0.5),
    ]


def act(args: dict[str, Any]) -> dict[str, Any]:
    global fresh
    if set(args) - ACT_KEYS:
        raise RpcError(-32602, "unknown field")
    s = state()
    refuse_if_blocked(s)
    if s.get("busy"):
        raise RpcError(
            -32002,
            "Desktop busy. Retry after the active controller finishes.",
            {"state": "busy", "owner": "cli"},
        )
    action = args.get("action")
    if not isinstance(action, dict) or len(action) != 1:
        raise RpcError(-32602, "Provide one action or semantic update")
    ((kind, body),) = action.items()
    point_kind = kind in ("move", "click", "scroll")
    if args.get("post_action", "automatic") != "automatic" and not point_kind:
        raise RpcError(-32602, "Submission options require an MCP point move, click or scroll")
    entry: dict[str, Any] = {"tool": "desktop_act", "args": args}
    if point_kind:
        entry["pixel"] = pixel(body["target"]["point"])
    if kind == "scroll" and not (body["delta"] != 0 and -20 <= body["delta"] <= 20):
        raise RpcError(-32602, "scroll.delta must be a nonzero integer in [-20,20]")
    if s.get("stale_after_act") and not fresh:
        log({**entry, "nack": True})
        return tool_result({"status": "nack", "reason": "Stale observation"}, failed=True)
    log(entry)
    status = s.get("act_status", "executed")
    reason = s.get("reason", "")
    if status == "reviewing":
        held = {"status": "reviewing", "review_id": 7, "reason": "Awaiting confirmation"}
        return tool_result(held)
    if status == "nack":
        return tool_result({"status": "nack", "reason": reason}, failed=True)
    if status == "failed":
        return tool_result({"status": "failed", "reason": reason}, failed=True)
    if status == "planned":
        return tool_result({"status": "planned", "executed": False})
    if s.get("stale_after_act"):
        fresh = False
    return tool_result({"status": "executed", "observation_id": last["id"] if last else None})


def stop() -> None:
    global stopped
    s = state()
    if s.get("stop_fails"):
        raise RpcError(-32000, "Desktop unavailable")
    if s.get("resident"):
        s["state"] = "terminated"
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(s, f)
    else:
        stopped = True


def session(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if args:
        raise RpcError(-32602, "This tool takes no arguments")
    if name == "session_stop":
        stop()
    s = state()
    # Read-only: it never clears a pause or a stop.
    if name == "session_resume":
        refuse_if_blocked(s)
    if name == "session_status" and s.get("status_fails"):
        raise RpcError(-32000, "Desktop unavailable")
    status = {"state": s["state"], "observation_id": next_id}
    if s.get("pause_cause") is not None:
        # DeskDive leaves the key out when there is no cause.
        status["pause_cause"] = s["pause_cause"]
    return tool_result(status)


def call(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    args = params.get("arguments") or {}
    if name != "desktop_act":
        log({"tool": name, "args": args})
    if name == "desktop_observe":
        return observe(args)
    if name == "desktop_act":
        return act(args)
    if name in ("session_status", "session_stop", "session_resume"):
        return session(name, args)
    raise RpcError(-32602, "Unknown tool")


for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    if mid is None:
        continue
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": mid}
    try:
        if msg.get("method") == "initialize":
            reply["result"] = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "deskdive", "version": "0.4.2"},
            }
        elif msg.get("method") == "tools/call":
            reply["result"] = call(msg.get("params") or {})
        else:
            raise RpcError(-32601, "Method not found")
    except RpcError as exc:
        reply["error"] = exc.body
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
