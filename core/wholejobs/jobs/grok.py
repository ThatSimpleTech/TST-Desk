"""Grok chats: review rounds after file changes, quiet replies, and cut turns (TD-5604)."""

from __future__ import annotations

import json
import time
from typing import Any

from wholejobs import WOKEN, Job, Window, equal, holds, job, true

#: Stand-in ``grok`` ACP binary that reads scripted steps from ``~/grok_script.json`` and
#: records every prompt it receives in ``~/grok_calls.jsonl``.
_STAND_IN_GROK = """#!/usr/bin/python3
import json
import os
import select
import sys
import time
from pathlib import Path

home = Path(os.environ["HOME"])
script_path = home / "grok_script.json"
calls_path = home / "grok_calls.jsonl"
steps = json.loads(script_path.read_text("utf-8")) if script_path.exists() else []
step_idx = 0
cwd = Path.cwd()
sid = "grok-standin-1"


def send(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\\n")
    sys.stdout.flush()


def notify(update):
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": sid, "update": update},
    })


for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"protocolVersion": 1, "modelId": "grok-standin"},
        })
    elif method in ("session/new", "session/load"):
        if params.get("cwd"):
            cwd = Path(params["cwd"])
        if params.get("sessionId"):
            sid = str(params["sessionId"])
        send({"jsonrpc": "2.0", "id": msg_id, "result": {"sessionId": sid}})
    elif method == "session/prompt":
        blocks = params.get("prompt") or []
        text = "\\n".join(
            b.get("text", "")
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        )
        step = steps[step_idx] if step_idx < len(steps) else (steps[-1] if steps else {})
        step_idx += 1
        began = time.monotonic()
        for write in step.get("writes") or []:
            target = cwd / write["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(write["content"], encoding="utf-8")
            notify({
                "sessionUpdate": "tool_call",
                "toolCallId": write.get("id", f"tc-{step_idx}"),
                "title": "Write",
                "rawInput": {"path": write["path"]},
                "locations": [{"path": write["path"]}],
            })
            notify({
                "sessionUpdate": "tool_call_update",
                "toolCallId": write.get("id", f"tc-{step_idx}"),
                "status": "completed",
                "rawOutput": "ok",
            })
        reply = step.get("reply", "")
        if reply:
            notify({
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": reply},
            })
        with calls_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps({
                "prompt": text,
                "prompt_words": len(text.split()),
                "reply": reply,
                "reply_words": len(reply.split()),
                "seconds": round(time.monotonic() - began, 4),
            }) + "\\n")
        if step.get("hang"):
            select.select([sys.stdin], [], [], 60)
            continue
        res = {"stopReason": "end_turn"}
        if step.get("usage"):
            res["usage"] = step["usage"]
        send({"jsonrpc": "2.0", "id": msg_id, "result": res})
    elif method == "session/cancel":
        pass
    elif msg_id is not None:
        send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
"""


def _install_grok(j: Job, steps: list[dict[str, Any]]) -> None:
    j.program("grok", _STAND_IN_GROK)
    (j.home / "grok_script.json").write_text(json.dumps(steps), encoding="utf-8")


def _calls(j: Job) -> list[dict[str, Any]]:
    path = j.home / "grok_calls.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def _tell_metrics(j: Job, window: Window, started: float) -> list[dict[str, Any]]:
    calls = _calls(j)
    prompt_words = sum(int(c["prompt_words"]) for c in calls)
    reply_words = sum(int(c["reply_words"]) for c in calls)
    shown_words = len(window.answer().split())
    elapsed = time.monotonic() - started
    j.tell(
        f"grok_calls={len(calls)}, prompt_words={prompt_words}, reply_words={reply_words}, "
        f"total_words={prompt_words + reply_words}, shown_words={shown_words}, "
        f"turn_s={elapsed:.2f} ({elapsed / 60:.4f} min)"
    )
    return calls


async def _open_grok_chat(j: Job) -> Window:
    window = await j.window()
    await window.ask("set_engine", "setup_state", kind="grok")
    await window.open_project()
    await window.show(window.chat)
    return window


@job("A Grok turn that changed files gets review follow-ups until Goal: met, with quiet replies.")
async def grok_review_follows_changes(j: Job) -> None:
    _install_grok(
        j,
        [
            {
                "writes": [{"id": "tc-1", "path": "index.html", "content": "<h1>Helo</h1>\n"}],
                "reply": "Wrote index.html with a greeting.",
                "usage": {"total_tokens": 100, "cost": 0.01},
            },
            {
                "writes": [{"id": "tc-2", "path": "index.html", "content": "<h1>Hello</h1>\n"}],
                "reply": "Fixed the spelling in index.html.\n\nGoal: met",
                "usage": {"total_tokens": 60, "cost": 0.006},
            },
            {
                "reply": "Goal: met",
                "usage": {"total_tokens": 40, "cost": 0.004},
            },
        ],
    )
    window = await _open_grok_chat(j)
    started = time.monotonic()
    end = await window.say("Write index.html with a greeting.")
    calls = _tell_metrics(j, window, started)

    equal(len(calls), 3, "Grok prompts (1 initial + 2 review rounds)")
    holds(calls[1]["prompt"], "Review round 1", "first review follow-up")
    holds(calls[2]["prompt"], "Review round 2", "second review follow-up")
    holds(calls[2]["prompt"], "Changed since the last review round: index.html", "before/ note")

    todos = [(e["kind"], e["round"]) for e in window.all("todo_loop")]
    equal(
        todos,
        [("review_started", 1), ("review_started", 2), ("review_clean", 2)],
        "review round events",
    )
    equal(window.all("todo_loop")[0]["result"], ["index.html"], "first version result")

    goals = window.all("goal_check")
    equal(len(goals), 1, "goal check count")
    equal((goals[0]["scope"], goals[0]["answer"]), ("goal", "closer"), "goal check answer")

    shown = window.answer()
    holds(shown, "Fixed the spelling in index.html.", "shown chat has the fix")
    true("Goal: met" not in shown, f"Goal: met leaked into shown chat: {shown!r}")
    for_app = "".join(
        str(e["delta"]) for e in window.all("assistant_reasoning") if e.get("for_app")
    )
    holds(for_app, "Goal: met", "Goal: met routed to for_app reasoning")

    equal(j.read("index.html"), "<h1>Hello</h1>\n", "fixed file on disk")
    equal(end["outcome"], "checked", "turn outcome")
    equal(end["card"]["state"], "done", "ending card state")
    equal(end["card"]["line"], None, "ending card line")
    equal(end["result"], ["index.html"], "ending result file")
    equal(end["changed_count"], 1, "changed file count")
    equal(end["tokens"], 200, "summed tokens")
    equal(round(float(end["cost"]), 4), 0.02, "summed cost")


@job("Grok skips review follow-ups after turns that change no files and after slash commands.")
async def grok_skips_review_on_command_and_no_changes(j: Job) -> None:
    j.put("notes.txt", "hi\n")
    _install_grok(
        j,
        [
            {"reply": "It says hi.", "usage": {"total_tokens": 20, "cost": 0.002}},
            {
                "writes": [{"id": "tc-cmd", "path": "touched.txt", "content": "x\n"}],
                "reply": "Compacted.",
                "usage": {"total_tokens": 15, "cost": 0.001},
            },
        ],
    )
    window = await _open_grok_chat(j)
    started = time.monotonic()

    end1 = await window.say("What is in notes.txt?")
    end2 = await window.say("/compact")
    calls = _tell_metrics(j, window, started)

    equal(end1["outcome"], None, "no outcome on read-only turn")
    equal(end1["card"], None, "no card on read-only turn")
    equal(end2["outcome"], None, "no outcome on slash command")
    equal(end2["card"], None, "no card on slash command")
    equal(len(calls), 2, "no review follow-ups sent")
    equal(window.all("todo_loop"), [], "no todo_loop events")


@job("Grok runs up to five review rounds without stopping for progress.")
async def grok_stops_at_five_rounds(j: Job) -> None:
    steps: list[dict[str, Any]] = [
        {
            "writes": [{"id": f"tc-{n}", "path": "page.html", "content": f"<p>v{n}</p>\n"}],
            "reply": "Drafted page.html." if n == 0 else f"Pass {n}.\n\nGoal: met",
            "usage": {"total_tokens": 10, "cost": 0.001},
        }
        for n in range(6)
    ]
    _install_grok(j, steps)
    window = await _open_grok_chat(j)
    started = time.monotonic()

    end = await window.say("Refine page.html.")
    calls = _tell_metrics(j, window, started)

    equal(len(calls), 6, "1 initial prompt + 5 review rounds")
    todos = [(e["kind"], e["round"], e["round_limit"]) for e in window.all("todo_loop")]
    equal(
        todos,
        [
            ("review_started", 1, 5),
            ("review_started", 2, 5),
            ("review_started", 3, 5),
            ("review_started", 4, 5),
            ("review_started", 5, 5),
            ("review_limit", 5, 5),
        ],
        "five review rounds then review_limit",
    )
    equal(end["outcome"], "unchecked", "outcome at review limit")
    equal(end["card"]["state"], "unchecked", "card state at review limit")
    equal(end["tokens"], 60, "summed tokens across 6 prompts")


@job(
    "A Grok turn cut off by a hard stop seals as interrupted_by_restart and does not auto-resume.",
    may_swap=WOKEN,
)
async def grok_cut_turn_seals(j: Job) -> None:
    _install_grok(j, [{"reply": "Starting long work...", "hang": True}])
    window = await _open_grok_chat(j)
    started = time.monotonic()

    await window.write("Do a long task.")
    await window.sees("Starting long work...")
    await j.saved("Starting long work...")
    await j.engine.kill()
    await j.start()
    await window.come_back()
    cut = await window.wait("turn_complete", session_id=window.chat)
    _tell_metrics(j, window, started)

    equal(cut["failed"], True, "cut Grok turn sealed as failed")
    equal(cut["error_code"], "interrupted_by_restart", "cut Grok turn error code")
    equal(window.all("turn_resumed"), [], "Grok turn does not resume by itself")
