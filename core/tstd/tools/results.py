"""Result types and output truncation for tool dispatch.

Split out of ``dispatch.py`` (TD-705) so the dispatcher stays focused on
the dispatch pipeline.  ``dispatch`` re-imports these names, so existing
import paths keep working.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from ..autonomy import DecisionClass, Notice
from ..clip_text import keep_start
from ..protocol import AfterWriteRun, WorkerStep
from ..valid_text import valid_text

# ── Result types ────────────────────────────────────────────────────────

#: The code of a call that never ran, because Stop came before it (TD-5574).
TURN_STOPPED = "turn_stopped"


@dataclass(frozen=True)
class ToolImage:
    """One image a tool result hands the model (TD-5130).

    ``mime`` is a type a vision endpoint takes (PNG, JPEG, GIF, WebP),
    found from the bytes, never from a file name.
    """

    mime: str
    data: bytes


@dataclass
class ToolResult:
    """The result of executing a tool call.

    Attributes:
        tool_call_id: Matches the tool call's ID from the model.
        name: The tool name.
        status: ``success`` or ``error``.
        output: Text output (or error message).
        truncated: Whether the output was truncated to the cap.
        error_code: For ``error`` status, a machine-readable code.
        decision_class: Class assigned by the decision classifier (TD-702).
        checkpoint_commit: SHA of the checkpoint commit for this call
            (TD-705); ``None`` for reads and non-checkpointed writes.
        checkpoint_notice: One-time degradation notice from the
            checkpointer, surfaced to the user as an event (TD-705).
        memory_notice: One-time notice that a memory write has no
            commit (non-git workspace, TD-2104).
        diff: Unified diff of what the write changed (TD-604), for
            display; ``None`` for reads and non-diffable writes.
        image_png: Screenshot bytes for the model as a vision part
            (TD-1729). Never duplicated into ``output`` as base64 text.
        images: Images a handler returned for the model, such as a file
            ``fs_read`` opened (TD-5130). Vision parts after the text, like
            ``image_png``, and never part of ``output`` or an event.
        verification: Actuation verification status (TD-709, dev) —
            ``verified`` / ``refuted`` / ``unavailable``; ``None`` when
            no verifier is wired or the tool does not actuate.
        allowed_by: The read-only shell list entries that let the call
            run without asking (TD-5103); empty when anything else decided.
        transcript: A ``delegate`` worker's steps (TD-5117), for display
            on the event only; never part of ``output``.
        hooks: The after-write hooks that ran on the write's files
            (TD-5135), for the step timeline. What they report to the
            model is already in ``output``.
        check_code: How the check that the call was ended, for a tool that knows
            (TD-5590): 0 when it passed, any other number when it failed. ``None``
            is a call that worked, as before. ``shell`` has its exit code in ``output``.
    """

    tool_call_id: str
    name: str
    status: Literal["success", "error"]
    output: str
    truncated: bool = False
    error_code: str | None = None
    # Decision class assigned by the classifier chokepoint (TD-702).
    decision_class: DecisionClass | None = None
    checkpoint_commit: str | None = None
    checkpoint_notice: Notice | None = None
    memory_notice: Notice | None = None
    diff: str | None = None
    image_png: bytes | None = None
    images: tuple[ToolImage, ...] = ()
    verification: str | None = None
    allowed_by: tuple[str, ...] = ()
    transcript: tuple[WorkerStep, ...] = ()
    hooks: tuple[AfterWriteRun, ...] = ()
    check_code: int | None = None

    def __post_init__(self) -> None:
        # A file name or a server's answer can hold half a character, which
        # neither the model's request nor the chat's files can (TD-5569).
        self.output = valid_text(self.output)


@dataclass(frozen=True)
class HandlerOutput:
    """A handler's text plus extras that are not text (TD-5117, TD-5130).

    ``text`` is what the model gets, capped like any output. The
    ``transcript`` goes on the ``tool_result`` event for the window and
    never into the conversation. ``images`` go to the model as vision
    parts after the text, and never onto an event or into a log.
    ``check_code`` is :attr:`ToolResult.check_code`.
    """

    text: str
    transcript: tuple[WorkerStep, ...] = ()
    images: tuple[ToolImage, ...] = ()
    check_code: int | None = None


class HandlerRefusal(Exception):
    """The handler refused after classification, with a typed error code.

    Used by desktop computer-use (focus mismatch, kill-switch, E20) so
    dispatch can return ``error_code`` without treating the refusal as a
    crashed handler. ``transcript`` is what a ``delegate`` child did before
    the refusal, kept for the window (TD-5160).
    """

    def __init__(self, code: str, message: str, transcript: tuple[WorkerStep, ...] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.transcript = transcript


class HandlerFailed(Exception):
    """A handler crashed after doing visible work (TD-5160).

    Dispatch reports it like any crash (``handler_error``, the original
    message) and puts ``transcript`` on the result, so a ``delegate``
    child's writes and commands stay viewable when it ends on an error.
    """

    def __init__(self, error: Exception, transcript: tuple[WorkerStep, ...]) -> None:
        super().__init__(str(error))
        self.transcript = transcript


@dataclass
class ValidationError:
    """Arguments failed validation against the tool's schema.

    Returned to the model so it can correct itself.
    """

    tool_call_id: str
    name: str
    message: str


# ── Truncation ──────────────────────────────────────────────────────────

# Historical ceiling. A large window still uses it unchanged (TD-4839);
# the loop lowers ``ToolDispatcher.max_result_chars`` per call when the
# tier's remaining window is smaller. Shared with the cap so the two
# cannot drift.
DEFAULT_MAX_RESULT_CHARS = 50_000

_CALL_RESULT_CHARS: ContextVar[int] = ContextVar(
    "call_result_chars", default=DEFAULT_MAX_RESULT_CHARS
)


def call_result_chars() -> int:
    """The result cap of the call whose handler is running (0: none).

    For a handler that shortens its own text better than :func:`truncate_output`
    can, which keeps only the start (TD-5499).
    """
    return _CALL_RESULT_CHARS.get()


@contextmanager
def result_cap(max_chars: int) -> Iterator[None]:
    """Run a handler under *max_chars*; the dispatcher that runs it says how many."""
    token = _CALL_RESULT_CHARS.set(max_chars)
    try:
        yield
    finally:
        _CALL_RESULT_CHARS.reset(token)


_TRUNCATION_MARKER = "\n\n┈─[truncated — results exceed output cap]─┈"
# fs_read already pages with offset/limit. The generic marker tells the
# model the cap was hit and nothing about how to continue, which is how
# a truncated read got re-requested in full.
_READ_TRUNCATION_MARKER = "\n\n[truncated — read with offset/limit to get the rest]"


def truncate_output(
    output: str, max_chars: int, *, tool_name: str | None = None
) -> tuple[str, bool]:
    """Truncate *output* to *max_chars* with a visible truncation marker.

    Returns the (possibly truncated) text and a ``truncated`` flag.
    ``tool_name`` is keyword-only so existing positional callers keep
    the generic marker. Only ``fs_read`` gets the offset/limit hint.
    """
    if not max_chars or len(output) <= max_chars:
        return output, False
    marker = _READ_TRUNCATION_MARKER if tool_name == "fs_read" else _TRUNCATION_MARKER
    keep = max(0, max_chars - len(marker))
    if keep <= 0:
        return marker[:max_chars], True
    return keep_start(output, keep, "") + marker, True
