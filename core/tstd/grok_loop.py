"""ACP-backed session loop — drop-in replacement for ``agent_loop``.

When ``engine.kind`` is ``grok``, the daemon starts this loop instead of
the native 3-tier OpenAI-compatible loop. The window, approvals, coworker
mode, and event log stay TST Desk's. The agent is the installed ``grok``
binary, spoken to over ACP.

CLI capabilities are not replaced: ``grok``, ``grok -p``, and
``grok agent stdio`` keep working independently. This loop is one more
ACP client, like Zed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, Literal

from .before_files import drop_before
from .clip_text import keep_start
from .config import LoopConfig
from .goal_end import (
    AN_ANSWER,
    NEEDS_USER_NOTE,
    NO_ANSWER,
    STILL_MISSING,
    clean_met,
    not_done_part,
    not_found,
    says_nothing_new,
)
from .grok_acp import (
    AcpClient,
    GrokEngineError,
    find_grok_binary,
    persist_prompt_images,
    pick_permission_option,
    prompt_image_supported,
)
from .grok_home import acp_mcp_servers, media_kind, resolve_workspace_file, sniff_local_url
from .grok_review import (
    grok_ask_again_note,
    grok_before_text,
    grok_changed_later,
    grok_end_check_note,
    grok_first_version,
    grok_met_but_note,
    grok_named_not_done_note,
    grok_not_met_note,
    grok_review_note,
    need_reason,
    need_text,
    read_grok_goal,
    work_changes,
)
from .in_time import in_time
from .local_time import with_sent_note
from .logging import get_logger
from .piece_join import PieceWriter
from .protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    CostUpdate,
    GoalCheck,
    GrokCommand,
    GrokCommands,
    GrokMode,
    GrokPlan,
    GrokPlanEntry,
    GrokPreview,
    TodoLoop,
    ToolCall,
    ToolResult,
    TurnCard,
    TurnComplete,
    TurnFailure,
    TurnNeed,
    TurnOutcome,
    UserTurn,
)
from .provider import ChatMessage, content_as_text
from .quiet_reply import QuietReply
from .reply_sides import SortedReply, sides_of
from .restored_note import restored_note, with_restored_note
from .session import Session
from .store_recovery import keep_damaged
from .todo_loop import MAX_GOAL_ASKS
from .turn_card import make_card
from .turn_owner import owns_request
from .turn_result import Left, left_behind
from .undo_calls import GrokTurn
from .undo_store import Change
from .work_checks import named_files
from .work_points import WorkPoints

log = get_logger("tstd.grok_loop")

# After session/cancel, wait this long for Grok to finish the in-flight
# session/prompt. Computer-use MCP often ignores cancel until a tool
# returns; past this we kill the agent so the next message can run.
PROMPT_CANCEL_GRACE_S = 1.5

#: Answered by Grok, or interrupted: by a Stop, by a message that waits, by a closed chat.
PromptEnd = Literal["answered", "stopped", "followup", "cancelled"]


def grok_argv(binary: Path, *, yolo: bool) -> list[str]:
    """Build the ``grok agent stdio`` argv.

    ``--no-leader`` keeps tools in-process so a sandbox profile (if the
    user set one in Grok config) is not refused. ``--always-approve`` is
    only added when TST Desk skip-all is on — Grok's own deny rules still
    apply.
    """
    argv = [str(binary), "agent"]
    if yolo:
        argv.append("--always-approve")
    argv.extend(["--no-leader", "stdio"])
    return argv


def grok_env() -> dict[str, str]:
    """Environment for the agent process.

    ``TERM_PROGRAM=Grok Desktop`` is the slot the CLI already detects for
    native notifications. ``GROK_ACP_CLIENT`` names the wrapper.
    """
    env = os.environ.copy()
    env.setdefault("TERM_PROGRAM", "Grok Desktop")
    env["GROK_ACP_CLIENT"] = "tst-desk"
    env.setdefault("GROK_DISABLE_AUTOUPDATER", "1")
    from .cu_host import SOCK_ENV

    sock = os.environ.get(SOCK_ENV, "").strip()
    if sock:
        env[SOCK_ENV] = sock
    return env


def _session_id_path(session: Session) -> Path | None:
    persist_dir = getattr(session, "persist_dir", None)
    if persist_dir is None:
        return None
    return Path(persist_dir) / "grok_session_id"


def _load_grok_session_id(session: Session) -> str | None:
    path = _session_id_path(session)
    if path is None or not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as exc:
        keep_damaged(path, "grok", exc)
        return None
    return text or None


def _save_grok_session_id(session: Session, grok_id: str) -> None:
    path = _session_id_path(session)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(grok_id + "\n")
    os.chmod(path, 0o600)


def grok_model_from_payload(payload: dict[str, Any] | None) -> str | None:
    """Pull a model id out of an ACP result or session update.

    Grok puts ``modelId`` on ``_meta`` of session updates; some payloads
    name it at the top level. Empty / missing stays None — the greeting
    must not invent a slug the CLI did not name.
    """
    if not isinstance(payload, dict):
        return None
    candidates: list[Any] = []
    meta = payload.get("_meta")
    if isinstance(meta, dict):
        candidates.extend(meta.get(key) for key in ("modelId", "model_id", "model"))
    update = payload.get("update")
    if isinstance(update, dict):
        nested = grok_model_from_payload(update)
        if nested:
            return nested
    candidates.extend(payload.get(key) for key in ("modelId", "model_id", "currentModelId"))
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _is_command(turn: UserTurn) -> bool:
    """Grok reads what follows a command as its argument, so no note goes with one."""
    return turn.content.startswith("/")


def _block_text(block: dict[str, Any]) -> str:
    """Visible text from one ACP content block. Non-text blocks stay out of chat."""
    kind = str(block.get("type") or "text")
    if kind != "text":
        return ""
    text = block.get("text")
    return text if isinstance(text, str) else ""


def _update_text(update: dict[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return _block_text(content)
    if isinstance(content, list):
        return "".join(_block_text(block) for block in content if isinstance(block, dict))
    return ""


def _is_leaked_tool_json(text: str) -> bool:
    """True when a chunk is a leaked Grok tool-call wrapper payload, not prose or code."""
    stripped = text.strip()
    if not stripped.startswith("{") or not stripped.endswith("}"):
        return False
    return ('"tool_name"' in stripped[:160] and '"tool_input"' in stripped[:240]) or (
        '"is_background"' in stripped[:160] and '"command"' in stripped[:240]
    )


def _visible_delta(previous: str, incoming: str, *, after_tool: bool) -> str:
    """The assistant_delta to emit for this chunk. Empty means drop it.

    Grok often starts a new sentence after a tool without a leading space
    or a newline. Token-level chunks still join unchanged.
    """
    if _is_leaked_tool_json(incoming):
        return ""
    chunk = incoming
    if after_tool and chunk and not chunk.startswith("\n"):
        return "\n\n" + chunk
    if not previous or not chunk:
        return chunk
    if previous[-1].isspace() or chunk[0].isspace():
        return chunk
    if previous[-1] in ".!?:;" and (chunk[0].isupper() or chunk[0] in "\"'"):
        return " " + chunk
    return chunk


def _tool_name(update: dict[str, Any]) -> str:
    """The tool that ran. Grok Build wraps MCP calls in ``use_tool`` with
    ``{"tool_name", "tool_input"}``; unwrap so the timeline, approvals, and
    the computer-use episode see ``computer-use__click``, not the wrapper."""
    inner = _raw_input(update).get("tool_name")
    if isinstance(inner, str) and inner:
        return inner
    for key in ("title", "toolName", "kind", "name"):
        value = update.get(key)
        if isinstance(value, str) and value:
            return value
    return "tool"


def _raw_input(update: dict[str, Any]) -> dict[str, Any]:
    raw = update.get("rawInput") or update.get("raw_input") or update.get("input")
    return raw if isinstance(raw, dict) else {}


def _tool_input(update: dict[str, Any]) -> dict[str, Any]:
    """The tool's arguments; a ``use_tool`` wrapper yields its ``tool_input``."""
    raw = _raw_input(update)
    inner = raw.get("tool_input")
    if isinstance(raw.get("tool_name"), str) and isinstance(inner, dict):
        return inner
    return raw


def _tool_output(update: dict[str, Any]) -> tuple[str, str | None]:
    raw = update.get("rawOutput") or update.get("raw_output") or update.get("output")
    diff: str | None = None
    content = update.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "diff" and isinstance(block.get("diff"), str):
                diff = block["diff"]
            elif isinstance(block.get("text"), str) and not raw:
                raw = block["text"]
    if isinstance(raw, dict):
        text = json_preview(raw)
    elif raw is None:
        text = ""
    else:
        text = str(raw)
    return text, diff


def json_preview(value: dict[str, Any]) -> str:
    try:
        return keep_start(json.dumps(value, indent=2), 8000, "")
    except TypeError:
        return str(value)


def _locations(update: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for loc in update.get("locations") or []:
        if isinstance(loc, dict) and isinstance(loc.get("path"), str):
            found.append(loc["path"])
        elif isinstance(loc, str):
            found.append(loc)
    raw = _tool_input(update)
    for key in ("path", "file_path", "target_file"):
        if isinstance(raw.get(key), str):
            found.append(raw[key])
    return found


def _is_repeat_reply(
    reply: str, *, compares: bool, prev_replies: Sequence[str], notes: Sequence[str]
) -> bool:
    if not (compares and prev_replies):
        return False
    joined_notes = "\n".join(notes)
    return any(says_nothing_new(reply, prior, joined_notes) for prior in prev_replies)


class _PromptStream:
    """Streams one Grok ACP prompt through TD-5607 quiet-reply sorting.

    A single ACP prompt can interleave prose, tool calls, and more prose. Each
    prose run gets its own ``AssistantModel(clean=True)`` + ``SortedReply`` +
    ``PieceWriter`` so ``tool_call`` events close the segment before them and
    the final segment can learn whether files changed before flushing.
    """

    def __init__(
        self,
        session: Session,
        model_fn: Callable[[], str],
        *,
        made: bool,
        repeats: Callable[[str], bool],
    ) -> None:
        self._session = session
        self._model_fn = model_fn
        self._made = made
        self._repeats = repeats
        self.after_tool = False
        self._seg_author: AssistantModel | None = None
        self._seg_pieces: PieceWriter | None = None
        self._seg_sorted: SortedReply | None = None
        self._seg_raw: list[str] = []
        self.last_raw = ""
        self.all_raw: list[str] = []

    async def _open_segment(self) -> None:
        if self._seg_sorted is not None:
            return
        response_id = uuid.uuid4().hex[:12]
        author = AssistantModel(
            session_id=self._session.id,
            tier="brain",
            model=self._model_fn(),
            response_id=response_id,
            clean=True,
            seq=1,
        )
        await self._session.event_log.add(author)
        asked = sides_of(self._session).asked(step=False)
        if self._made:
            asked = replace(asked, made=True)
        quiet = QuietReply(asked)
        self._seg_author = author
        self._seg_pieces = PieceWriter(self._session.event_log)
        self._seg_sorted = SortedReply(self._session, author, quiet, self._repeats)
        self._seg_raw = []

    async def on_text(self, raw: str) -> None:
        previous = "".join(self._seg_raw) if self._seg_sorted is not None else ""
        text = _visible_delta(previous, raw, after_tool=False)
        self.after_tool = False
        if not text:
            return
        await self._open_segment()
        assert self._seg_sorted is not None and self._seg_pieces is not None
        self._seg_raw.append(text)
        self.last_raw = "".join(self._seg_raw)
        await self._seg_sorted.feed(self._seg_pieces, text)
        await _maybe_preview_text(self._session, text)

    async def on_thought(self, text: str) -> None:
        if not text:
            return
        if self._seg_pieces is not None and self._seg_author is not None:
            await self._seg_pieces.write(
                AssistantReasoning(
                    session_id=self._session.id,
                    response_id=self._seg_author.response_id,
                    delta=text,
                    seq=1,
                )
            )
            return
        await self._session.event_log.add(
            AssistantReasoning(session_id=self._session.id, delta=text, seq=1)
        )

    async def on_tool_call(self) -> None:
        await self._close_segment(calls=True, cut=False, changed=False)
        self.last_raw = ""
        self.after_tool = True

    async def finish(self, *, cut: bool = False, changed: bool = False) -> str:
        await self._close_segment(calls=False, cut=cut, changed=changed)
        return self.last_raw or "\n\n".join(self.all_raw)

    async def _close_segment(self, *, calls: bool, cut: bool, changed: bool) -> None:
        if self._seg_sorted is None or self._seg_pieces is None:
            return
        seg_sorted, seg_pieces, seg_raw = (
            self._seg_sorted,
            self._seg_pieces,
            "".join(self._seg_raw),
        )
        self._seg_sorted = None
        self._seg_pieces = None
        self._seg_author = None
        self._seg_raw = []
        if changed:
            seg_sorted.quiet.asked = replace(seg_sorted.quiet.asked, changed=True)
        await seg_sorted.close(seg_pieces, calls=calls, cut=cut)
        await seg_pieces.close()
        if seg_raw:
            self.all_raw.append(seg_raw)
            self._session.conversation.append(
                ChatMessage(
                    role="assistant",
                    content=seg_raw,
                    shown=seg_sorted.less_than(seg_raw),
                    corrects=seg_sorted.corrects,
                )
            )


async def grok_loop(
    session: Session,
    *,
    binary: str = "",
    yolo: bool = False,
    skip_all_fn: Callable[[], bool] | None = None,
    client: AcpClient | None = None,
    cu_command: str | list[str] = "",
    loop: LoopConfig | None = None,
) -> None:
    """Run until the session is cancelled.

    ``client`` is injectable so tests do not spawn a real ``grok``.
    """
    loop_cfg = loop if loop is not None else LoopConfig()
    owned = client is None
    acp = client or AcpClient()
    grok_id: str | None = None
    started = False
    after_tool = False
    current_mode = ""
    current_modes: list[str] = []
    current_model: str | None = None
    image_ok = False
    sides = sides_of(session)
    active_stream: _PromptStream | None = None
    session_cost = 0.0

    async def emit_mode() -> None:
        if not current_mode and not current_model:
            return
        await session.event_log.add(
            GrokMode(
                session_id=session.id,
                mode=current_mode,
                modes=current_modes,
                model=current_model,
                seq=1,
            )
        )

    async def ensure_started() -> None:
        nonlocal grok_id, started, current_model, image_ok
        if started and acp.alive:
            return
        started = False
        if owned:
            path = find_grok_binary(binary)
            try:
                await acp.start(
                    grok_argv(path, yolo=yolo), cwd=session.workspace_path, env=grok_env()
                )
            except GrokEngineError as exc:
                if exc.code != "already_started":
                    raise
        from tstd import __version__

        init = await acp.initialize("tst-desk", __version__)
        image_ok = prompt_image_supported(init if isinstance(init, dict) else {})
        named = grok_model_from_payload(init if isinstance(init, dict) else None)
        if named:
            current_model = named
        resume = _load_grok_session_id(session)
        servers = acp_mcp_servers(cu_command, search_from=session.workspace_path)
        log.info(
            "grok mcp servers",
            extra={
                "extra_fields": {
                    "count": len(servers),
                    "names": [str(item.get("name")) for item in servers],
                    "commands": [Path(str(item.get("command", ""))).name for item in servers],
                }
            },
        )
        grok_id = await acp.session_new(
            session.workspace_path,
            yolo=yolo,
            resume_id=resume,
            mcp_servers=servers,
        )
        _save_grok_session_id(session, grok_id)
        session.grok_acp = acp
        session.grok_session_id = grok_id
        started = True
        await emit_mode()

    ended: set[str] = set()
    renamed: dict[str, str] = {}

    def call_id(of: dict[str, Any], *, begins: bool = True) -> str:
        """The id of Grok's call. One that Grok uses again gets a new id, so a late yes to the
        first call is none to the second (TD-5593)."""
        sent = str(of.get("toolCallId") or of.get("tool_call_id") or "")
        if begins and sent in ended:
            ended.discard(sent)
            renamed[sent] = f"{sent}-{uuid.uuid4().hex[:8]}"
        return renamed.get(sent, sent) or (str(uuid.uuid4()) if begins else "unknown")

    async def on_update(params: dict[str, Any]) -> None:
        nonlocal after_tool, current_model, current_mode, current_modes
        update = params.get("update") if isinstance(params.get("update"), dict) else params
        assert isinstance(update, dict)
        named = grok_model_from_payload(params) or grok_model_from_payload(update)
        if named and named != current_model:
            current_model = named
            await emit_mode()
        kind = str(update.get("sessionUpdate") or update.get("session_update") or "")
        if kind in {"agent_message_chunk", "agent_message"}:
            raw = _update_text(update)
            if active_stream is not None:
                await active_stream.on_text(raw)
                return
            previous = ""
            if session.conversation and session.conversation[-1].role == "assistant":
                previous = content_as_text(session.conversation[-1].content)
            text = _visible_delta(previous, raw, after_tool=after_tool)
            after_tool = False
            if text:
                await session.event_log.add(
                    AssistantDelta(session_id=session.id, delta=text, seq=1)
                )
                _append_assistant(session, text)
                await _maybe_preview_text(session, text)
            return
        if kind in {"agent_thought_chunk", "agent_thought"}:
            text = _update_text(update)
            if text:
                if active_stream is not None:
                    await active_stream.on_thought(text)
                else:
                    await session.event_log.add(
                        AssistantReasoning(session_id=session.id, delta=text, seq=1)
                    )
            return
        if kind == "tool_call":
            if active_stream is not None:
                await active_stream.on_tool_call()
            tool_call_id = call_id(update)
            name = _tool_name(update)
            arguments = _tool_input(update)
            session.record_touched(_locations(update))
            await _maybe_preview_paths(session, _locations(update))
            await session.event_log.add(
                ToolCall(
                    session_id=session.id,
                    tool_call_id=tool_call_id,
                    name=name,
                    arguments=arguments,
                    decision_class="B",
                    seq=1,
                )
            )
            # Same episode tags as the native loop (TD-3407) for the pane
            # glow. The real-display ring is Grok's own tst-cu-mcp child's:
            # it acts, so it knows the display (TD-5226).
            await session.open_cu_session(name, ring=False)
            after_tool = True
            return
        if kind == "tool_call_update":
            tool_call_id = call_id(update, begins=False)
            status = str(update.get("status") or "completed")
            output, diff = _tool_output(update)
            session.record_touched(_locations(update))
            await _maybe_preview_paths(session, _locations(update))
            await _maybe_preview_text(session, output)
            if status in {"completed", "failed"}:
                ended.add(str(update.get("toolCallId") or update.get("tool_call_id") or ""))
                await session.event_log.add(
                    ToolResult(
                        session_id=session.id,
                        tool_call_id=tool_call_id,
                        status="success" if status == "completed" else "error",
                        output=output or status,
                        diff=diff,
                        seq=1,
                    )
                )
                after_tool = True
                if active_stream is not None:
                    active_stream.after_tool = True
            return
        if kind in {"available_commands", "available_commands_update"}:
            raw_cmds = update.get("availableCommands") or update.get("commands") or []
            commands: list[GrokCommand] = []
            if isinstance(raw_cmds, list):
                for item in raw_cmds:
                    if isinstance(item, dict) and item.get("name"):
                        commands.append(
                            GrokCommand(
                                name=str(item["name"]).lstrip("/"),
                                description=str(item.get("description") or ""),
                            )
                        )
            await session.event_log.add(
                GrokCommands(session_id=session.id, commands=commands, seq=1)
            )
            return
        if kind == "plan":
            entries: list[GrokPlanEntry] = []
            raw_entries = update.get("entries") or []
            if isinstance(raw_entries, list):
                for item in raw_entries:
                    if isinstance(item, dict) and item.get("content"):
                        entries.append(
                            GrokPlanEntry(
                                content=str(item["content"]),
                                status=str(item.get("status") or "pending"),
                            )
                        )
            markdown = str(update.get("markdown") or update.get("content") or "")
            await session.event_log.add(
                GrokPlan(session_id=session.id, markdown=markdown, entries=entries, seq=1)
            )
            return
        if kind in {"current_mode_update", "session_mode"}:
            mode = str(update.get("currentModeId") or update.get("mode") or "")
            available = update.get("availableModes") or update.get("modes") or []
            modes = (
                [str(m.get("id") if isinstance(m, dict) else m) for m in available]
                if isinstance(available, list)
                else []
            )
            if mode:
                current_mode = mode
                current_modes = modes
                await emit_mode()
            return

    async def on_permission(params: dict[str, Any]) -> dict[str, Any]:
        tool_call = params.get("toolCall") or params.get("tool_call") or {}
        if not isinstance(tool_call, dict):
            tool_call = {}
        tool_call_id = call_id(tool_call)
        name = _tool_name(tool_call)
        arguments = _tool_input(tool_call)
        raw_options = params.get("options")
        option_dicts = (
            [o for o in raw_options if isinstance(o, dict)] if isinstance(raw_options, list) else []
        )
        if yolo or (skip_all_fn is not None and skip_all_fn()):
            chosen = pick_permission_option(option_dicts, approved=True)
            return {"outcome": {"outcome": "selected", "optionId": chosen.get("optionId")}}
        title = str(tool_call.get("title") or name)
        outcome = await session.request_acp_approval(
            tool_call_id,
            name,
            arguments,
            summary=title,
            reason="Grok agent requested approval before running this tool",
        )
        chosen = pick_permission_option(option_dicts, approved=outcome.approved)
        if outcome.approved:
            return {"outcome": {"outcome": "selected", "optionId": chosen.get("optionId")}}
        return {"outcome": {"outcome": "selected", "optionId": chosen.get("optionId")}}

    async def run_prompt(
        text: str,
        images: list[tuple[str, bytes, str]] | None = None,
        files: list[tuple[str, str, str]] | None = None,
    ) -> tuple[PromptEnd, dict[str, Any]]:
        """Send Grok one prompt and wait for its end: how it ended, and what Grok says of it.
        A Stop, a closed chat and a message that waits each interrupt it."""
        nonlocal grok_id, started
        assert grok_id is not None
        prompt_kwargs: dict[str, Any] = {}
        if files:
            prompt_kwargs["files"] = files
        prompt_task = asyncio.create_task(acp.prompt(grok_id, text, images, **prompt_kwargs))
        followup = False
        stopped = False
        while not prompt_task.done():
            followup = session.pending_user_messages > 0
            stopped = session.stop_turn_requested and not session.cancel_requested
            if session.cancel_requested or stopped or followup:
                await _interrupt_prompt(
                    acp,
                    prompt_task,
                    grok_id,
                    kill=owned,
                )
                if owned and not acp.alive:
                    started = False
                    grok_id = None
                break
            await asyncio.sleep(0.05)
        if session.cancel_requested:
            return "cancelled", {}
        if stopped or session.stop_turn_requested:
            return "stopped", {}
        if followup:
            return "followup", {}
        return "answered", {} if prompt_task.cancelled() else await prompt_task

    async def send_prompt(
        points: WorkPoints,
        text: str,
        *,
        images: list[tuple[str, bytes, str]] | None = None,
        files: list[tuple[str, str, str]] | None = None,
        made: bool = False,
        repeats: Callable[[str], bool] | None = None,
    ) -> tuple[PromptEnd, dict[str, Any], str, str | None, list[Change]]:
        """Run one Grok prompt inside its own ``GrokTurn`` and ``_PromptStream``."""
        nonlocal active_stream
        covered = GrokTurn(session)
        if session.undo is not None:
            await session.undo.ready()
        before_pt = await points.take()
        await covered.begins()
        stream = _PromptStream(
            session,
            lambda: current_model or "grok",
            made=made,
            repeats=repeats or (lambda _text: False),
        )
        active_stream = stream
        try:
            try:
                prompt_end, result = await run_prompt(text, images, files)
            finally:
                covered.over()
        except BaseException:
            active_stream = None
            await stream.finish(cut=True, changed=False)
            raise
        if prompt_end != "answered":
            raw_reply = await stream.finish(cut=True, changed=False)
            active_stream = None
            return prompt_end, result, raw_reply, None, []
        after_pt = await points.take()
        changes = await work_changes(session, points, before_pt, after_pt)
        raw_reply = await stream.finish(cut=False, changed=bool(changes))
        active_stream = None
        return prompt_end, result, raw_reply, after_pt, changes

    acp.on_update(on_update)
    acp.on_permission(on_permission)

    try:
        while not session.cancel_requested:
            queued = await session.wait_for_user_message()
            if queued is None:
                break
            # A stop from the previous turn must not abort this one; one that
            # came while this message was on its way does.
            session.take_up_turn()
            # TD-5118: only --on-ask reaches a Grok turn; the daemon refuses
            # rules there, since Grok's own tools never meet TST Desk's policy.
            session.run_permissions = queued.run_permissions
            user_content = queued.display
            turn_id = queued.id
            turn_start = time.time()
            session.conversation.append(ChatMessage(role="user", content=user_content))
            put_back = await asyncio.to_thread(
                restored_note, session.event_log.all_events, session.workspace_path, _is_command
            )
            user_event = await session.event_log.add(
                UserTurn(
                    session_id=session.id,
                    turn_id=turn_id,
                    content=user_content,
                    run_permissions=queued.run_permissions,
                    line_comments=queued.line_comments,
                    seq=1,
                )
            )
            await session.conversation_changed()
            # TD-5155: the turn is on disk, so the queue file lets it go.
            await session.user_turn_logged(queued)
            points = WorkPoints(session)
            try:
                await ensure_started()
                images = list(session.pending_images)
                session.pending_images = []
                prompt_text = queued.prompt_text
                prompt_images: list[tuple[str, bytes, str]] | None = images
                files: list[tuple[str, str, str]] | None = None
                # Grok 1.0.13 drops ACP image blocks (image: false). Write
                # them into the workspace and pass a resource_link so the
                # agent can Read the file instead of crashing the NDJSON
                # reader on the echoed base64 line.
                if images and not image_ok:
                    saved = persist_prompt_images(session.workspace_path, session.id, images)
                    notes = "\n".join(
                        f"--- attached image: {name} ({media}) at {rel} ---"
                        for name, rel, media, _uri in saved
                    )
                    prompt_text = f"{user_content}\n\n{notes}" if user_content else notes
                    files = [(name, uri, media) for name, _rel, media, uri in saved]
                    prompt_images = None
                # TD-5534. Not after a command: Grok reads what follows as its argument.
                if queued.sent is not None and not prompt_text.startswith("/"):
                    prompt_text = with_sent_note(prompt_text, queued.sent)
                if not prompt_text.startswith("/"):
                    prompt_text = with_restored_note(prompt_text, put_back)

                prompt_end, result, raw_reply, after_initial, first_changes = await send_prompt(
                    points,
                    prompt_text,
                    images=prompt_images,
                    files=files,
                )
                if prompt_end == "cancelled":
                    break
                if prompt_end == "stopped":
                    await session.event_log.add(
                        TurnComplete(
                            session_id=session.id,
                            tokens=0,
                            cost=0,
                            tier="brain",
                            duration=time.time() - turn_start,
                            failed=False,
                            error_code="stopped",
                            seq=1,
                        )
                    )
                    session.acknowledge_stop_turn()
                    await session.close_cu_session()
                    continue
                if prompt_end == "followup":
                    # Do not emit turn_complete: the next queued message is
                    # the interruption and must start a new prompt. The
                    # interrupted turn's computer-use episode is over.
                    await session.close_cu_session()
                    continue

                total_tokens, total_cost = _usage_from_result(result)
                is_command = user_content.startswith("/") or queued.prompt_text.startswith("/")
                may_review = (
                    not is_command
                    and owns_request(session)
                    and loop_cfg.enforcement in ("enforce", "end_check")
                )

                if not may_review or not first_changes:
                    session_cost += total_cost
                    await session.event_log.add(
                        CostUpdate(
                            session_id=session.id,
                            turn_cost=total_cost,
                            session_cost=session_cost,
                            total_cost=session_cost,
                            seq=1,
                        )
                    )
                    await session.event_log.add(
                        TurnComplete(
                            session_id=session.id,
                            tokens=total_tokens,
                            cost=total_cost,
                            tier="brain",
                            duration=time.time() - turn_start,
                            seq=1,
                        )
                    )
                    await session.close_cu_session()
                    await session.conversation_changed()
                    continue

                # TD-5604: Grok changed project files — send review follow-up
                # prompts up to loop.review_rounds until Goal: met (or no
                # changes / Stop / cut), never stopping early for progress.
                compares = loop_cfg.enforcement == "enforce" and loop_cfg.review == "punch_list"
                round_limit = 1 if loop_cfg.enforcement == "end_check" else loop_cfg.review_rounds
                first_point = after_initial
                prev_look_point: str | None = None
                cur_look_point: str | None = after_initial
                prev_replies: list[str] = [raw_reply] if raw_reply.strip() else []
                notes_sent: list[str] = []
                review_round = 0
                outcome: TurnOutcome | None = None
                needs: list[TurnNeed] = []
                last_goal: GoalCheck | None = None
                next_note: str | None = None
                next_is_new_round = True
                goal_asks = 0
                asked_met_but = False
                asked_named = False
                interrupted_end: PromptEnd | None = None

                try:
                    while True:
                        if next_is_new_round:
                            review_round += 1
                            goal_asks = 0
                            asked_met_but = False
                            asked_named = False
                            if next_note is None:
                                if loop_cfg.enforcement == "end_check":
                                    note = grok_end_check_note(loop_cfg.review)
                                else:
                                    changed_note = ""
                                    if review_round >= 2 and loop_cfg.review != "basic":
                                        changed_note = await grok_before_text(
                                            session, points, prev_look_point, cur_look_point
                                        )
                                    note = grok_review_note(
                                        review_round,
                                        loop_cfg.review,
                                        changed=changed_note,
                                        compares=compares,
                                        replied=sides.answered,
                                    )
                            else:
                                note = next_note
                                next_note = None
                            first_files = (
                                await grok_first_version(session, first_changes, user_event.seq)
                                if review_round == 1
                                else []
                            )
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_started",
                                    round=review_round,
                                    round_limit=round_limit,
                                    asks_goal=compares,
                                    result=first_files,
                                    seq=1,
                                )
                            )
                            prev_look_point = cur_look_point
                        else:
                            assert next_note is not None
                            note = next_note
                            next_note = None

                        notes_sent.append(note)
                        session.conversation.append(
                            ChatMessage(role="user", content=note, check=True)
                        )

                        repeat_fn = partial(
                            _is_repeat_reply,
                            compares=compares,
                            prev_replies=tuple(prev_replies),
                            notes=tuple(notes_sent),
                        )
                        try:
                            r_end, r_result, r_raw, r_after_pt, r_changes = await send_prompt(
                                points,
                                note,
                                made=True,
                                repeats=repeat_fn,
                            )
                        except GrokEngineError as exc:
                            if owned and not acp.alive:
                                started = False
                                grok_id = None
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_unchecked",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "unchecked"
                            needs = [
                                TurnNeed(
                                    kind="unclear",
                                    text=need_text(NO_ANSWER),
                                    reason=need_reason(exc.message),
                                )
                            ]
                            break

                        r_tokens, r_cost = _usage_from_result(r_result)
                        total_tokens += r_tokens
                        total_cost += r_cost

                        if r_end != "answered":
                            interrupted_end = r_end
                            break

                        if r_after_pt is not None:
                            cur_look_point = r_after_pt
                        if r_raw.strip() and not repeat_fn(r_raw):
                            prev_replies.append(r_raw)

                        at_limit = round_limit > 0 and review_round >= round_limit

                        if loop_cfg.enforcement == "end_check" or not compares:
                            if r_changes:
                                if not at_limit:
                                    next_is_new_round = True
                                    continue
                                await session.event_log.add(
                                    TodoLoop(
                                        session_id=session.id,
                                        kind="review_limit",
                                        round=review_round,
                                        round_limit=round_limit,
                                        seq=1,
                                    )
                                )
                                outcome = "unchecked"
                                needs = [
                                    TurnNeed(
                                        kind="changed",
                                        text=named_files([c.path for c in r_changes], 200)
                                        or "the project folder",
                                    )
                                ]
                                break
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_clean",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "checked"
                            break

                        if r_changes:
                            if not at_limit:
                                next_is_new_round = True
                                continue
                            said = await read_grok_goal(session, r_raw)
                            if said is not None and said.state == "needs_user":
                                last_goal = GoalCheck(
                                    session_id=session.id,
                                    scope="goal",
                                    answer="needs_user",
                                    reason=need_reason(said.what),
                                    waits=said.waits,
                                    seq=1,
                                )
                                await session.event_log.add(last_goal)
                                await session.event_log.add(
                                    TodoLoop(
                                        session_id=session.id,
                                        kind="review_limit",
                                        round=review_round,
                                        round_limit=round_limit,
                                        seq=1,
                                    )
                                )
                                outcome = "needs_you"
                                needs = (
                                    []
                                    if said.waits
                                    else [
                                        TurnNeed(
                                            kind="blocked",
                                            text=need_text(said.what or AN_ANSWER),
                                            reason=NEEDS_USER_NOTE,
                                        )
                                    ]
                                )
                                break
                            if said is not None and said.state == "not_met":
                                last_goal = GoalCheck(
                                    session_id=session.id,
                                    scope="goal",
                                    answer="not_closer",
                                    reason=need_reason(said.what),
                                    seq=1,
                                )
                                await session.event_log.add(last_goal)
                                await session.event_log.add(
                                    TodoLoop(
                                        session_id=session.id,
                                        kind="review_limit",
                                        round=review_round,
                                        round_limit=round_limit,
                                        seq=1,
                                    )
                                )
                                outcome = "needs_you"
                                needs = [
                                    TurnNeed(
                                        kind="open",
                                        text=need_text(said.what or STILL_MISSING),
                                    )
                                ]
                                break
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_limit",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "unchecked"
                            needs = [
                                TurnNeed(
                                    kind="changed",
                                    text=named_files([c.path for c in r_changes], 200)
                                    or "the project folder",
                                )
                            ]
                            break

                        # No files changed in this prompt — read Grok's goal answer.
                        if not r_raw.strip():
                            last_goal = GoalCheck(
                                session_id=session.id,
                                scope="goal",
                                answer="unanswered",
                                seq=1,
                            )
                            await session.event_log.add(last_goal)
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_unchecked",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "unchecked"
                            needs = [TurnNeed(kind="unclear", text=need_text(NO_ANSWER))]
                            break

                        said = await read_grok_goal(session, r_raw)
                        also = not_done_part(r_raw)

                        if said is not None and clean_met(said, r_raw):
                            last_goal = GoalCheck(
                                session_id=session.id,
                                scope="goal",
                                answer="closer",
                                seq=1,
                            )
                            await session.event_log.add(last_goal)
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_clean",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "checked"
                            break

                        if said is not None and said.state == "needs_user":
                            last_goal = GoalCheck(
                                session_id=session.id,
                                scope="goal",
                                answer="needs_user",
                                reason=need_reason(said.what),
                                waits=said.waits,
                                seq=1,
                            )
                            await session.event_log.add(last_goal)
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_clean",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "needs_you"
                            needs = (
                                []
                                if said.waits
                                else [
                                    TurnNeed(
                                        kind="blocked",
                                        text=need_text(said.what or AN_ANSWER),
                                        reason=NEEDS_USER_NOTE,
                                    )
                                ]
                            )
                            break

                        if said is not None and said.state == "not_met":
                            last_goal = GoalCheck(
                                session_id=session.id,
                                scope="goal",
                                answer="not_closer",
                                reason=need_reason(said.what),
                                seq=1,
                            )
                            await session.event_log.add(last_goal)
                            if not at_limit:
                                next_note = grok_not_met_note(
                                    review_round + 1,
                                    said.what,
                                    replied=sides.answered,
                                )
                                next_is_new_round = True
                                continue
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_limit",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "needs_you"
                            needs = [
                                TurnNeed(
                                    kind="open",
                                    text=need_text(said.what or STILL_MISSING),
                                )
                            ]
                            break

                        if said is not None and said.state == "met":
                            if not asked_met_but and not at_limit:
                                asked_met_but = True
                                next_note = grok_met_but_note(said, not_done=also)
                                next_is_new_round = False
                                continue
                            why = not_found(said) if said.gone else (said.what or also or "")
                            last_goal = GoalCheck(
                                session_id=session.id,
                                scope="goal",
                                answer="not_sure",
                                reason=need_reason(why),
                                seq=1,
                            )
                            await session.event_log.add(last_goal)
                            await session.event_log.add(
                                TodoLoop(
                                    session_id=session.id,
                                    kind="review_unchecked",
                                    round=review_round,
                                    round_limit=round_limit,
                                    seq=1,
                                )
                            )
                            outcome = "unchecked"
                            needs = [TurnNeed(kind="unclear", text=need_text(why or NO_ANSWER))]
                            break

                        # No goal line was written.
                        if also and not asked_named:
                            asked_named = True
                            next_note = grok_named_not_done_note(also)
                            next_is_new_round = False
                            continue
                        if goal_asks < MAX_GOAL_ASKS:
                            goal_asks += 1
                            next_note = grok_ask_again_note(replied=sides.answered)
                            next_is_new_round = False
                            continue
                        last_goal = GoalCheck(
                            session_id=session.id,
                            scope="goal",
                            answer="not_closer" if also else "unanswered",
                            reason=need_reason(also) if also else None,
                            seq=1,
                        )
                        await session.event_log.add(last_goal)
                        await session.event_log.add(
                            TodoLoop(
                                session_id=session.id,
                                kind="review_unchecked",
                                round=review_round,
                                round_limit=round_limit,
                                seq=1,
                            )
                        )
                        outcome = "unchecked"
                        needs = [TurnNeed(kind="unclear", text=need_text(also or NO_ANSWER))]
                        break

                    if interrupted_end == "cancelled":
                        break
                    if interrupted_end == "stopped":
                        if (
                            session.conversation
                            and session.conversation[-1].role == "user"
                            and session.conversation[-1].check
                        ):
                            session.conversation.pop()
                        card: TurnCard | None = None
                        left = Left()
                        if session.good_enough:
                            now_pt = await points.take()
                            later_line = await grok_changed_later(
                                session, points, first_point, now_pt
                            )
                            card = TurnCard(state="unchecked", line=later_line)
                            left = await left_behind(session)
                        if total_tokens or total_cost:
                            session_cost += total_cost
                            await session.event_log.add(
                                CostUpdate(
                                    session_id=session.id,
                                    turn_cost=total_cost,
                                    session_cost=session_cost,
                                    total_cost=session_cost,
                                    seq=1,
                                )
                            )
                        await session.event_log.add(
                            TurnComplete(
                                session_id=session.id,
                                tokens=total_tokens,
                                cost=total_cost,
                                tier="brain",
                                duration=time.time() - turn_start,
                                failed=False,
                                error_code="stopped",
                                card=card,
                                **left.fields(),
                                seq=1,
                            )
                        )
                        session.acknowledge_stop_turn()
                        await session.close_cu_session()
                        await session.conversation_changed()
                        continue
                    if interrupted_end == "followup":
                        if (
                            session.conversation
                            and session.conversation[-1].role == "user"
                            and session.conversation[-1].check
                        ):
                            session.conversation.pop()
                        if total_tokens or total_cost:
                            session_cost += total_cost
                            await session.event_log.add(
                                CostUpdate(
                                    session_id=session.id,
                                    turn_cost=total_cost,
                                    session_cost=session_cost,
                                    total_cost=session_cost,
                                    seq=1,
                                )
                            )
                        await session.close_cu_session()
                        await session.conversation_changed()
                        continue

                    card = make_card(
                        outcome,
                        needs,
                        [],
                        goal=last_goal,
                        wakes=False,
                        answered=sides.answered,
                    )
                    left = await left_behind(session)
                    session_cost += total_cost
                    await session.event_log.add(
                        CostUpdate(
                            session_id=session.id,
                            turn_cost=total_cost,
                            session_cost=session_cost,
                            total_cost=session_cost,
                            seq=1,
                        )
                    )
                    await session.event_log.add(
                        TurnComplete(
                            session_id=session.id,
                            tokens=total_tokens,
                            cost=total_cost,
                            tier="brain",
                            duration=time.time() - turn_start,
                            outcome=outcome,
                            needs=needs,
                            card=card,
                            **left.fields(),
                            seq=1,
                        )
                    )
                    await session.close_cu_session()
                    await session.conversation_changed()
                finally:
                    await drop_before(session)
            except GrokEngineError as exc:
                await _fail_turn(session, turn_start, exc)
    finally:
        await session.close_cu_session()
        session.grok_acp = None
        if owned:
            await acp.close()
        if session.cancel_requested and grok_id is not None:
            with contextlib.suppress(GrokEngineError):
                await acp.cancel(grok_id)


async def _interrupt_prompt(
    acp: AcpClient,
    prompt_task: asyncio.Task[Any],
    grok_id: str | None,
    *,
    kill: bool,
) -> None:
    """Ask Grok to abort the current prompt; kill the process if it will not."""
    if grok_id is not None:
        with contextlib.suppress(GrokEngineError):
            await acp.cancel(grok_id)
    try:
        await in_time(prompt_task, timeout=PROMPT_CANCEL_GRACE_S)
        return
    except TimeoutError:
        prompt_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, GrokEngineError):
            await prompt_task
    except (asyncio.CancelledError, GrokEngineError):
        return
    if kill:
        await acp.close()


def _usage_from_result(result: dict[str, Any]) -> tuple[int, float]:
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    assert isinstance(usage, dict)
    tokens = 0
    for key in ("total_tokens", "totalTokens", "input_tokens", "inputTokens"):
        value = usage.get(key)
        if isinstance(value, int):
            tokens = max(tokens, value)
    cost = 0.0
    for key in ("total_cost_usd", "costUSD", "cost"):
        value = usage.get(key) if usage else result.get(key)
        if isinstance(value, (int, float)):
            cost = float(value)
            break
    return tokens, cost


async def _maybe_preview_text(session: Session, text: str) -> None:
    url = sniff_local_url(text)
    if url:
        await session.event_log.add(
            GrokPreview(
                session_id=session.id,
                kind="url",
                url=url,
                title=url,
                seq=1,
            )
        )
        return
    for raw in text.split():
        kind = media_kind(raw.strip("\"'"))
        if kind:
            await _maybe_preview_paths(session, [raw.strip("\"'")])


async def _maybe_preview_paths(session: Session, paths: list[str]) -> None:
    for raw in paths:
        kind = media_kind(raw)
        if kind is None:
            continue
        resolved = resolve_workspace_file(session.workspace_path, raw)
        if resolved is None:
            continue
        preview_kind: str = kind
        await session.event_log.add(
            GrokPreview(
                session_id=session.id,
                kind=preview_kind,  # type: ignore[arg-type]
                path=str(resolved),
                title=resolved.name,
                seq=1,
            )
        )


def _append_assistant(session: Session, text: str) -> None:
    if session.conversation and session.conversation[-1].role == "assistant":
        last = session.conversation[-1]
        # Resumed multimodal messages retain their non-text parts and metadata.
        if isinstance(last.content, list):
            last.content = [*last.content, {"type": "text", "text": text}]
        else:
            last.content = (last.content or "") + text
    else:
        session.conversation.append(ChatMessage(role="assistant", content=text))


async def _fail_turn(session: Session, turn_start: float, exc: GrokEngineError) -> None:
    # Engine faults end the turn, with their reason on its end (TD-5530). They
    # are not assistant prose — putting them in assistant_delta is what printed
    # "ACP client already started" in the chat bubble — and not an error event
    # beside it either, which was a second pop-up about the same thing.
    await session.conversation_changed()
    await session.event_log.add(
        TurnComplete(
            session_id=session.id,
            tokens=0,
            cost=0.0,
            tier="brain",
            duration=time.time() - turn_start,
            failed=True,
            error_code=exc.code,
            failure=TurnFailure(detail=exc.message),
            seq=1,
        )
    )
    await session.close_cu_session()
    log.warning(
        "grok turn failed",
        extra={"extra_fields": {"session_id": session.id, "code": exc.code}},
    )
