"""Typed protocol messages exchanged between the shell and the daemon.

Every message has a discriminated `type` field. Client→daemon messages
are `ClientMessage`; daemon→client events are `DaemonEvent` and carry a
monotonic `seq` scoped to the session.

Field naming is snake_case on the wire in both Python and TypeScript
(see DECISIONS.md 2026-08-12 TD-204 §1).
"""

from __future__ import annotations

import contextlib
import hmac
import json
import secrets
import string
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Generic, Literal, TypeVar, cast, get_args

from pydantic import (
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_core import PydanticSerializationError, SchemaValidator, core_schema

from .approval_record import ApprovalResult
from .attachments import AttachmentLimits
from .audit_wire import MAX_PAGE_SIZE, AuditChainCheck, AuditFilters, AuditRow
from .autonomy.charter import Charter
from .config_editor_wire import ConfigEdit, ConfigModelDef
from .effort import LEGACY_ULTRACODE, EffortLevel
from .form_refusal import field_reasons
from .late_model import BaseModel
from .logging import redact_secrets, redact_structure
from .reveal import reveal
from .router import TierName
from .valid_text import valid_json, valid_structure

# Current protocol version
PROTOCOL_VERSION = 1
MIN_PROTOCOL_VERSION = 1

# Token length in bytes (64 hex chars)
_TOKEN_BYTES = 32


class HandshakeError(Exception):
    """Raised when a handshake fails. Carries a typed error code.

    ``fields`` says why each field was refused, when the message was a form
    (TD-5537).
    """

    def __init__(self, code: str, message: str, fields: dict[str, str] | None = None) -> None:
        self.code = code
        self.message = message
        self.fields = fields
        super().__init__(f"{code}: {message}")


# ── Handshake helpers ──────────────────────────────────────────────────


def generate_token() -> str:
    """Generate a random hex auth token."""
    return secrets.token_hex(_TOKEN_BYTES)


def validate_version(version: int) -> None:
    """Check that the client's protocol version is compatible.

    Raises:
        HandshakeError: If the version is incompatible.
    """
    if version < MIN_PROTOCOL_VERSION:
        raise HandshakeError(
            "version_unsupported",
            f"Protocol version {version} is too old. "
            f"Minimum supported: {MIN_PROTOCOL_VERSION}. "
            f"Current: {PROTOCOL_VERSION}. "
            f"Please upgrade your client.",
        )
    if version > PROTOCOL_VERSION:
        raise HandshakeError(
            "version_unsupported",
            f"Protocol version {version} is too new. "
            f"Server supports: {PROTOCOL_VERSION}. "
            f"Please upgrade the daemon.",
        )


def validate_token(provided: str, expected: str) -> None:
    """Check that the client's token matches the server's.

    Compared in constant time on UTF-8 bytes: the token is the only
    credential on the loopback socket, so a timing side channel is a
    remote-local concern, but ``!=`` on a secret is never the right
    habit. Bytes comparison also keeps a non-ASCII ``provided`` from
    raising ``TypeError`` instead of failing the handshake cleanly.

    Raises:
        HandshakeError: If the token is invalid.
    """
    if not hmac.compare_digest(provided.encode(), expected.encode()):
        raise HandshakeError(
            "auth_failed",
            "Invalid auth token. Check the token in the port file and try again.",
        )


# ── Base classes ───────────────────────────────────────────────────────


class ClientMessage(BaseModel):
    """Base class for client→daemon messages."""

    type: str


#: @omits ts
class DaemonEvent(BaseModel):
    """Base class for daemon→client events. Carries a session-scoped seq.

    ``ts`` (TD-5457) is when the session's event log took the event, in
    Unix seconds. It travels with the event to disk and in every replay, so
    a window shows when a message happened rather than when it was opened.
    ``None`` for events logged before it existed, and for events that never
    go through a session's log.
    """

    type: str
    seq: int = Field(gt=0, description="Monotonic per-session event sequence")
    #: When the session's event log took it, Unix seconds (TD-5457). Kept on disk and in
    #: every replay; None or absent for an event logged before the daemon stamped them.
    ts: float | None = Field(default=None, description="When the session log took it, Unix seconds")

    @model_serializer(mode="wrap")
    def _leave_out_unset_ts(self, handler: SerializerFunctionWrapHandler) -> Any:
        """An event with no ``ts`` goes out exactly as it did before TD-5457."""
        data = handler(self)
        if isinstance(data, dict) and data.get("ts") is None:
            data.pop("ts", None)
        return data

    def model_dump_json(self, **kwargs: Any) -> str:
        """The event as JSON text. A half character in it (a file's name, a title
        of an earlier version) goes out as U+FFFD, not as an error (TD-5569)."""
        try:
            return super().model_dump_json(**kwargs)
        except PydanticSerializationError:
            return json.dumps(valid_structure(self.model_dump(mode="json")), ensure_ascii=False)


# ── Client → Daemon ────────────────────────────────────────────────────


#: @guide Opening handshake: auth token plus protocol version.
class Hello(ClientMessage):
    """Opening handshake: token + protocol version.

    ``features`` (TD-5015) is what the client opts into. ``"machines"``
    makes a loopback or phone connection a *viewer*: its session lists
    carry other computers' rows and it gets ``machine_list``.
    ``"bridge"`` is what a hub sends when it dials another computer; it
    makes the connection a machine peer. ``"history"`` (TD-5201) asks
    attach to send ``conversation_history`` after ``log_trimmed``: a
    window rebuilds chats from it, a text stream has no use for it.
    Unknown names are ignored, so an old daemon ignores the whole field.
    """

    type: Literal["hello"] = "hello"
    token: str = Field(min_length=1)
    version: int = Field(ge=0, description="Validated by validate_hello()")
    #: Opt-ins (TD-5015, max 8). ``"machines"`` makes this connection a viewer: its
    #: session_list also carries other computers' rows and it gets ``machine_list``.
    #: ``"history"`` (TD-5201) asks attach for ``conversation_history`` after
    #: ``log_trimmed``. ``"alerts"`` (TD-5599), from a paired phone: this connection
    #: carries its alerts and nothing else. With ``"alerts_begin"`` as well: they were
    #: switched off meanwhile, so the endings from before are not sent. An older daemon
    #: ignores the field.
    features: list[Annotated[str, Field(max_length=32)]] = Field(default_factory=list, max_length=8)


#: @always device_name
#: @guide First frame from a phone redeeming a pairing code, instead of `hello`: code,
#: device name, protocol version. Remote peers only (loopback gets `bad_request`).
#: Optional `replaces`: the phone's current key, whose entry is retired. Success is a
#: bare `pair_ok` with the device's own key, then close 1000; failure is `pair_failed`
#: or `pair_locked`, then close 1008 (TD-5014).
class Pair(ClientMessage):
    """Redeem a pairing code as the first frame, instead of hello (TD-5014).

    Remote peers only. Success is an out-of-band ``pair_ok`` carrying the
    device's own key, then close 1000; the phone then reconnects with
    ``hello``. ``code`` is normalized by the daemon, never logged.
    ``device_name`` is cleaned on the daemon side (empty is "Unnamed device").
    ``replaces`` is the phone's current device key when it has one: once
    the new key is out, the device that key verifies as is removed and
    its connections closed. A legacy remote-token there retires nothing.
    Never logged.
    """

    type: Literal["pair"] = "pair"
    code: str = Field(min_length=1)
    device_name: str = ""
    version: int = Field(ge=0, description="Validated like hello's version")
    #: This phone's current device key when it is re-pairing, so the daemon drops the
    #: entry it replaces. Never a legacy remote-token.
    replaces: str | None = None
    #: TD-5015: another computer pairing as a hub sends "machine". It grants nothing: a
    #: machine-kind device gets fewer verbs than a phone. Phones leave it out.
    kind: Literal["phone", "machine"] = "phone"


#: @guide Open a workspace directory as a new session.
class OpenWorkspace(ClientMessage):
    """Open a workspace directory for a new session."""

    type: Literal["open_workspace"] = "open_workspace"
    path: str
    preset: str | None = None
    worktree: bool | None = None


#: @always content_b64
class Attachment(BaseModel):
    """One text file riding along with a ``user_message`` (TD-1709).

    ``content_b64`` carries the file's *bytes*, not a decode the client made
    first, so the daemon answers "is this text?" itself — see
    ``attachments.py`` for why that distinction is the whole gate.  Nothing
    else is declared: a client-stated size or mime type would be a fact the
    daemon has to re-derive anyway, and two sources for one fact is how they
    start disagreeing.
    """

    name: str = Field(min_length=1, max_length=255)
    content_b64: str = ""


#: @always args
class RunRule(BaseModel):
    """One ``tst run --allow`` or ``--deny`` rule (TD-5118).

    The same ``tool`` and ``args`` globs as a ``policy.rules`` entry in
    ``.tst/config.yaml``; the list it sits in gives the effect.
    """

    tool: str = Field(min_length=1, max_length=200)
    args: str = Field(default="**", min_length=1, max_length=4096)


OnAsk = Literal["prompt", "deny_and_continue"]


#: @always allow, deny, on_ask
class RunPermissions(BaseModel):
    """Permissions for the one turn a ``user_message`` starts (TD-5118).

    ``allow`` rules are ``auto`` and ``deny`` rules ``never``, beside the
    workspace's own rules for that turn only: deny first as ever, so a
    workspace ``ask`` or ``never`` still wins over an allow, and a Class C
    call never runs without asking whatever the rules say. ``on_ask``
    ``deny_and_continue`` answers every approval the turn would ask for
    with a refusal the model reads, so nothing waits for a person.
    ``prompt`` (the default) asks as any turn does.

    The window never sends these; it only sees them echoed on a ``user_turn``.
    """

    allow: list[RunRule] = Field(default_factory=list, max_length=100)
    deny: list[RunRule] = Field(default_factory=list, max_length=100)
    on_ask: OnAsk = "prompt"
    skip_all: bool = False


# ``str(uuid.uuid4())`` and the browser's ``crypto.randomUUID()``.
_UUID = r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"


#: @guide Queue a user turn for the session's loop. With `steer: true` (additive; the
#: window's Send now mid-turn), sent while a native-engine turn runs, it joins that turn
#: at its next tool-batch boundary instead (TD-5112). Sent into a turn the app paused
#: because it was stuck (TST Desk crashed twice in the same step), it joins that
#: turn with or without `steer`, and resumes it; one that waits already when such a
#: pause is due goes in instead of it. The same holds with `steer` or without while the
#: turn waits for its model server. What waited before goes in first, so messages are
#: read in the order they came. A pause at a cap waits for `resume`. The message is
#: written to the session's `queued.json` before the handler returns and leaves it once
#: its `user_turn` is saved, so a restart before the turn starts loses nothing (TD-5155):
#: the message follows the turn that was cut, when that goes on by itself (TD-5587), and
#: comes back held otherwise. A message that cannot be written is refused with
#: `message_not_saved` and not queued; a window from TD-5158 on puts its text back in the
#: composer, and the daemon's text makes no such claim, since older windows and APKs do
#: not (TD-5160).
#: With `only_if_idle: true` (additive; `tst run` into an existing session sets it) a
#: session that already owes a turn refuses it with `session_busy`, checked in the same
#: step that queues it (TD-5160). With `wait_for_server: false` (additive; `tst run`
#: sets it) the turn, its helpers included, waits for no model server that is down: it
#: ends with the server's error once the normal tries are spent. Every refusal names
#: `in_reply_to: user_message`, so the window can give back a Send now row still waiting
#: for its turn (TD-5112). `message_id` (additive, a UUID the client makes, TD-5508) is
#: answered with `user_message_accepted` once the message is saved, and becomes its
#: `queued_id` and `turn_id`; the same id again is only confirmed, never queued twice,
#: also after a restart (the session's `accepted_ids.txt`). A refusal names it too, and
#: the id can then be sent again. `timezone` (additive, TD-5534) is the IANA zone of the
#: device it was typed on: the model is told the day and time there, and a job it
#: proposes without a zone is in it; omitted or unknown, the daemon's own computer
#: decides. `run_permissions` (additive, `tst run`, TD-5118) are `{allow, deny, on_ask}`
#: for the turn this message starts only; with `steer` the message is refused
#: (`bad_request`), allow or deny rules for a Grok session are refused with
#: `run_rules_unsupported`, and the field from a phone, another computer or for a
#: bridged session is refused `loopback_only`.
class UserMessage(ClientMessage):
    """A user message to the current session.

    ``attachments`` is additive with a default (TD-1709): a client that never
    sends one behaves exactly as it did.  The daemon decodes and vets them
    against the workspace's ``attachments`` caps before the message is
    enqueued, and refuses the whole message if any one fails.

    ``steer`` (TD-5112) asks for the message to join the turn that is
    running when it arrives, at that turn's next tool-batch boundary: the
    window's Send now mid-turn sets it. Without it, or with no turn
    running, the message waits for a turn of its own, as before. Additive:
    a client that never sends it never steers.

    ``run_permissions`` (TD-5118, ``tst run``) hold for the turn this
    message starts and no other. Additive. A message carrying them always
    starts its own turn, so it may not also ``steer``.

    ``only_if_idle`` (TD-5160) refuses the message with ``session_busy``
    when the session already owes a turn, checked in the same step that
    queues it, so two ``tst run --continue`` started together cannot both
    get in. Additive: a client that never sends it queues as before.

    ``wait_for_server`` false (``tst run``) ends the turn this message starts
    with the server's error when its model server is down and the normal tries
    are spent. Without it the turn waits for the server. Additive.

    ``message_id`` (TD-5508) is the sender's own id for the message, a new
    UUID per message. Once the message is saved the daemon answers
    ``user_message_accepted`` with it, and the ``user_turn`` it becomes has
    it as ``turn_id``. The same id again is not a new message: it is only
    confirmed again, also after a restart. Additive: a client that sends no
    id gets no answer, as before. Only a UUID, since a restore writes the
    turn's id into a commit message.

    ``timezone`` (TD-5534) is the IANA zone of the device the message was
    typed on. The model is told the day and the time there, and a job it
    proposes without a zone is in that one. Additive: without it, or with a
    name this engine does not know, the engine's own computer decides.
    """

    type: Literal["user_message"] = "user_message"
    session_id: str
    content: str
    #: TD-1709: additive — a client that never sends one behaves as it did. The daemon
    #: vets these against the workspace caps and refuses the whole message if any one
    #: fails.
    attachments: list[Attachment] = Field(default_factory=list)
    #: Send now mid-turn (TD-5112): join the running turn at its next tool-batch
    #: boundary. Omitted, or with no turn running, the message waits for a turn of its
    #: own. Additive: older daemons ignore it.
    steer: bool = False
    run_permissions: RunPermissions | None = None
    #: TD-5160: refuse with ``session_busy`` instead of queueing when the session
    #: already owes a turn (``tst run`` sets it; the window does not).
    only_if_idle: bool = False
    #: False: end the turn with the server's error instead of waiting for a model server
    #: that is down (``tst run`` sets it; the window does not).
    wait_for_server: bool = True
    #: TD-5508: this message's id, a lower-case UUID the window makes. The daemon
    #: answers ``user_message_accepted`` once the message is saved, and only confirms
    #: again when the same id comes back. Older daemons ignore it and answer nothing.
    message_id: str | None = Field(default=None, pattern=_UUID)
    #: TD-5534: this device's IANA time zone. The model is told the day and time the
    #: message was sent there. Omitted, the daemon's own is used.
    timezone: str | None = None

    @model_validator(mode="after")
    def _own_turn(self) -> UserMessage:
        """``run_permissions`` start a turn of their own, so they cannot come with ``steer``."""
        if self.steer and self.run_permissions is not None:
            raise ValueError("run_permissions start a turn of their own; they cannot steer")
        return self


#: @guide Measure a staged PDF, DOCX or XLSX for the composer's chip (TD-5131):
#: `request_id` (the composer's own, echoed) and one `attachment` (`name`,
#: `content_b64`). The text is extracted on the daemon that owns the session, against
#: that session's `attachments` caps, and answered on this connection with
#: `attachment_extracted` once read, from a background task, so the connection's later
#: frames are not held up behind it. Stores nothing and starts no turn; the same file on
#: `user_message` is extracted again. Forwarded for a bridged id.
class ExtractAttachment(ClientMessage):
    """Measure a staged PDF, DOCX or XLSX before it is sent (TD-5131).

    The composer cannot read a document itself, so it asks the daemon that
    will receive the message: the text comes out on that machine, against
    that session's caps, and the answer is ``attachment_extracted`` on this
    connection. Nothing is stored or sent to the model; the same file on a
    ``user_message`` is extracted again, because the client is not trusted
    to carry an answer back. ``request_id`` is the composer's own, echoed.
    """

    type: Literal["extract_attachment"] = "extract_attachment"
    session_id: str
    #: The composer's own id, echoed on the answer.
    request_id: str = Field(min_length=1, max_length=64)
    attachment: Attachment


#: @guide Send a message a restart left held, named by its `queued_id` from
#: `queued_messages` (TD-5155). It joins the loop's queue as if just sent, so a drain
#: hold refuses it with `daemon_draining`; a session that can no longer run turns
#: refuses it with `session_not_running`; an id that is no longer held is
#: `queued_not_found`; while the session restores files or closes its worktree it is
#: `session_busy` (TD-5161). A row that kept `tst run` deny rules never steers into a
#: running turn: it waits for a turn of its own, so its denies hold (TD-5161). Each
#: refusal names `in_reply_to`.
class SendQueued(ClientMessage):
    """Send a message a restart left held (TD-5155).

    ``queued_id`` names a row of the session's ``queued_messages``. The
    message joins the loop's queue as if just sent: it starts a turn when
    the loop is free, so a drain hold refuses it like ``user_message``.
    """

    type: Literal["send_queued"] = "send_queued"
    session_id: str
    queued_id: str


#: @guide Drop a message a restart left, unsent (TD-5155): a held one, or one that waits
#: for its turn (TD-5587). An id that is neither, as its turn began, is `queued_not_found`.
class RemoveQueued(ClientMessage):
    """Drop a message a restart left, held or following, unsent (TD-5155)."""

    type: Literal["remove_queued"] = "remove_queued"
    session_id: str
    queued_id: str


#: @guide Word one of the rules under "You asked for" in the Plan pane anew (TD-5597): the
#: rule `text` is `new_text` from here on. The answer is the `task_list` event with the
#: rules as they are now. `rule_not_found` when the chat has no such rule any more.
#: Allowed mid-turn: the next request to the model has it. Forwarded for bridged ids.
class EditRule(ClientMessage):
    """Word a rule of the chat anew (TD-5597).

    ``text`` is the rule as the window shows it. What the person writes is kept as
    it is, on one line; an empty text is refused, ``remove_rule`` takes one off.
    """

    type: Literal["edit_rule"] = "edit_rule"
    session_id: str
    text: str = Field(min_length=1)
    new_text: str = Field(min_length=1)


#: @guide Take one of the rules under "You asked for" off (TD-5597). Answered as
#: `edit_rule`. The agent is told that it holds no longer, whatever an older message says.
class RemoveRule(ClientMessage):
    """Remove a rule of the chat (TD-5597)."""

    type: Literal["remove_rule"] = "remove_rule"
    session_id: str
    text: str = Field(min_length=1)


#: @guide More of an old chat than `conversation_history` had room for (TD-5597): `part` is
#: its `older`, or the `whole` of a message whose text is cut. Answered to this window
#: with `history_part`, or `history_not_found` when the chat changed so that nobody can
#: tell what the key meant. Reads that chat only. Forwarded for bridged ids.
class LoadHistory(ClientMessage):
    """Ask for older messages of a chat, or for the whole of one (TD-5597)."""

    type: Literal["load_history"] = "load_history"
    session_id: str
    part: str = Field(min_length=1)


#: Lines one diff comment may span (TD-5132).
LINE_COMMENT_MAX_LINES = 200


class TurnAttachment(BaseModel):
    """One file a user message carried, as its chip shows it (CHAT-02)."""

    name: str
    size: int
    document: Literal["pdf", "docx", "xlsx"] | None = None


class LineCommentAnchor(BaseModel):
    """Where one diff comment points, and what it says (TD-5132).

    ``path`` is the absolute path the diff's ``+++ b/`` header named.
    ``start_line`` and ``end_line`` count lines of the file after that
    write, from 1, both inclusive. ``id`` is the window's own, so it can
    match the comment it sent to the ``user_turn`` that carried it.
    """

    id: str = Field(min_length=1, max_length=64)
    path: str = Field(min_length=1, max_length=4096)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    body: str = Field(min_length=1, max_length=4000)
    #: Seq of the ``tool_result`` whose diff the comment was made on, so the
    #: window can carry the range through writes made before the comment's
    #: turn starts (a comment sent mid-turn). Echoed as sent; ``None`` from
    #: a client that does not say.
    base_seq: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> LineCommentAnchor:
        """The range runs forward over at most 200 lines, and ``body`` is not blank."""
        if self.end_line < self.start_line:
            raise ValueError("end_line comes before start_line")
        if self.end_line - self.start_line + 1 > LINE_COMMENT_MAX_LINES:
            raise ValueError(f"a comment spans at most {LINE_COMMENT_MAX_LINES} lines")
        if not self.body.strip():
            raise ValueError("a comment needs text")
        return self


class LineComment(LineCommentAnchor):
    """One comment as the window sends it (TD-5132).

    ``lines`` are the commented lines as the diff showed them, one per
    line of the range. The daemon compares them with the file: when they
    still match, the model gets the lines around them from the file;
    when the file has changed since, it gets these, marked as such.
    """

    lines: list[str] = Field(min_length=1, max_length=LINE_COMMENT_MAX_LINES)

    @model_validator(mode="after")
    def _one_per_line(self) -> LineComment:
        """``lines`` holds one entry per line of the range, each at most 4000 characters."""
        if len(self.lines) != self.end_line - self.start_line + 1:
            raise ValueError("lines must hold one entry per line of the range")
        if any(len(line) > 4000 for line in self.lines):
            raise ValueError("a commented line is longer than 4000 characters")
        return self


#: @guide Send the Files pane's diff comments to the agent as one message (TD-5132).
#: Each of `comments` (1 to 50) names a file by its absolute path, a range of lines in
#: the file after its latest write (`start_line`..`end_line`, from 1, at most 200
#: lines), the person's `body`, its window-made `id`, the commented `lines` as the diff
#: showed them, and optionally `base_seq`, the seq of the `tool_result` whose diff the
#: comment was made on (echoed as sent). Every path must be inside the session's
#: workspace, or the whole submission is refused with `line_comment_outside_workspace`.
#: The daemon reads each file: where the commented lines still match, the model gets
#: them with three lines of code either side from disk; where the file has changed or
#: cannot be read, or a policy rule makes reading it ask, it gets only the reviewed
#: lines, marked as such. Text over 200,000 characters is refused with
#: `line_comments_too_large`. The message is queued like `user_message`
#: (`session_not_running`, `message_not_saved`, `daemon_draining`, and `session_busy`
#: while the session restores files or closes its worktree, TD-5161), every refusal
#: names `in_reply_to`, and its `user_turn` carries the comments in `line_comments`. Not
#: forwarded for another computer's session.
class SubmitLineComments(ClientMessage):
    """Send the diff view's comments to the agent as one message (TD-5132).

    The daemon checks every path is inside the session's workspace, reads
    the code around each comment, and queues one user turn whose text the
    model reads. That turn's ``user_turn`` carries the comments, so the
    window can mark each resolved once a later write touches its lines.
    Refused like ``user_message`` (``session_not_running``,
    ``message_not_saved``, ``daemon_draining``), and with
    ``line_comment_outside_workspace`` for a path outside the wall; every
    refusal names ``in_reply_to``. Refused whole, never in part. Not
    forwarded for another computer's session.
    """

    type: Literal["submit_line_comments"] = "submit_line_comments"
    session_id: str
    comments: list[LineComment] = Field(min_length=1, max_length=50)


#: @guide Replace a past user turn and fork a sibling from there. `user_index` counts
#: user turns from the start of the session and is mapped through compaction summaries;
#: a turn inside one is refused with `user_turn_compacted` (TD-5147). Refused mid-turn,
#: and with `session_busy` while the session restores files or closes its worktree
#: (TD-5161). Every refusal names `in_reply_to`, so the window can give the edited text
#: back to the composer (TD-5158).
class ForkFrom(ClientMessage):
    """Replace a past user turn and fork the conversation from there (TD-1708).

    ``user_index`` is 0-based among user turns.  Refused while a turn is
    in flight.  The daemon answers with ``conversation_reset``.
    """

    type: Literal["fork_from"] = "fork_from"
    session_id: str
    user_index: int
    content: str


#: @guide Run the last turn again after it failed (TD-5530), on the conversation as it
#: stands: the message, its files and the work done before the failure are still there,
#: so nothing is sent again. The answer is `turn_retried`. While the turn waits for its
#: model server it is "Try now": the next try is made at once, with no answer of its
#: own. Refused with `nothing_to_retry` when the last turn did not fail,
#: `turn_in_progress` mid-turn, `retry_unsupported` on a Grok session, and with the
#: refusals of `user_message`. A failure line an older version stored as assistant text
#: is taken off the conversation first.
class RetryTurn(ClientMessage):
    """Run the last turn again after it failed (TD-5530).

    The message, its files and the work done before the failure are still in
    the conversation, so nothing is sent again: the turn goes on from where
    it stopped, on the model and key in use now. Refused while a turn is in
    flight, and when the last turn did not fail. The daemon answers with
    ``turn_retried``.
    """

    type: Literal["retry_turn"] = "retry_turn"
    session_id: str


#: @guide "Go on now" (TD-5602): end the wait the turn is in (`turn_wait`) and let the
#: agent go on without what it waited for. A background command goes on running. Refused
#: with `nothing_waits` when the turn waits for nothing.
class EndWait(ClientMessage):
    """End the wait the running turn is in (TD-5602).

    The agent waits with ``wait_for`` for a background command or a time. The
    person may tell it to go on without; the command runs on. The daemon
    answers with the ``turn_wait`` that ends it.
    """

    type: Literal["end_wait"] = "end_wait"
    session_id: str


#: @guide Compact now: everything before the latest user turn, or from a given user turn
#: on, with optional guidance (TD-5109). Refused mid-turn. The compacted conversation is
#: saved before `context_compacted` goes out, so it survives a restart. Forwarded for
#: bridged ids (TD-5154).
class CompactContext(ClientMessage):
    """Compact the conversation now (TD-5109).

    Without ``user_index``: everything before the last user turn becomes
    a summary (``/compact`` and the gauge's button).  With it ("Summarize
    from here"): that user turn and everything after it become a summary,
    and earlier turns stay verbatim.  ``user_index`` counts user turns
    from 0, as ``fork_from`` does.  ``guidance`` heads the summary and
    decides what it keeps.  Refused while a turn is in flight.
    """

    type: Literal["compact_context"] = "compact_context"
    session_id: str
    guidance: str = Field(default="", max_length=2000)
    user_index: int | None = Field(default=None, ge=0)


#: @guide Switch to another sibling at a forked user turn, numbered and refused like
#: `fork_from` (`user_turn_compacted` once that turn is inside a summary, TD-5147).
#: Refused mid-turn. Refusals name `in_reply_to` (TD-5158).
class SetBranch(ClientMessage):
    """Switch to another sibling at a forked user turn (TD-1708)."""

    type: Literal["set_branch"] = "set_branch"
    session_id: str
    user_index: int
    sibling_index: int


#: @guide What "Restore files to here" would undo for one user turn, named by its
#: `user_turn` id (TD-5125). Answered on this connection with `files_restore_preview`;
#: writes nothing. The undo store (TD-5585) knows what commands, outside tools and Grok
#: did too; for a turn it doesn't have, the session branch knows the agent's own file
#: edits (`covers` in the answer). `undoes` is the `seq` of a `files_restored` with
#: an `undo_point`, to take that restore itself back. Refused mid-turn (`turn_in_progress`),
#: for an unknown turn (`turn_not_found`), in an unattended run that isn't over
#: (`rewind_autonomy`) and when what was kept is gone (`restore_gone`). Without the
#: store: on the Grok engine (`rewind_grok`), outside a git repository
#: (`rewind_unavailable`) and for a session whose checkpoints predate `Log-Seq`
#: (`rewind_predates`). Every refusal names `in_reply_to`. Forwarded for bridged ids.
class PreviewRestoreFiles(ClientMessage):
    """Ask what "Restore files to here" would undo for one user turn (TD-5125).

    ``turn_id`` is that turn's ``user_turn`` id. ``undoes`` asks for taking a
    restore back instead: the ``seq`` of its ``files_restored``, whose
    ``turn_id`` this is (TD-5585). Answered on this connection with
    ``files_restore_preview``. Writes nothing. Refused mid-turn.
    """

    type: Literal["preview_restore_files"] = "preview_restore_files"
    session_id: str
    turn_id: str = Field(min_length=1, max_length=200)
    undoes: int | None = Field(default=None, ge=1)


#: @guide Restore what a preview showed (TD-5125). `plan_id` is the preview's: a changed
#: file or branch since is `restore_stale` and nothing is written. Hand-edited files are
#: left alone unless named in `include_hand_edited`. `git_state` names the repositories
#: of the preview's `git_state` whose whole `.git` goes back too (TD-5585); without it
#: HEAD, the index and the refs never move. `undoes` as in the preview. From the session
#: branch, files are written without filter drivers and the restore is committed on
#: `tst/session/<id>`. Logs `files_restored`. Refused like the preview. Forwarded for
#: bridged ids.
class RestoreFiles(ClientMessage):
    """Restore the files a ``files_restore_preview`` showed (TD-5125).

    ``plan_id`` is the preview's. When the session branch or one of the files
    changed since, nothing is written and the answer is ``restore_stale``.
    ``include_hand_edited`` names the hand-edited files the person ticked;
    every other hand-edited file is left alone. ``git_state`` names the folders
    whose git state goes back too, "" for the project's own (TD-5585).
    Refused mid-turn. Logged as ``files_restored``.
    """

    type: Literal["restore_files"] = "restore_files"
    session_id: str
    turn_id: str = Field(min_length=1, max_length=200)
    plan_id: str = Field(min_length=1, max_length=64)
    include_hand_edited: list[str] = Field(default_factory=list, max_length=200_000)
    git_state: list[str] = Field(default_factory=list, max_length=1_000)
    undoes: int | None = Field(default=None, ge=1)


#: @guide Open a file that the end of a job or its first version named (TD-5601): `path` is
#: one that a `result` of this chat holds, and anything else is refused (`not_a_result`).
#: Answered on this connection with `result_file`, or an error that names `in_reply_to` and
#: says why it can't be opened. `send` asks for a copy as a sent file, for a window on
#: another device. Forwarded for bridged ids.
class OpenResult(ClientMessage):
    """Open a file that is the result of a job of this chat (TD-5601).

    ``path`` stands in the ``result`` of a ``turn_complete`` or a ``todo_loop`` of the chat's
    log; no other is accepted. ``send`` is for a window that is not on this computer: the
    file is copied like one the agent sends, and its bytes come by ``read_artifact_chunk``.
    """

    type: Literal["open_result"] = "open_result"
    session_id: str
    path: str = Field(min_length=1, max_length=4096)
    send: bool = False


#: @guide Which files a turn changed, each before and after it (TD-5601). `turn_id` is the
#: one on its `turn_complete`. Answered on this connection with `turn_changes`; writes
#: nothing. Refused when the turn isn't in the log (`turn_not_found`) and when what was kept
#: is gone (`restore_gone`). Forwarded for bridged ids.
class ShowTurnChanges(ClientMessage):
    """Ask for the files a turn changed, before and after it (TD-5601)."""

    type: Literal["show_turn_changes"] = "show_turn_changes"
    session_id: str
    turn_id: str = Field(min_length=1, max_length=200)


#: @guide Approve a parked tool call. `via` (`card` or `os_notification`, optional) says
#: where a window's answer came from, for the audit log's `approvals` row (TD-5421);
#: believed only from this computer's window.
class Approve(ClientMessage):
    """Approve a pending tool call.

    ``via`` (TD-5421): the window says ``os_notification`` for the OS
    notification's Approve button, so the audit log can tell it from a click
    on the card. Believed only from this computer's window; absent means the
    card. An older daemon ignores it.
    """

    type: Literal["approve"] = "approve"
    session_id: str
    tool_call_id: str
    #: Where a window's Approve or Deny came from (TD-5421): the card, or the OS
    #: notification's button. Recorded in the audit log; absent means the card.
    #: @name ApprovalVia
    via: Literal["card", "os_notification"] | None = None


#: @guide The alerts a phone has shown, by `id`. An ending is dropped once it
#: is here; a question stays among the alerts until it is answered. Sent on the phone's
#: alert connection (TD-5599).
class AlertSeen(ClientMessage):
    """The phone has shown these alerts (TD-5599).

    A line that is dead reports no error, so only this says that an alert
    arrived. What is never named here comes again with the next ``alerts``.
    """

    type: Literal["alert_seen"] = "alert_seen"
    ids: list[str]


#: @guide Deny a parked tool call, with an optional reason and `via`, as for `approve`.
class Deny(ClientMessage):
    """Deny a pending tool call. ``via`` as for :class:`Approve`."""

    type: Literal["deny"] = "deny"
    session_id: str
    tool_call_id: str
    reason: str | None = None
    #: @name ApprovalVia
    via: Literal["card", "os_notification"] | None = None


#: @guide Approve and save the narrowest policy rule that would have allowed it, with
#: glob characters made literal. Refused for class-C calls
#: (`class_c_not_always_allowable`), and with `not_always_allowable` for a chained shell
#: command or one policy cannot split with confidence (TD-5101). A delegate or workflow
#: child's call is approved once and answered `not_always_allowable` too, with no rule
#: saved: its card offers no Always allow (`proposed_always_allow` is null), because the
#: rule is for the whole workspace (TD-5281). While the workspace config is not trusted
#: (TD-5113) it approves the call once, saves nothing and replies
#: `workspace_config_untrusted`. When an `ask` or `never` rule with the same tool and
#: args is saved, it saves nothing, approves the call once (`ask`) or denies it
#: (`never`), and replies `policy_rule_stricter` (TD-5149).
class AlwaysAllow(ClientMessage):
    """Always-allow a pending tool call (TD-803).

    Writes the narrowest policy rule for the call, then resolves the pending
    approval as approved.  Rejected with ``class_c_not_always_allowable``
    when the call is a class-C decision, and with ``not_always_allowable``
    when it is a shell command chained from several commands or one policy
    cannot split with confidence (TD-5101): one rule cannot cover it, so
    the approval stays pending.  While the workspace config is not trusted
    (TD-5113) nothing is saved: the call is approved once and the reply is
    ``workspace_config_untrusted``.
    """

    type: Literal["always_allow"] = "always_allow"
    session_id: str
    tool_call_id: str


#: @guide Approve a parked call of an outside tool (MCP or plugin) and save a policy rule
#: that covers that tool with any input, the one the card carried as
#: `proposed_allow_tool` (TD-5586). A request of its own beside `always_allow`, which
#: stays the narrowest rule: another computer may send that one, never this. Refused and
#: left pending like it (`class_c_not_always_allowable`; `not_always_allowable` for one
#: of the app's own tools), and answered like it when the config is not trusted or a
#: saved `ask` or `never` rule is stricter. From a paired phone it is the phone
#: permission `approval_switches`.
class AlwaysAllowTool(ClientMessage):
    """Always allow an outside tool, whatever it is given (TD-5586).

    Writes ``<tool>: ** → auto`` for the pending call's tool, then approves
    the call. Only for a tool from an MCP server or a plugin, and never for
    a class-C call. The person's ``ask`` and ``never`` rules still win.
    """

    type: Literal["always_allow_tool"] = "always_allow_tool"
    session_id: str
    tool_call_id: str


#: @always selected, text
class QuestionAnswer(BaseModel):
    """The answer to one ``ask_user`` question (TD-5121).

    ``selected`` holds the option labels picked (at most one unless the
    question allows several); ``text`` is the person's own words, which
    may stand alone or go with a pick.
    """

    selected: list[str] = Field(default_factory=list, max_length=4)
    text: str = Field(default="", max_length=4000)


#: @always answers
#: @guide Answer the questions an `ask_user` call parked (TD-5121): one answer per
#: question, in order, each the option labels picked (one unless the question is
#: `multi_select`) and/or the person's own `text`; or `declined: true` to skip them all.
#: A bad answer is refused with `bad_answer` and the questions stay parked; none waiting
#: is `no_pending_question`. Like `approve`, any attached client may answer, a phone
#: included; it is forwarded for bridged ids and, like an approval, never queued while a
#: lane connects. Skip-all never answers one.
class AnswerQuestion(ClientMessage):
    """Answer the questions an ``ask_user`` call parked (TD-5121).

    One answer per question, in order. ``declined`` skips them all: the
    model hears the person chose not to answer and carries on. A bad
    answer is refused with ``bad_answer`` and the questions stay parked.
    """

    type: Literal["answer_question"] = "answer_question"
    session_id: str
    tool_call_id: str
    answers: list[QuestionAnswer] = Field(default_factory=list, max_length=4)
    declined: bool = False


#: Longest plan ``exit_plan_mode`` may put up for review, and the longest
#: edit of it (TD-5123). A pinned plan rides in every compaction summary,
#: so it stays well inside a 32k window.
PLAN_MAX_CHARS = 12_000


#: @guide Review the plan an `exit_plan_mode` call parked (TD-5123): `decision`
#: `approve` ends plan mode and pins the plan, with an optional `plan` (the person's
#: edit, up to 12,000 characters) that replaces the model's; `reject` keeps plan mode
#: on. Optional `feedback` goes to the model either way. An approval with an empty plan
#: is `bad_plan`; none waiting is `no_pending_plan`. Like `approve`, any attached client
#: may review, a phone included; it is forwarded for bridged ids and never queued while
#: a lane connects. Skip-all never reviews one.
class ReviewPlan(ClientMessage):
    """Approve, edit or reject the plan an ``exit_plan_mode`` call parked (TD-5123).

    ``approve`` ends plan mode and pins the plan; with ``plan`` set, the
    person's edited text replaces the model's (that is how a plan is
    edited). ``reject`` keeps plan mode on and hands ``feedback`` to the
    model. With no review waiting the reply is ``no_pending_plan``.
    """

    type: Literal["review_plan"] = "review_plan"
    session_id: str
    tool_call_id: str
    decision: Literal["approve", "reject"]
    plan: str | None = Field(default=None, max_length=PLAN_MAX_CHARS)
    feedback: str = Field(default="", max_length=4000)


#: @guide List the workspace's saved policy rules.
class ListPolicyRules(ClientMessage):
    """List the workspace's saved policy rules (TD-803 settings)."""

    type: Literal["list_policy_rules"] = "list_policy_rules"
    session_id: str


#: @guide Remove one saved rule, identified by `(tool, args)`.
class RevokePolicyRule(ClientMessage):
    """Remove a saved policy rule by ``(tool, args)`` (TD-803 settings)."""

    type: Literal["revoke_policy_rule"] = "revoke_policy_rule"
    session_id: str
    tool: str
    args: str


#: @guide Turn skip-all (dangerously skip permissions) on or off. Machine-wide; every
#: ask including shell and Class C runs as auto; caps do not pause; `never` still
#: refuses. Acked with `setup_state`. Turning it **on** from a paired phone is the phone
#: permission `approval_switches`: refused with `phone_permission_off` unless the
#: computer switched it on, and when a phone does, the computer's windows get
#: `phone_change`. Turning it off is open to a phone (TD-5283).
class SetSkipAllApprovals(ClientMessage):
    """Turn skip-all approvals on or off (TD-804).

    Machine-wide, no session.  The daemon answers with a refreshed
    ``setup_state`` so the toggle is honest after restart.  On releases
    every parked call, Class C included; a ``never`` rule still refuses.
    From a paired phone, turning it on is the phone permission
    ``approval_switches`` (``phone_permission_off`` without it, TD-5283);
    turning it off is open to a phone.
    """

    type: Literal["set_skip_all_approvals"] = "set_skip_all_approvals"
    enabled: bool


#: @guide Pin or unpin a workspace on the Projects list. Machine-wide. Acked with
#: `setup_state` (TD-2806).
class SetWorkspacePin(ClientMessage):
    """Pin or unpin a workspace on the Projects list (TD-2806)."""

    type: Literal["set_workspace_pin"] = "set_workspace_pin"
    path: str = Field(min_length=1)
    pinned: bool


#: @guide Turn global memory on or off. Machine-wide; off never reads
#: `~/.tstdesk/memory/`. Acked with `setup_state` (TD-2603).
class SetLoadGlobalMemory(ClientMessage):
    """Turn global memory on or off (TD-2603).

    Machine-wide, no session. Files stay at ``~/.tstdesk/memory/``.
    The daemon answers with ``setup_state``. Default off.
    """

    type: Literal["set_load_global_memory"] = "set_load_global_memory"
    enabled: bool


#: @always confidence_threshold, max_state_chars, backend
#: @guide Judgment-seam toggles: actuation verification, semantic no-progress breaker,
#: candidate selection, confidence threshold, state cap, and the connector (`worker` or
#: `typesafe`). Machine-wide; persists the `judgments:` block of the user config. All
#: default off; every judgment fails closed. Takes effect on the next session. Acked
#: with `setup_state` (TD-708 dev).
class SetJudgments(ClientMessage):
    """Judgment-seam feature toggles (TD-708/709/710/711, dev build).

    Machine-wide, no session. Persists the ``judgments:`` block of the
    user config; the daemon answers with ``setup_state``. All features
    default off, and every judgment fails closed — an unavailable or
    low-confidence answer is the unjudged behavior, never a block.
    Running sessions keep the wiring they started with; the toggles
    take effect on the next session.
    """

    type: Literal["set_judgments"] = "set_judgments"
    verification: bool
    semantic_breaker: bool
    candidate_selection: bool
    confidence_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    max_state_chars: int = Field(default=2000, ge=100, le=50_000)
    #: TD-708: the connector. ``typesafe`` needs its keychain key; the
    #: daemon falls back to ``worker`` when no key is stored.
    backend: Literal["worker", "typesafe"] = "worker"
    #: Which stored credential feeds the TypeSafe connector. ``None``
    #: keeps the current binding.
    typesafe_credential: str | None = None


#: @guide Turn coworker mode on or off. Machine-wide; persists
#: `{user_data_dir}/coworker.yaml`. Acked with `setup_state` (TD-2905).
class SetCoworker(ClientMessage):
    """Turn coworker mode on or off (TD-2905).

    Machine-wide, no session. Persists ``{user_data_dir}/coworker.yaml``.
    The daemon answers with ``setup_state``. Default on.
    """

    type: Literal["set_coworker"] = "set_coworker"
    enabled: bool


#: @guide Keep the computer awake while an agent works on battery too, or on mains power
#: only (the default). Machine-wide; writes `power.stay_awake` in config.yaml. Acked with
#: `setup_state` (TD-5598).
class SetAwakeOnBattery(ClientMessage):
    """Keep the computer awake while an agent works on battery too (TD-5598).

    Machine-wide, no session. Writes ``power.stay_awake`` in config.yaml. The
    daemon answers with ``setup_state``. Default off: on mains power only.
    """

    type: Literal["set_awake_on_battery"] = "set_awake_on_battery"
    enabled: bool


#: @guide Whether commands run in a closed-off space (Linux), and the websites they reach
#: from there. Machine-wide; writes `sandbox` and `closed_space.websites` in config.yaml,
#: and open chats follow. A field left out stays as it is. Acked with `setup_state`, refused
#: where bubblewrap can't hold every wall. Loopback only (TD-5592).
class SetClosedSpace(ClientMessage):
    """Turn the closed-off space for commands on or off, or save its websites (TD-5592).

    Machine-wide, no session. On writes ``sandbox.default``, ``auto_allow`` and ``network`` in
    config.yaml, and the app's list of websites when there is none yet; off writes ``default``
    only. The daemon answers with ``setup_state``. Only the computer itself may send it.
    """

    type: Literal["set_closed_space"] = "set_closed_space"
    enabled: bool | None = None
    #: The whole list: names as in ``pypi.org``, or ``name:port``.
    websites: list[str] | None = None


#: @guide Turn hold-to-talk dictation on or off. Machine-wide; writes `speech.enabled`
#: in config.yaml, the setting the microphone reads (TD-5538). Default off. Acked with
#: `setup_state` (TD-4701).
class SetVoice(ClientMessage):
    """Turn hold-to-talk dictation on or off (TD-4701).

    Machine-wide, no session. Writes ``speech.enabled`` in config.yaml, which
    the microphone reads (TD-5538). The daemon answers with ``setup_state``.
    Default off. No always-on mic.
    """

    type: Literal["set_voice"] = "set_voice"
    enabled: bool


#: @guide Computer-use glow, agent cursor, and real-display overlay. Machine-wide;
#: persists `{user_data_dir}/cu-indicators.yaml`. Acked with `setup_state` (TD-3402).
#: From a paired phone, anything but every indicator on is the phone permission
#: `computer_use` (TD-5297).
class SetCuIndicators(ClientMessage):
    """Computer-use glow / agent cursor / real-display overlay (TD-3402).

    Machine-wide, no session. Persists ``{user_data_dir}/cu-indicators.yaml``.
    The daemon answers with ``setup_state``. All three default on.
    """

    type: Literal["set_cu_indicators"] = "set_cu_indicators"
    glow: bool
    agent_cursor: bool
    show_on_real_display: bool


#: @guide Trust, or run without, the chat's project's own AGENTS.md or CLAUDE.md,
#: `.tst/rules`, skills and workers (SECUX2-01). Trust is per folder by real path and
#: covers edits to the kinds of file present; a new kind asks again. Loopback only.
#: Every live chat in the folder re-sends `boundary_update`, whose `folder_trust` is the
#: card. A turn that starts without the files names them in its `turn_complete`'s
#: `not_loaded` (TD-5529).
class DecideFolderTrust(ClientMessage):
    """Trust, or not, the project's own instructions for this chat's folder (SECUX2-01).

    Answered by a fresh ``boundary_update`` on every chat in that folder.
    """

    type: Literal["decide_folder_trust"] = "decide_folder_trust"
    session_id: str
    trust: bool
    #: The card's files and the hash of the text it showed for each. Only a
    #: file still holding that text is trusted (review of TD-5380). Absent
    #: (an older window): what is on disk now.
    shown: dict[str, str] | None = None


#: @guide Forget a folder's trust (Settings, Policy); its own files stop loading and its
#: next chat asks again. Loopback only. Answered with `setup_state` (`trusted_folders`).
class RevokeFolderTrust(ClientMessage):
    """Forget a folder's trust; its instructions stop loading (SECUX2-01).

    Answered with ``setup_state``.
    """

    type: Literal["revoke_folder_trust"] = "revoke_folder_trust"
    folder: str


#: @guide Only while config.yaml does not load, at start (SETMODEL-04) or after a later
#: edit outside the app (TD-5536): put `config.yaml.last-good`, the copy every good load
#: and every landed write keeps, back as config.yaml, keeping the broken file as
#: `config.yaml.damaged-<stamp>`, then reload. Every window gets a `setup_state` with
#: `config_error` cleared, and the asker a full `config_editor`; `no_last_good_config`
#: when there is no copy.
class RestoreLastGoodConfig(ClientMessage):
    """Put config.yaml's last working copy back (SETMODEL-04).

    Only while config.yaml does not load. The broken file is kept as
    ``config.yaml.damaged-<stamp>``. Answered with ``setup_state``.
    """

    type: Literal["restore_last_good_config"] = "restore_last_good_config"


#: @always denied_apps
#: @guide Set machine-wide computer-use enable, background/full-control mode,
#: unhide-on-finish and denied apps. Persists `~/.tst-cu-mcp/config.yaml`; the MCP
#: server re-reads it on the next tool call. Acked with `setup_state` (TD-4830). From a
#: paired phone, turning it on or any change while on is the phone permission
#: `computer_use`; turning it off needs nothing (TD-5297).
class SetCuPolicy(ClientMessage):
    """Background vs full-control computer use, denylist, master switch (TD-4830).

    Machine-wide, no session. Persists ``~/.tst-cu-mcp/config.yaml`` so the
    MCP server re-reads it on the next tool call. Acked with ``setup_state``.
    """

    type: Literal["set_cu_policy"] = "set_cu_policy"
    enabled: bool
    mode: Literal["background", "full_control"]
    unhide_on_finish: bool
    denied_apps: list[str] = Field(default_factory=list)


#: @guide Turn Tailscale remote attach on or off. Machine-wide; persists
#: `{user_data_dir}/remote-attach.yaml`. On binds last-known / `tailscale0`; off drops
#: the extra listener and deletes `remote-token`. Acked with `setup_state` (TD-3603).
class SetRemoteAttach(ClientMessage):
    """Turn Tailscale remote attach on or off (TD-3603).

    Machine-wide, no session. Persists ``{user_data_dir}/remote-attach.yaml``.
    On sets ``remote.bind`` to the last-known Tailscale target (default
    ``tailscale0``) and starts the extra listener. Off clears the bind
    and drops that listener; loopback stays. The daemon answers with
    ``setup_state``. Default off. Never carries a token.
    """

    type: Literal["set_remote_attach"] = "set_remote_attach"
    enabled: bool


#: @guide Replace `remote-token` and drop the remote clients that used it. Paired
#: devices keep their own keys. Machine-wide; a no-op while remote attach is off. The
#: token never crosses the wire. Acked with `setup_state` (TD-5005).
class RotateRemoteToken(ClientMessage):
    """Replace the phone token and drop remote clients (TD-5005).

    Machine-wide, no session. A no-op when remote attach is off. The
    daemon answers with ``setup_state``. The new token is never sent on
    the wire: it is read from ``{user_data_dir}/remote-token``.
    """

    type: Literal["rotate_remote_token"] = "rotate_remote_token"


#: @guide Show a one-time pairing code for a new phone. Turns remote attach on first
#: when it is off. Loopback only. Acked with `pairing_code`, or the error
#: `pairing_unavailable` when no Tailscale address can be bound (TD-5014).
class StartPairing(ClientMessage):
    """Show a pairing code for a new phone (TD-5014). Loopback only.

    Machine-wide, no session. Turns remote attach on first when it is off,
    and back off when that still binds no Tailscale address. Answered with
    ``pairing_code``, or an error (never with a ``session_id``):
    ``pairing_unavailable`` when no Tailscale address can be bound or the
    paired devices file cannot be read, ``pairing_limit`` when full. A new
    start replaces the code.
    """

    type: Literal["start_pairing"] = "start_pairing"


#: @guide Drop the active pairing code. Loopback only. Acked with `setup_state`
#: (TD-5014).
class CancelPairing(ClientMessage):
    """Drop the active pairing code (TD-5014). Loopback only; acked with ``setup_state``."""

    type: Literal["cancel_pairing"] = "cancel_pairing"


#: @guide Forget one paired device and close only its connections. Loopback, or a phone
#: removing its own entry; any other id from a remote peer gets `loopback_only`. An
#: unknown id changes nothing; a file that cannot be written gets `remove_failed`. Acked
#: with `setup_state` (TD-5014). A hub removing itself from another computer uses the
#: same self-removal (TD-5015). With `remove_added: true` from the computer, the MCP
#: servers that device added or changed (its `mcp_servers_added`) are removed first;
#: from a phone the flag does nothing (TD-5279). The device's full trust goes with it,
#: and pairing it again starts without it (TD-5441).
class RemoveRemoteDevice(ClientMessage):
    """Forget one paired device and close its connections (TD-5014).

    Loopback, or a phone naming the device it authenticated as ("Forget
    this computer"); any other id from a remote peer is ``loopback_only``.
    Acked with ``setup_state`` before the connections close, or the error
    ``remove_failed`` when the file cannot be written (the connections
    close anyway). An unknown id changes nothing.
    """

    type: Literal["remove_remote_device"] = "remove_remote_device"
    device_id: str = Field(min_length=1)
    #: Also remove the MCP servers this device added or changed (TD-5279).
    #: Honoured from the computer only; a phone forgetting itself leaves them.
    remove_added: bool = False


#: @guide Switch one phone permission on or off (`capability`, `enabled`, optional
#: `expires_in_seconds` up to seven days). `mcp_servers` lets a paired phone send the
#: four MCP server verbs. Persists `{user_data_dir}/phone-permissions.yaml`, which no
#: config file or workspace can set; an absent or unreadable file means everything off.
#: Loopback only: a phone, the legacy `remote-token` or another computer gets
#: `loopback_only`, so a phone can never grant itself. An unknown capability or a longer
#: expiry is `bad_request`; a file that cannot be written is `phone_permission_failed`.
#: Acked with `setup_state`, which every other window and paired phone is sent too
#: (TD-5279).
class SetPhonePermission(ClientMessage):
    """Switch one phone permission on or off (TD-5279). Loopback only.

    Machine-wide, no session. A phone permission lets a paired phone send
    verbs that are otherwise refused from one with ``phone_permission_off``
    (``mcp_servers``: add, change and remove MCP servers and their values).
    ``expires_in_seconds`` makes the grant run out on its own; absent, it
    lasts until switched off. Persists
    ``{user_data_dir}/phone-permissions.yaml``; acked with ``setup_state``.
    An unknown capability or an expiry over seven days is ``bad_request``.
    No phone, legacy-token client or other computer may send it.

    A phone can never send it.
    """

    type: Literal["set_phone_permission"] = "set_phone_permission"
    capability: str = Field(min_length=1)
    enabled: bool
    expires_in_seconds: int | None = Field(default=None, ge=1)


#: @guide Give one paired device full trust (`full_trust: true`) or take it away
#: (TD-5441): it is then treated like the window, but for the messages that give access
#: (`peer_policy.GRANTING_VERBS`: this one, `set_phone_permission`, `add_machine`,
#: `start_pairing`), which are refused from every device; it can still run anything
#: here, so it can do whatever the window can, giving access included. In a newer
#: version's read-only folder a grant is `device_trust_failed`, and a revoke applies
#: until the next start after a `device_trust_not_saved` warning. Loopback only: refused
#: with `loopback_only` from every remote peer, a device with full trust included, in
#: the policy and again in the handler. An unknown device or another computer is
#: `bad_request`; a file that cannot be written, or a newer version's, is
#: `device_trust_failed`. Acked with `setup_state`; that device's own connections are
#: sent a fresh `setup_state` at once. Persists `{user_data_dir}/device-trust.yaml`.
class SetDeviceTrust(ClientMessage):
    """Give one paired device full trust, or take it away (TD-5441). Loopback only.

    A device with full trust is treated like this computer's window: no
    phone permission needed, the acts no phone permission opens (TD-5301)
    open, and the computer's own verbs too (Configuration, the audit log,
    folder trust, drain...). The four messages that give access
    (``peer_policy.GRANTING_VERBS``: this one, ``set_phone_permission``,
    ``add_machine``, ``start_pairing``) are refused from every device, but a
    device with full trust can run anything here, so it can do whatever the
    window can, giving access included. Each device is given it on its own.
    Persists ``{user_data_dir}/device-trust.yaml``; acked with
    ``setup_state``. An unknown device, or another computer, is
    ``bad_request``; a file that cannot be written or a newer version's file
    is ``device_trust_failed``. In a newer version's read-only folder a
    grant is refused by the read-only gate (``data_read_only``), and a
    revoke applies until the next start and is preceded by the warning
    ``device_trust_not_saved``.
    """

    type: Literal["set_device_trust"] = "set_device_trust"
    device_id: str = Field(min_length=1)
    full_trust: bool


#: @shapes AddMachineByLink(link) | AddMachineByCode(host, port, code)
#: @guide Pair another computer so its sessions show here: a `tstdesk://pair` `link`, or
#: `host`, `port` and `code`. The host must be a Tailscale address or a `*.ts.net` name.
#: Loopback only. Runs as a task; the answer is a pushed `machine_list`, or
#: `pair_failed`, `pair_locked`, `machine_unreachable`, `not_tailscale`,
#: `machine_limit`, `machine_busy` or `keychain_locked`. The code is never logged or
#: echoed (TD-5015).
class AddMachine(ClientMessage):
    """Pair another computer so its sessions show here (TD-5015). Loopback only.

    Either ``link`` (a ``tstdesk://pair`` link) or ``host``, ``port`` and
    ``code``. When both are there the link counts; a blank one is no link.
    The host must be a Tailscale address or a ``*.ts.net`` name.
    Runs in the background; the answer is a pushed ``machine_list`` or an
    error: ``pair_failed``, ``pair_locked``, ``machine_unreachable``,
    ``not_tailscale``, ``machine_limit``, ``machine_busy`` or
    ``keychain_locked``. The code is never logged or echoed.
    """

    type: Literal["add_machine"] = "add_machine"
    link: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    code: str | None = None


#: @guide Forget a paired computer: first, best effort, remove this hub from that
#: computer's paired devices, then drop its key and its `computers.yaml` entry. Loopback
#: only. Acked with `machine_list`; an unknown id is `machine_not_found` (TD-5015).
class RemoveMachine(ClientMessage):
    """Forget a paired computer (TD-5015). Loopback only. Answered with ``machine_list``.

    Best effort, the hub first removes itself from that computer's
    paired devices. ``machine_not_found`` for an unknown id.
    """

    type: Literal["remove_machine"] = "remove_machine"
    machine: str = Field(min_length=1)


#: @guide The paired computers. Loopback or a viewer. Acked with `machine_list`
#: (TD-5015).
class ListMachines(ClientMessage):
    """The paired computers as ``machine_list`` (TD-5015). Loopback or a viewer."""

    type: Literal["list_machines"] = "list_machines"


#: @guide Try a paired computer again now, resetting its backoff (and a `refused` or
#: `locked` stop). Loopback only. Acked with `machine_list` (TD-5015).
class ReconnectMachine(ClientMessage):
    """Try a paired computer again now, resetting the backoff (TD-5015). Loopback only."""

    type: Literal["reconnect_machine"] = "reconnect_machine"
    machine: str = Field(min_length=1)


#: @guide Resume a paused session: at a declared cap, after the cap was raised, or one
#: the app paused because the turn was stuck (a `user_message` resumes that one too).
class Resume(ClientMessage):
    """Resume a session paused at a declared cap (TD-707).

    The user raises the cap (editing ``.tst/config.yaml``) and resumes;
    the daemon reloads the boundary and the loop re-checks caps before
    its next model call.
    """

    type: Literal["resume"] = "resume"
    session_id: str


#: @guide Cancel a running session.
class Cancel(ClientMessage):
    """Cancel a running session."""

    type: Literal["cancel"] = "cancel"
    session_id: str


#: @guide Stop the in-flight turn and leave the session open. Idle sessions ignore it. A
#: running after-write review is not idle: Stop ends it and it reports `Verify stopped.`
#: (TD-5151). The composer stop control sends this; `cancel` still ends the session
#: (TD-5003). `good_enough` (TD-5601) is "Good enough, stop here" at a first version: the
#: job ends there, and its `turn_complete` has a card with the result.
class StopTurn(ClientMessage):
    """Stop the in-flight turn and leave the session open (TD-5003).

    The composer stop control sends this. ``cancel`` still ends the
    session. A session with nothing in flight ignores it. With
    ``good_enough`` the person takes the first version as it is (TD-5601):
    the same stop, whose end shows the result.
    """

    type: Literal["stop_turn"] = "stop_turn"
    session_id: str
    good_enough: bool = False


#: @guide Confirm a pending interactive verify after a write (TD-4204 ask mode).
class RunVerify(ClientMessage):
    """Confirm a pending interactive verify (TD-4204 ask mode)."""

    type: Literal["run_verify"] = "run_verify"
    session_id: str


#: @guide Skip a pending interactive verify (TD-4204 ask mode).
class DenyVerify(ClientMessage):
    """Skip a pending interactive verify (TD-4204 ask mode)."""

    type: Literal["deny_verify"] = "deny_verify"
    session_id: str


#: @always from_seq
#: @guide Subscribe to a session, replaying from `from_seq`.
class Attach(ClientMessage):
    """Attach to a session, replaying events from `from_seq`."""

    type: Literal["attach"] = "attach"
    session_id: str
    from_seq: int = Field(default=1, ge=1)


#: @guide Unsubscribe from a session; the session is unaffected.
class Detach(ClientMessage):
    """Detach from a session, stopping the live stream."""

    type: Literal["detach"] = "detach"
    session_id: str


#: @guide Pin the active model tier for the session.
class SetTier(ClientMessage):
    """Override the active model tier for a session."""

    type: Literal["set_tier"] = "set_tier"
    session_id: str
    tier: Literal["brain", "worker", "validator"]


#: @guide Pick the session's reasoning effort (model picker): `low`, `medium`, `high`,
#: `xhigh` (shown as Extra) or `max`. Sent as `reasoning_effort` on the turn's requests,
#: and on its delegate and workflow children's, to any tier with `reasoning_effort:
#: true`. Default `session.default_effort` (`medium`). Optional `ultracode` also sets
#: the Ultracode switch; null leaves it alone. An older client's `ultracode` (it was a
#: sixth level before TD-5195) is read as `max` with the switch on; its other levels
#: leave the switch alone. Acked with `tier_state`; the session row's `effort` (`high`,
#: or `high+ultracode` with the switch on) is read back on revive.
class SetEffort(ClientMessage):
    """Pick the reasoning effort for a session (the model picker).

    Sent on the wire as ``reasoning_effort`` for tiers that opt in.
    Persists on the session row. Acked with ``tier_state``, whose ``effort``
    the composer chip follows.

    ``ultracode`` also sets the Ultracode switch; null leaves it alone. A
    current client sends ``set_ultracode`` instead. An older client's effort
    ``"ultracode"`` (TD-5195) arrives as Max with the switch on.
    """

    type: Literal["set_effort"] = "set_effort"
    session_id: str
    effort: EffortLevel
    #: Also set the Ultracode switch; null or omitted leaves it alone. This window sends
    #: set_ultracode instead and never sets it.
    ultracode: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _legacy_ultracode(cls, data: Any) -> Any:
        """An older peer's effort ``ultracode`` is ``max`` with ``ultracode`` on."""
        if isinstance(data, dict) and data.get("effort") == LEGACY_ULTRACODE:
            data = {**data, "effort": "max"}
            if data.get("ultracode") is None:
                data["ultracode"] = True
        return data


#: @guide Turn the model's Fast mode on or off (TD-5176). Only a preset with a `fast`
#: block offers it. A local model's `fast.hook_url` (loopback) is called with `{model,
#: on, by}` and may refuse (409 with `error`); an API model's `fast.extra_body` rides on
#: requests while it is on. Acked with `tier_state` (`fast`, `fast_available`,
#: `fast_note`); not kept across a restart.
class SetFast(ClientMessage):
    """Turn the model's Fast mode on or off (TD-5176). Acked with ``tier_state``.

    Only a preset with a ``fast`` block offers it. A local model's switch can
    take minutes to move hardware; ``tier_state.fast_note`` says so.
    """

    type: Literal["set_fast"] = "set_fast"
    session_id: str
    on: bool


#: @guide Turn the session's Ultracode switch on or off (TD-5195). Works with any
#: effort. While it is on, the model may call the `workflow` tool and each turn's user
#: message carries a note saying so. Allowed mid-turn: the note follows from the next
#: turn, while the `workflow` tool follows the switch at once (turned off, the next call
#: is refused). Acked with `tier_state` (`ultracode`). Kept across a restart in the
#: session row's `effort` string (`max+ultracode`), not a key of its own. Default
#: `session.default_ultracode` (`false`).
class SetUltracode(ClientMessage):
    """Turn the session's Ultracode switch on or off (TD-5195). Acked with ``tier_state``.

    Works with any effort. While it is on, the agent may run a workflow of
    workers side by side (the ``workflow`` tool). Persists with the
    session's effort. The turn note follows from the next turn; the
    ``workflow`` tool follows the switch at once.
    """

    type: Literal["set_ultracode"] = "set_ultracode"
    session_id: str
    on: bool


#: @guide Turn plan mode on or off. Refused `set_tier` to worker/validator while on
#: (TD-4603). Plan mode is read-only (TD-5123): the classifier refuses, with
#: `error_code` `plan_mode`, every call that could change something (`fs_write`,
#: `fs_edit`, `shell` outside the read-only list, MCP tools not in their server's
#: `read_only_tools`, plugin tools, actuation, GitHub writes, `propose_steering_edit`,
#: `delegate` with `kind: worker`, and any other builtin not on
#: `PLAN_READ_ONLY_BUILTINS`, except a `shell` command on the read-only list, the
#: screenshot tools and `delegate` without `kind: worker`, which `plan_mode_allows` lets
#: through first; TD-5161), ahead of policy rules and skip-all, and again after an
#: approval a call waited on; `delegate` with no `kind` runs the research worker
#: (TD-5117). A `workflow` call with any `kind: worker` task is refused whole the same
#: way; a call of only research tasks runs (TD-5195). The model ends it with
#: `exit_plan_mode`. A restart keeps it: the session row's `plan_mode` is read back on
#: revive.
class SetPlan(ClientMessage):
    """Turn plan mode (brain lock) on or off (TD-4603).

    While on, every completion is ``brain`` and ``set_tier`` to
    worker or validator is refused. Not a plan document.
    """

    type: Literal["set_plan"] = "set_plan"
    session_id: str
    on: bool


#: Whether a chat asks before it acts (TD-5586): ``ask`` asks as the policy says,
#: ``free`` does not, and ``at_end`` asks about everything once, when the turn has ended
#: (TD-5593).
ChatPermissions = Literal["ask", "at_end", "free"]


#: @guide Choose whether this chat asks before it acts (TD-5586): `ask`, `at_end`, or
#: `free` for this chat what skip-all is for every chat. `at_end` holds what would ask,
#: refuses it for now and lists it when the turn has ended (`asks_waiting`, TD-5593);
#: cards that are open already stay open. It is refused with `engine_mismatch` in a chat
#: on the Grok engine, which can't go on without the answer. `free` releases the chat's
#: waiting cards and holds until it is changed, over a restart too; `never` rules, the
#: project's fence and typed limits hold as before. The choice is also the one the next
#: new chat in the project starts with, kept in the app's own data and never in the
#: project. Turning it to `free` is refused with `managed_by_policy` when the machine
#: policy pins `policy.skip_all`, is the phone permission `approval_switches` from a paired
#: phone, and is never open to another computer. Acked with `chat_permissions`.
class SetPermissions(ClientMessage):
    """Choose whether one chat asks before it acts (TD-5586)."""

    type: Literal["set_permissions"] = "set_permissions"
    session_id: str
    permissions: ChatPermissions


#: @guide Answer what `asks_waiting` lists (TD-5593), by the `id` of each: `allow` a call,
#: a file or the plan, `deny` it, or give `answers` to a question, one per question in
#: order (a question under `deny` stays with what the agent assumed). What is not named
#: goes on waiting. Each yes is for that very call, once, until the turn that reads it has
#: ended. It sends a message that says what was answered: a turn starts with it, or the
#: running one reads it. Refused with `no_held_ask`, `bad_answer`, `session_not_running`
#: or `message_not_saved`, and then nothing changed. It is open to whoever may `approve`.
class AnswerHeldAsks(ClientMessage):
    """Answer what a chat held for the end, all at once (TD-5593)."""

    type: Literal["answer_held_asks"] = "answer_held_asks"
    session_id: str
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    answers: dict[str, list[QuestionAnswer]] = Field(default_factory=dict)


#: @guide Retarget this session at a catalog preset. Refused mid-turn. Refused with
#: `engine_mismatch` when the preset names another engine than the session's, or has no
#: tiers and the session runs TST Desk's own loop: a session keeps the engine it started
#: on (TD-5239). Does not write Settings. Acked with `session_list` (TD-1721).
class SetSessionPreset(ClientMessage):
    """Retarget this session at a catalog preset (TD-1721).

    Settings' ``set_preset`` stays the machine-wide default for new
    sessions. This verb writes the preset *name* onto the session
    record — not a forked config tree — and is refused while a turn
    is running. Acked with ``session_list``; the title bar follows
    the ``tier_state`` the session log also emits.
    """

    type: Literal["set_session_preset"] = "set_session_preset"
    session_id: str
    name: str = Field(min_length=1)


#: @guide Settings → Model (TD-5241): ask for one catalog preset's roles, `name`, so the
#: page can edit a preset that is not the active one. Read-only; it switches nothing.
#: Not a machine-peer verb. Answered with `preset_roles`.
class GetPresetRoles(ClientMessage):
    """Ask for one catalog entry's roles, to edit it (TD-5241).

    ``setup_state`` describes the active entry's roles. Settings → Model can
    edit any entry, so it asks for the one it is showing. Read-only.
    Answered with ``preset_roles``.
    """

    type: Literal["get_preset_roles"] = "get_preset_roles"
    name: str = Field(min_length=1)


#: @guide Sent when the picker opens (TD-5240): ask whether each catalog preset can run
#: right now. The daemon looks for each bound key in the keychain (presence only), asks
#: each server on this computer whether anything answers at its `/models` (no key,
#: loopback only), and looks for the Grok CLI for a preset on the Grok engine. No
#: provider is contacted. From a remote peer (a paired phone) the servers on this
#: computer are not asked either, and read as ready: asking them is for the person at
#: the computer (TD-5242). Not a machine-peer verb. Answered with `preset_readiness`.
class CheckPresets(ClientMessage):
    """Ask whether each model on the picker can run right now (TD-5240).

    Sent when the person opens the picker. The daemon looks for each bound
    key in the keychain (presence only), asks each server on this computer
    whether it is there, and looks for the Grok CLI for a Grok entry. No
    key is sent anywhere and no provider is contacted. Answered with
    ``preset_readiness``.
    """

    type: Literal["check_presets"] = "check_presets"


#: @guide The picker's click (TD-5235): `session_id` switches that chat to preset
#: `name`, `make_default` also (or only) makes it the preset new chats use. Everything
#: is checked before anything changes. An idle chat switches now, and so does one whose
#: turn waits for its model server (the turn goes on with the new model); a chat with a
#: turn running keeps the switch as pending and takes it when that turn completes
#: (`tier_state.pending_preset` names it; a later switch replaces it, one back to the
#: chat's own preset cancels it; it is not kept across a daemon restart); a chat with no
#: live loop has the name recorded. Refused with `engine_mismatch` like
#: `set_session_preset`. Not a machine-peer verb. Acked with `setup_state` when the
#: default changed, else `session_list`.
class SwitchPreset(ClientMessage):
    """One switch: this chat, the model new chats use, or both (TD-5235).

    ``session_id`` names the chat to switch; ``make_default`` also (or only)
    makes ``name`` the model new chats use. Everything is checked before
    anything changes, so "both" never half-applies. For the chat:

    - idle: switched now, with the entry's context settings and any effort
      it names (TD-5234);
    - a turn running: kept as pending and applied when that turn completes,
      so the next turn runs on it. ``tier_state.pending_preset`` says so.
      A later switch replaces it; one back to the chat's own model cancels;
    - no live loop (restored with no conversation): the name is recorded.

    A chat keeps its engine (TD-5239), so an entry on another engine is
    refused with ``engine_mismatch``; ``new_session`` with ``preset``
    starts a chat on it instead. Acked with ``setup_state`` when the
    default changed, else ``session_list``.
    """

    type: Literal["switch_preset"] = "switch_preset"
    name: str = Field(min_length=1)
    session_id: str | None = None
    make_default: bool = False


#: @guide Ask for the resolved steering stack, token counts, and skills (TD-4502).
class GetInstructionStack(ClientMessage):
    """Request the current instruction stack for a session."""

    type: Literal["get_instruction_stack"] = "get_instruction_stack"
    session_id: str


#: @guide Ask for the session's active hooks (user config, and the workspace's once
#: trusted) with each one's last run (TD-5134). Answered with `hooks_state`.
class GetHooks(ClientMessage):
    """Request the session's active hooks and their last results (TD-5134)."""

    type: Literal["get_hooks"] = "get_hooks"
    session_id: str


#: @guide List a workspace's Instructions files (`AGENTS.md` / `CLAUDE.md` fallback,
#: then `.tst/rules/*`). Human path (TD-2802).
class ListInstructions(ClientMessage):
    """List a workspace's Instructions files (TD-2802). Human path."""

    type: Literal["list_instructions"] = "list_instructions"
    workspace_path: str


#: @guide List a workspace's slash commands (`.tst/commands/*` and
#: `~/.tstdesk/commands/*`, with `.claude/commands/` fallback). Human path (TD-4501).
class ListCommands(ClientMessage):
    """List a workspace's slash commands (TD-4501). Human path."""

    type: Literal["list_commands"] = "list_commands"
    workspace_path: str


#: @guide List a workspace's Memory files (`.tst/memory/*.md`). Human path (TD-2601).
class ListMemory(ClientMessage):
    """List a workspace's Memory files (TD-2601). Human path."""

    type: Literal["list_memory"] = "list_memory"
    workspace_path: str


#: @guide Save an edit from the Memory pane through the memory commit path. Never a tool
#: (TD-2602).
class SaveMemory(ClientMessage):
    """Save an edit from the Memory pane (TD-2602). Human path, never a tool."""

    type: Literal["save_memory"] = "save_memory"
    workspace_path: str
    path: str = Field(min_length=1)
    content: str


#: @guide Create a `.tst/rules/` file on the human path. Never a tool call (TD-2802).
class CreateRule(ClientMessage):
    """Create a ``.tst/rules/`` file (TD-2802). Human path, never a tool."""

    type: Literal["create_rule"] = "create_rule"
    workspace_path: str
    name: str = Field(min_length=1)


#: @guide Load `.tst/autonomy/CHARTER.md` for the project home Charter column. Human
#: path (TD-4002).
class GetCharter(ClientMessage):
    """Load a workspace's signed charter (TD-4002). Human path."""

    type: Literal["get_charter"] = "get_charter"
    workspace_path: str


#: @guide Write the charter as structured fields, as the human. Never a tool. Does not
#: commit (TD-4002).
class SaveCharter(ClientMessage):
    """Write the charter as the human (TD-4002). Never a tool.

    ``charter`` is a mapping, not a second schema: the daemon renders
    YAML and runs :func:`tstd.autonomy.charter.parse_charter` so unknown
    keys and missing fields fail with the field name.  Does not commit.
    """

    type: Literal["save_charter"] = "save_charter"
    workspace_path: str
    charter: dict[str, Any]
    notes: str = ""


#: @guide Sign the charter (commit), refuse unless the container is live, then launch the
#: unattended run. Human path. Does not open an interactive chat session (TD-4003,
#: TD-4101). From a paired phone this is the phone permission `unattended_runs`
#: (TD-5298).
class StartAutonomy(ClientMessage):
    """Sign the charter and start an autonomous run (TD-4003). Human path.

    Optional ``charter`` is the same loose mapping ``save_charter``
    takes: write, then commit, then refuse unless the charter gate and
    the container are both live. Does not open an interactive session.
    """

    type: Literal["start_autonomy"] = "start_autonomy"
    workspace_path: str
    charter: dict[str, Any] | None = None
    notes: str = ""


#: @guide List `.tst/context/pins.yaml` for the project home Context column (TD-2804).
class ListPins(ClientMessage):
    """List a workspace's context pins (TD-2804). Human path."""

    type: Literal["list_pins"] = "list_pins"
    workspace_path: str


#: @guide Pin a workspace file or folder. Outside the wall is refused.
class AddPin(ClientMessage):
    """Pin a workspace file or folder (TD-2804). Human path."""

    type: Literal["add_pin"] = "add_pin"
    workspace_path: str
    path: str = Field(min_length=1)


#: @guide Unpin a path. The file stays.
class RemovePin(ClientMessage):
    """Unpin a path without deleting the file (TD-2804)."""

    type: Literal["remove_pin"] = "remove_pin"
    workspace_path: str
    path: str = Field(min_length=1)


#: @guide Accept a distill proposal as proposed (TD-2401).
class MemoryAccept(ClientMessage):
    """Accept a distill proposal as-is (TD-2401). Write is TD-2402."""

    type: Literal["memory_accept"] = "memory_accept"
    session_id: str
    proposal_id: str


class MemoryFileEdit(BaseModel):
    """One edited file in a ``memory_edit`` (empty content is a delete)."""

    path: str = Field(min_length=1)
    content: str


#: @guide Accept a distill proposal with edited file bytes (TD-2401).
class MemoryEdit(ClientMessage):
    """Accept a distill proposal with edited bytes (TD-2401 / TD-2403)."""

    type: Literal["memory_edit"] = "memory_edit"
    session_id: str
    proposal_id: str
    files: list[MemoryFileEdit]


#: @guide Reject a distill proposal. Writes nothing.
class MemoryReject(ClientMessage):
    """Reject a distill proposal. Writes nothing (TD-2401)."""

    type: Literal["memory_reject"] = "memory_reject"
    session_id: str
    proposal_id: str


#: @guide Write an agent-proposed steering edit as proposed (TD-5140). The daemon writes
#: it, never a tool, after checking the path is still a proposable steering file in the
#: workspace and the file still holds what the diff was built against; a changed file is
#: refused with `steering_proposal_stale` and a fresh `steering_proposal` replaces the
#: card. A closed or unknown id is `no_steering_proposal`. Loopback only.
class SteeringAccept(ClientMessage):
    """Write a parked steering proposal as proposed (TD-5140).

    The daemon writes the file, never ``fs_write``. Loopback only.
    """

    type: Literal["steering_accept"] = "steering_accept"
    session_id: str
    proposal_id: str


#: @guide Write an agent-proposed steering edit with the user's own `content` (Edit,
#: then Save). Same checks as `steering_accept`; empty content is refused
#: (`steering_edit_empty`), and so is content the session log's secret scrub would
#: change (`steering_secret_shaped`), since the logged diff must show what was written.
#: Loopback only (TD-5140).
class SteeringEdit(ClientMessage):
    """Write a parked steering proposal with the user's edited text (TD-5140)."""

    type: Literal["steering_edit"] = "steering_edit"
    session_id: str
    proposal_id: str
    content: str


#: @guide Reject an agent-proposed steering edit. Writes nothing; logged as a
#: `steering_decision` (TD-5140). Not a machine-peer verb.
class SteeringReject(ClientMessage):
    """Reject a steering proposal. Writes nothing; logged (TD-5140)."""

    type: Literal["steering_reject"] = "steering_reject"
    session_id: str
    proposal_id: str


#: @guide Run distill for this session (TD-2302). Not a kill.
class EndSession(ClientMessage):
    """Run distill for one session (TD-2302). Not a kill."""

    type: Literal["end_session"] = "end_session"
    session_id: str


#: @guide Ask the daemon to shut down cleanly. Sent by the supervising host.
#: `stop_work` stops every open turn first, as the person's Stop does (TD-5603).
#: `loopback_only` from any phone, granted or not (TD-5301).
class Shutdown(ClientMessage):
    """Ask the daemon to shut down cleanly (sent by the supervising host)."""

    type: Literal["shutdown"] = "shutdown"
    #: TD-5603: end all work first, as Stop does in each chat, so that none of it goes on
    #: after the next start. Without it, open turns go on then.
    stop_work: bool = False


#: @guide Before a restart: wait up to `timeout_s` for open turns (not for one that
#: waits for its model server: it goes on after the restart), then refuse every verb
#: that starts a turn (`user_message`, `send_queued`, `submit_line_comments`,
#: `fork_from`, `run_grok_command`, `approve_grok_plan`, `start_autonomy`, `run_job`)
#: with `daemon_draining` (and `in_reply_to`, the refused verb) for `hold_s` more. Due
#: jobs wait too; approve, deny, stop and resume still pass. `0`/`0` releases, and a
#: release, a later drain or shutdown ends a drain's wait early. Loopback only
#: (`loopback_only` for a phone or a paired computer). Answered with `drain_result`.
#: Sent by `tst drain` (TD-5023). With `between_steps` (additive, TD-5603) open turns
#: needn't end: each waits at its next step, as `paused`, and `user_message`,
#: `send_queued`, `submit_line_comments`, `fork_from` and `retry_turn` are taken; their
#: turns begin after the hold. With `running` empty nothing is lost by a restart. Sent
#: by the app before an update.
class Drain(ClientMessage):
    """Let open turns finish ahead of a restart (TD-5023). Loopback only.

    New turns on this computer's sessions are refused with
    ``daemon_draining`` while the daemon waits up to ``timeout_s`` for the
    open ones, and for ``hold_s`` after, so the restart that follows cuts
    nothing. The hold ends by itself. ``timeout_s=0, hold_s=0`` releases
    a hold at once. Answered with ``drain_result``.

    With ``between_steps`` a turn needn't end first (TD-5603): it waits at its
    next step, listed as ``paused``, and goes on after the restart or when the
    hold ends. Messages are taken meanwhile, and their turns begin then.

    Sent by ``tst drain`` and, before an update, by the app; not by the window.
    """

    type: Literal["drain"] = "drain"
    between_steps: bool = False
    #: 0..600, default 30.
    timeout_s: int = Field(default=30, ge=0, le=600)
    #: 0..600, default 120.
    hold_s: int = Field(default=120, ge=0, le=600)


#: @guide Ask for the current session list. A viewer's list also carries every paired
#: computer's cached rows, answered from the cache without dialing (TD-5015).
class ListSessions(ClientMessage):
    """Request the current session list (id, workspace, state, timestamps)."""

    type: Literal["list_sessions"] = "list_sessions"


#: @guide Search what this computer's sessions said: `query` (up to 500 characters) and
#: `limit` (1 to 200, default 50). Answered with `session_search_results` from the local
#: full-text index, `session_index.db` in the data dir (TD-5129). Nothing leaves the
#: computer.
class SearchSessions(ClientMessage):
    """Search what this computer's sessions said (TD-5129). The rail's search box.

    Answered with ``session_search_results`` from the local full-text
    index; nothing leaves the computer.
    """

    type: Literal["search_sessions"] = "search_sessions"
    #: Up to 500 characters.
    query: str = Field(max_length=500)
    #: 1..200, default 50.
    limit: int = Field(default=50, ge=1, le=200)


#: @guide Create a fresh session in an existing session's workspace: the folder it was
#: opened on, never its worktree, so a git folder gets another worktree (TD-5126). An
#: optional `preset` opens the new session on that catalog preset, with its engine,
#: instead of the active one (TD-5235); it changes neither the active preset nor the
#: anchor session. Every refusal names `in_reply_to` (TD-5527), so the window gives the
#: message box back to the chat in view at once.
class NewSession(ClientMessage):
    """Create a fresh session in an existing session's workspace (TD-1701).

    The sidebar's New action anchors on the attached session rather than a
    path: the registry is the source of truth for which workspace a session
    belongs to, so the client never carries a path it may have lost across
    a restart.  The daemon wires the new session exactly like
    ``open_workspace`` and replies with its first event (``session_state``).
    """

    type: Literal["new_session"] = "new_session"
    session_id: str
    #: TD-5235: the catalog entry the new chat opens on, with that entry's
    #: engine. None is the model new chats use, as before.
    preset: str | None = None


#: @always archived
#: @guide File a session away, or restore it. Never a kill.
class ArchiveSession(ClientMessage):
    """File a session away, or restore it (TD-1715).

    Archiving is a filing action, never a kill: an archived session keeps
    its loop, its event log, and any turn already in flight.  The daemon
    answers with a refreshed ``session_list``.
    """

    type: Literal["archive_session"] = "archive_session"
    session_id: str
    archived: bool = True


#: @always starred
#: @guide Star or unstar a session. Machine-wide. Acked with `session_list` (TD-3003).
class SetSessionStar(ClientMessage):
    """Star or unstar a session on this machine (TD-3003).

    Stars live in the user data dir, not the workspace. Allowed mid-turn:
    metadata only. The daemon answers with a refreshed ``session_list``.
    """

    type: Literal["set_session_star"] = "set_session_star"
    session_id: str
    starred: bool = True


#: @guide Destroy a session and its event log. Refused mid-turn. Its worktree goes too
#: when unchanged; one with changes, commits on any branch or none, or results git
#: ignores stays on disk (TD-5126, TD-5532).
class DeleteSession(ClientMessage):
    """Destroy a session and its event log (TD-1715).

    Irreversible, so the client confirms first.  Refused while a turn is in
    flight — the answer the user is waiting on would vanish mid-sentence.
    The append-only audit log is untouched: it is the forensic record
    (§2.2), not the session's history.  Answered with ``session_list``.

    The refusal is ``session_busy``.
    """

    type: Literal["delete_session"] = "delete_session"
    session_id: str


#: @guide Reassign a session to another workspace, keeping its id and log.
class MoveSession(ClientMessage):
    """Reassign a session to another workspace (TD-1715 move to project).

    The session, its id, and its event log all survive — only the working
    context moves, so the agent's cwd and boundary root change on the next
    turn.  The daemon validates the target and re-resolves the boundary and
    policy from it.  Refused while a turn is in flight, because the running
    turn is already executing against the old root.  Answered with
    ``session_list``.

    The refusal is ``session_busy``.
    """

    type: Literal["move_session"] = "move_session"
    session_id: str
    workspace_path: str = Field(min_length=1)


#: @guide Set a session's display title, or restore the auto-title when empty. Metadata
#: only.
class RenameSession(ClientMessage):
    """Rename a session, or restore its auto-title (TD-3002).

    Metadata only: allowed while a turn is in flight. An empty or
    whitespace-only title restores the first-message auto-title (or
    leaves the row untitled, so the rail says "New chat").
    The daemon answers with a refreshed ``session_list``.
    """

    type: Literal["rename_session"] = "rename_session"
    session_id: str
    title: str


#: @guide Close a session's git worktree (TD-5126). `action` is `keep` (folder and
#: branch stay on disk), `merge` (commit its changes, merge the branch or commit checked
#: out there into the main checkout and copy the results git ignores there; refused with
#: nothing changed on a conflict or a mid-merge checkout) or `remove`. An unchanged
#: worktree is removed whatever `action` says; with no `action`, one with changes is
#: refused with `worktree_has_changes`, whose message names what it holds a line each
#: (TD-5532), so the window can ask. The session then works in the folder it was opened
#: on. Refused mid-turn (`session_busy`) and while setup runs (`worktree_busy`). A
#: `worktree_failed` with `check_lacks` is a merge the repository's own check refused,
#: seemingly for want of something the copy lacks; `skip_check` merges without that check
#: (TD-5608). Acked with `session_list`. Not a machine-peer verb.
class CloseWorktree(ClientMessage):
    """Close a session's git worktree (TD-5126).

    ``action`` is what happens to a worktree with changes: ``keep`` leaves
    its folder and branch on disk, ``merge`` commits its changes on the
    branch checked out there, merges that branch into the main checkout
    and copies the results git ignores there, ``remove`` deletes both. An
    unchanged worktree is removed whatever ``action`` says, and with no
    ``action`` a changed one is refused with ``worktree_has_changes``,
    whose message names what it holds, a line each (TD-5532), so the
    window can ask. Either way the session then works in the main
    checkout. Refused mid-turn. Answered with ``session_list``.

    ``files`` goes with ``merge``: of the refusal's ``files``, those to
    commit (TD-5581). The others stay in the worktree's folder, which is then
    kept. None, as older windows send, commits all of them.

    ``skip_check`` goes with ``merge`` too: the repository's own check before a
    commit is not run (TD-5608). It is the person's button beside a refusal that
    carries ``check_lacks``; nothing in the daemon sets it.
    """

    type: Literal["close_worktree"] = "close_worktree"
    session_id: str
    action: Literal["keep", "merge", "remove"] | None = None
    files: list[str] | None = None
    skip_check: bool = False


#: @guide Ask for the onboarding state: key presence, presets, active preset.
class GetSetupState(ClientMessage):
    """Request the onboarding setup state (TD-1101 first-run wizard).

    The daemon answers with a ``setup_state`` event: whether an API key is
    stored, the declared presets, and the active one.
    """

    type: Literal["get_setup_state"] = "get_setup_state"


#: @guide Store an API key in the OS keychain. Optional `base_url` is the host that key
#: talks to (TD-1722). From a paired phone this is the phone permission
#: `models_and_keys` (`phone_permission_off` without it, TD-5296).
class SetApiKey(ClientMessage):
    """Store an API key in the OS keychain (TD-1101, TD-1717, TD-1722).

    The key never appears in any event, log, or audit record — the ack is a
    refreshed ``setup_state`` event whose ``has_api_key`` flips true.
    ``credential`` is the catalog id (default ``openrouter``). ``name``
    creates or updates the display name; omitted keeps the existing name
    or titles the id. ``base_url`` is the OpenAI-compatible host this key
    talks to (TD-1722). Omitted leaves or inherits; empty clears so the
    preset URL stays in charge.
    """

    type: Literal["set_api_key"] = "set_api_key"
    api_key: str = Field(min_length=1)
    #: TD-1717: catalog id (default openrouter) and optional display name.
    credential: str | None = None
    name: str | None = None
    #: TD-1722: OpenAI-compatible host this key talks to. Omitted leaves or inherits;
    #: empty clears so the preset URL stays in charge.
    base_url: str | None = None


#: @guide Probe a key with one cheap live call. A saved key is probed only at a model
#: that uses it or at its own host (TD-5182).
class ValidateApiKey(ClientMessage):
    """Probe a key with one cheap live call (TD-1101, TD-1106, TD-1717).

    With ``api_key`` set, the key currently typed in the wizard is checked
    directly — validation never depends on keychain state.  Without it,
    the stored key is probed.  ``credential`` selects which stored key
    when more than one exists.  The daemon answers with
    ``api_key_validated``; the key itself never appears in any event, log,
    or audit record.
    """

    type: Literal["validate_api_key"] = "validate_api_key"
    #: TD-1106: when present, the typed key is checked directly instead of the stored
    #: one — validation never depends on keychain state.
    api_key: str | None = None
    #: TD-1717: which named key to probe when more than one is stored.
    credential: str | None = None


#: @guide Remove an API key from the OS keychain. Only an API key's id, never another
#: keychain item (TD-5182).
class DeleteApiKey(ClientMessage):
    """Remove an API key from the OS keychain (TD-1102, TD-1717).

    ``provider`` is the credential id (kept for the existing wire). The
    catalog row stays so the name can be re-keyed. The daemon answers
    with a refreshed ``setup_state``, same ack pattern as ``set_api_key``.

    ``has_api_key`` flips false there.
    """

    type: Literal["delete_api_key"] = "delete_api_key"
    provider: str = "openrouter"


#: @guide "Add a model": list a server's `/models`, with the typed key sent only to that
#: URL (TD-5172). A saved `credential` must be a saved key, and is sent only to its own
#: server (TD-5182).
class ListEndpointModels(ClientMessage):
    """List the models an OpenAI-compatible server offers (TD-5172).

    The "Add a model" walkthrough's model step: ``GET {base_url}/models``
    with ``api_key`` (typed, not stored yet) or the stored ``credential``
    as the bearer token. User-initiated, to the URL the user typed. The key
    never appears in the reply. Answered with ``endpoint_models``.

    A typed key is sent only to ``base_url`` and never stored by this call.
    """

    type: Literal["list_endpoint_models"] = "list_endpoint_models"
    base_url: str = Field(min_length=1)
    api_key: str | None = None
    credential: str | None = None


#: @guide "Find models on this computer": ask each loopback `local_servers` entry for
#: `/models`, no key, on the user's click only (TD-5180).
class ScanLocalServers(ClientMessage):
    """Ask the configured loopback servers for their models (TD-5180).

    "Find models on this computer" in the walkthrough's URL step. Sent only
    when the user clicks it; each ``local_servers`` entry from the config is
    asked for ``/models`` with no key. Answered with ``local_servers``.
    """

    type: Literal["scan_local_servers"] = "scan_local_servers"


#: @guide "Add a model": store the key, write a single-model preset, make it active.
#: Acked with `setup_state`. From a paired phone this is the phone permission
#: `models_and_keys` (`phone_permission_off` without it, TD-5296).
class AddModel(ClientMessage):
    """Add a single-model entry to the picker and make it active (TD-5172).

    Writes one preset with ``slug`` on all three tiers, ``label`` and
    ``description`` to the user's ``config.yaml``. ``api_key``, when set,
    is stored in the OS keychain under a new named key (never in the
    file); ``credential`` reuses a stored one instead. Neither on a
    loopback ``base_url`` means no key. Acked with ``setup_state``.
    """

    type: Literal["add_model"] = "add_model"
    label: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=120)
    base_url: str = Field(min_length=1)
    slug: str = Field(min_length=1)
    api_key: str | None = None
    credential: str | None = None
    context_window: int | None = Field(default=None, gt=0)
    input_price: float | None = Field(default=None, ge=0)
    output_price: float | None = Field(default=None, ge=0)
    #: TD-5526: the server's prices for reading and storing cached input, as its list
    #: gives them. Additive.
    cache_read_price: float | None = Field(default=None, ge=0)
    cache_write_price: float | None = Field(default=None, ge=0)


#: @guide Send one short test message to a preset's model (default: the active one).
class TestModel(ClientMessage):
    """Send one short test message to a preset's model (TD-5172).

    ``preset`` omitted is the active one. Answered with ``model_tested``.
    """

    __test__ = False  # not a pytest class
    type: Literal["test_model"] = "test_model"
    preset: str | None = None


#: @guide Choose the active model preset.
class SetPreset(ClientMessage):
    """Pick the active model preset (TD-1101); applied to new sessions."""

    type: Literal["set_preset"] = "set_preset"
    name: str = Field(min_length=1)


#: @guide Settings → Model, "Duplicate": copy the `source` entry under a new `label`.
#: The daemon derives the new key and writes every role out in full, so the copy shares
#: no YAML anchor with the original. The active entry does not change. Acked with
#: `setup_state` (TD-5237).
class DuplicatePreset(ClientMessage):
    """Copy one catalog entry as a new one (TD-5237).

    Settings' "Duplicate". The copy gets ``label`` and a key the daemon
    derives from it; every role is written out in full, so it shares
    nothing with ``source``. The active entry does not change. Narrow: a
    name and a label cannot carry a secret. Acked with ``setup_state``.
    """

    type: Literal["duplicate_preset"] = "duplicate_preset"
    source: str = Field(min_length=1)
    label: str = Field(min_length=1, max_length=40)


#: @guide Settings → Model, "Rename": a new `label` (and `description`, when sent) for
#: one entry. The entry's key never changes. Acked with `setup_state` (TD-5237).
class SetPresetLabel(ClientMessage):
    """Give one catalog entry a new label (TD-5237).

    Settings' "Rename". The entry's key is its permanent id (sessions and
    scheduled jobs store it) and never changes. ``description`` omitted
    keeps the stored one; empty removes it. Acked with ``setup_state``.
    """

    type: Literal["set_preset_label"] = "set_preset_label"
    name: str = Field(min_length=1)
    label: str = Field(min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=120)


#: @guide Settings → Engine, "Add Grok to your models": write one catalog entry that is
#: `engine: grok` and names no model or key (TD-5239), labelled `label` (default
#: `Grok`). Refused with `grok_unavailable` when the Grok CLI is not found on this
#: computer, and when an entry already names the Grok engine. The active entry does not
#: change. Acked with `setup_state` (TD-5258).
class AddGrokPreset(ClientMessage):
    """Put the Grok CLI on the model list (TD-5258).

    Settings → Engine, "Add Grok to your models". Writes one catalog entry
    that is ``engine: grok`` and names no model or key (TD-5239). Refused
    when the Grok CLI is not found on this computer, or an entry already
    names the Grok engine. The model new chats use does not change. Acked
    with ``setup_state``.
    """

    type: Literal["add_grok_preset"] = "add_grok_preset"
    label: str = Field(default="Grok", min_length=1, max_length=40)


#: @guide Settings → Model, "Remove": take one entry out of the catalog. This computer's
#: window only. Refused while `computer_use.local_worker_preset` names it or another
#: entry reuses part of it. Removing the active entry makes the first one left active;
#: an open chat keeps the model it opened with. No key is deleted. Acked with
#: `setup_state` (TD-5237).
class DeletePreset(ClientMessage):
    """Remove one catalog entry (TD-5237).

    Refused while ``computer_use.local_worker_preset`` names it or another
    entry reuses part of it. Removing the active entry makes the first one
    left active. A chat already on it keeps the model it opened with until
    it is switched. No key is deleted. Acked with ``setup_state``.

    This computer's window only.
    """

    type: Literal["delete_preset"] = "delete_preset"
    name: str = Field(min_length=1)


#: @guide Choose the agent engine for new sessions (`native` or `grok`). Acked with
#: `setup_state`.
class SetEngine(ClientMessage):
    """Pick the agent engine for new sessions (native TST loop or Grok ACP)."""

    type: Literal["set_engine"] = "set_engine"
    kind: Literal["native", "grok"]


#: @guide Switch the live Grok ACP session mode.
class SetGrokMode(ClientMessage):
    """Switch the live Grok ACP session mode (plan / default / yolo)."""

    type: Literal["set_grok_mode"] = "set_grok_mode"
    session_id: str
    mode: str = Field(min_length=1)


#: @guide Enqueue `/{name} {argument}` as the next Grok prompt. Refused with
#: `session_busy` while the session restores files or closes its worktree (TD-5161).
class RunGrokCommand(ClientMessage):
    """Send a Grok slash command as the next prompt (``/{name} {argument}``)."""

    type: Literal["run_grok_command"] = "run_grok_command"
    session_id: str
    name: str = Field(min_length=1)
    argument: str = ""


#: @guide List TUI sessions on disk under `~/.grok/sessions`.
class ListGrokSessions(ClientMessage):
    """Ask for TUI sessions stored under ``~/.grok/sessions``."""

    type: Literal["list_grok_sessions"] = "list_grok_sessions"


#: @guide Open `grok --resume` in the user's terminal for this session's Grok id.
class OpenInTerminal(ClientMessage):
    """Open the real Grok TUI on this session's Grok id (``grok --resume``)."""

    type: Literal["open_in_terminal"] = "open_in_terminal"
    session_id: str


#: @guide Tell Grok to approve the current plan and implement. Refused with
#: `session_busy` while the session restores files or closes its worktree (TD-5161).
class ApproveGrokPlan(ClientMessage):
    """Tell Grok to approve the current plan and start implementing."""

    type: Literal["approve_grok_plan"] = "approve_grok_plan"
    session_id: str
    comment: str = ""


#: @guide List MCP / skills / plugins discovered in `~/.grok` (no secrets).
class ListGrokExtensions(ClientMessage):
    """Ask for MCP / skills / plugins discovered in ``~/.grok`` (no secrets)."""

    type: Literal["list_grok_extensions"] = "list_grok_extensions"


#: @always spend_usd
#: @guide Set or clear the workspace's session spend budget (`caps.spend_usd` in
#: `.tst/config.yaml`). Null removes it: no spend limit. A number pauses the chat
#: there. Acked with `boundary_update`.
class SetSpendCap(ClientMessage):
    """Set or clear this workspace's session spend budget.

    ``spend_usd`` omitted or null removes ``caps.spend_usd`` from
    ``.tst/config.yaml``: the chat has no spend limit and the title bar
    shows no budget. A number pauses the chat there and is what the title
    bar prints. Acked with ``boundary_update``.
    """

    type: Literal["set_spend_cap"] = "set_spend_cap"
    session_id: str
    spend_usd: float | None = None

    @field_validator("spend_usd")
    @classmethod
    def _spend_non_negative(cls, value: float | None) -> float | None:
        """Not below 0."""
        if value is not None and value < 0:
            raise ValueError("spend_usd must be >= 0")
        return value


#: @guide Trust or decline the workspace's `.tst/config.yaml` when it loosens anything,
#: naming the `sha256` the card showed (TD-5113). A file that changed since is refused
#: with `workspace_config_changed` and re-announced. The decision is stored per
#: workspace in the data dir and applies to every live session there; acked with their
#: `boundary_update`. It also covers the same bytes in the session's project folder and
#: its worktrees, and a trust runs a `worktree.setup` it was holding in that session
#: (TD-5126). Only this computer's own window may send it (`loopback_only` otherwise).
class TrustWorkspaceConfig(ClientMessage):
    """Trust or decline the session's workspace config (TD-5113).

    ``sha256`` is the hash the trust card showed (``boundary_update``
    ``config_trust.sha256``). A file that changed since is refused with
    ``workspace_config_changed`` and re-announced, so a decision only ever
    covers the bytes the user read. The decision applies to every live
    session on that workspace and is acked with their ``boundary_update``.
    Only this computer's own window may send it.
    """

    type: Literal["trust_workspace_config"] = "trust_workspace_config"
    session_id: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    trust: bool


#: @guide Set the model slug for one tier of one preset, then refresh that tier's prices
#: and limits from its model card (TD-5185).
class SetTierSlug(ClientMessage):
    """Name the model one tier of one preset uses (TD-1703).

    Deliberately narrow rather than a general ``update_config``: §2.2 forbids
    a secret reaching a config file, and a message that carries only a tier
    name and a slug cannot smuggle one in by construction.  Widening this
    later is easy; narrowing a shipped message is not.

    Persisted to the user's ``config.yaml`` — never the packaged copy, which
    an upgrade overwrites — and acked with ``setup_state``, same as
    ``set_preset``.  Applied to new sessions.
    """

    type: Literal["set_tier_slug"] = "set_tier_slug"
    preset: str = Field(min_length=1)
    tier: str = Field(min_length=1)
    slug: str = Field(min_length=1)


#: @guide Give one tier of one preset its own entry in config.yaml where it shares one
#: through a YAML anchor; nothing the file means changes. Acked with `setup_state`
#: (SETMODEL-02).
class SplitSharedRole(ClientMessage):
    """Give one role its own entry where it shares one through a YAML anchor.

    SETMODEL-02, as the audit of 0.5.8 found it: the window could neither
    show that a role shared its entry nor split it. The split changes no
    value the file means; it only stops the next edit spreading. Acked with
    ``setup_state``.
    """

    type: Literal["split_shared_role"] = "split_shared_role"
    preset: str = Field(min_length=1)
    tier: str = Field(min_length=1)


#: @guide A team's "Brain opens every message" switch:
#: `presets.<preset>.brain_every_message`, written through the config editor's checked
#: write. Acked with `setup_state` (JOURNEY1-10).
class SetBrainEveryMessage(ClientMessage):
    """A team's "Brain opens every message" switch (JOURNEY1-10).

    Narrow like ``set_tier_slug``: one entry name and a boolean. Written to
    ``presets.<preset>.brain_every_message`` through the config editor's
    checked write; acked with ``setup_state``. Applies from a chat's next
    message.
    """

    type: Literal["set_brain_every_message"] = "set_brain_every_message"
    preset: str = Field(min_length=1)
    on: bool


#: @guide Create or rename a named API key without touching the secret (TD-1717).
#: Optional `base_url` sets or clears the host that key talks to (TD-1722). From a
#: paired phone this is the phone permission `models_and_keys` (`phone_permission_off`
#: without it, TD-5296); changing or clearing an existing key's host so it would go to
#: another server is `loopback_only` from a phone even with it (TD-5301).
class SetCredential(ClientMessage):
    """Create or rename a named API key without touching the secret (TD-1717).

    ``credential`` omitted slugifies ``name`` into a new id. Present, it
    renames that catalog row. ``base_url`` sets the host that key talks to
    (TD-1722): omitted leaves an existing host, empty clears it so the
    preset URL stays in charge. Acked with ``setup_state``.
    """

    type: Literal["set_credential"] = "set_credential"
    name: str = Field(min_length=1, max_length=40)
    credential: str | None = None
    #: TD-1722: host this key talks to. Omitted leaves an existing host; empty clears it
    #: so the preset URL stays in charge.
    base_url: str | None = None


#: @guide Remove a named key, its secret, and tier bindings (TD-1717).
class DeleteCredential(ClientMessage):
    """Remove a named key: catalog row, secret, and tier bindings (TD-1717)."""

    type: Literal["delete_credential"] = "delete_credential"
    credential: str = Field(min_length=1)


#: @always credential
#: @guide Bind a named API key to one tier of one preset (TD-1717). That key's
#: `base_url` is the host the tier calls when set (TD-1718). From a paired phone this is
#: the phone permission `models_and_keys` (`phone_permission_off` without it, TD-5296);
#: binding a key saved without a host to a model on a server it does not already go to
#: is `loopback_only` from a phone even with it (TD-5301).
class SetTierCredential(ClientMessage):
    """Bind a named key to one tier of one preset (TD-1717).

    Empty ``credential`` unbinds. Narrow like ``set_tier_slug``: this
    cannot smuggle a secret into ``config.yaml``. Acked with ``setup_state``.
    """

    type: Literal["set_tier_credential"] = "set_tier_credential"
    preset: str = Field(min_length=1)
    tier: str = Field(min_length=1)
    credential: str = ""


#: @guide Settings' Refresh from servers: re-read each tier's (and backup's) model card
#: from the server it calls, with the key it sends, and write the matched prices and
#: limits to config.yaml (TD-5185). A served window (vLLM `max_model_len`, llama.cpp
#: `meta.n_ctx`, LiteLLM `/model/info` `max_input_tokens`) is taken on loopback too
#: (TD-5189). Acked with `setup_state`.
class RefreshModelCards(ClientMessage):
    """Re-read prices and limits from each tier's host (TD-5185).

    Settings' Refresh. ``GET /models`` at the host each tier (and each
    backup) already calls, with the key it already sends, then the matched
    card's prices, context window and output cap are written to the user's
    ``config.yaml``. ``tier`` None means every tier of ``preset``. Sent only
    on a click. Acked with ``setup_state``, whose ``tier_cards`` carries the
    outcome.
    """

    type: Literal["refresh_model_cards"] = "refresh_model_cards"
    preset: str = Field(min_length=1)
    tier: str | None = None


#: @guide Settings' Context field: write one tier's `context_window` (more than twice
#: its `max_output_tokens`, else `bad_request`) to config.yaml (TD-5189). Acked with
#: `setup_state`.
class SetTierContextWindow(ClientMessage):
    """Set the context window one tier of one preset is given (TD-5189).

    Settings' window field. Narrow like ``set_tier_slug``: a tier name and a
    number cannot carry a secret. The window must leave room for the tier's
    ``max_output_tokens`` reservation; the daemon refuses one that does not.
    Written surgically to the user's ``config.yaml`` (backups keep their own)
    and acked with ``setup_state``. Applied to new sessions.
    """

    type: Literal["set_tier_context_window"] = "set_tier_context_window"
    preset: str = Field(min_length=1)
    tier: str = Field(min_length=1)
    context_window: int = Field(ge=1024, le=16_777_216)


#: @guide Settings' Prompt caching switch: `presets.<preset>.<tier>.prompt_cache`,
#: written through the config editor's checked write (TD-5526). Acked with
#: `setup_state`.
class SetPromptCache(ClientMessage):
    """A role's "Prompt caching" switch in Settings (TD-5526).

    Narrow like ``set_tier_context_window``: two names and a boolean.
    Written to ``presets.<preset>.<tier>.prompt_cache``; acked with
    ``setup_state``. Applied to new sessions.
    """

    type: Literal["set_prompt_cache"] = "set_prompt_cache"
    preset: str = Field(min_length=1)
    tier: str = Field(min_length=1)
    on: bool


def _refuse_mcp_values(value: Any) -> Any:
    """Keep typed values off the server messages; they would land in config."""
    if isinstance(value, dict):
        for key in ("env", "environment", "headers"):
            if key in value:
                raise ValueError(
                    "MCP server messages cannot carry env or headers; tokens stay in "
                    "the keychain (use set_mcp_secret)"
                )
    return value


#: @guide Create or replace one listed MCP server (id, transport, command argv and/or
#: url, enabled). No `env` or `headers` field; the server's existing ones are kept,
#: unless the transport changes, which drops them and deletes their keychain items
#: (TD-5110). A hand-set `allow_remote` is kept the same way, and dropped with a
#: transport change (TD-5136). A url on another host or port drops the headers (deleting
#: their items) and `allow_remote` too (TD-5161). Acked with `setup_state` (TD-4403). A
#: stdio server is a command the computer runs from then on, so this and the three verbs
#: below are a phone permission (TD-5279): a paired phone is refused with
#: `phone_permission_off` unless the computer switched `mcp_servers` on with
#: `set_phone_permission`, the legacy `remote-token` is always refused that way, and
#: another computer gets `not_allowed`. A phone still sees the list in `setup_state`.
#: When a phone does change a server, the computer's windows get `phone_change` and the
#: server's `origin_device` / `origin_at` say which phone and when.
class SetMcpServer(ClientMessage):
    """Create or replace one listed MCP server (TD-4403).

    Command is argv tokens only. There is no ``env`` or ``headers`` field —
    a value typed here would land in ``config.yaml``. Extra keys are
    forbidden so they cannot sneak in later; ``set_mcp_secret`` puts a
    value in the keychain instead (TD-5110), and the server's existing
    ``env`` / ``headers`` are kept. Acked with ``setup_state``. Live
    sessions keep their previous tool set until a new session; hot-attach
    is out of scope.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["set_mcp_server"] = "set_mcp_server"
    id: str = Field(min_length=1)
    transport: Literal["stdio", "http"]
    command: list[str] = Field(default_factory=list)
    url: str = ""
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _refuse_env(cls, value: Any) -> Any:
        """An ``env``, ``environment`` or ``headers`` key is refused: its values are secrets."""
        return _refuse_mcp_values(value)

    @field_validator("command", mode="before")
    @classmethod
    def _command_is_argv(cls, value: Any) -> list[str]:
        """A list of argv tokens, never one string; null is an empty list.

        A token that is no text is made text, as Python's ``str`` does it.
        """
        if value is None:
            return []
        if isinstance(value, str):
            raise ValueError("command must be a list of argv tokens, not a string")
        if isinstance(value, list):
            return [str(item) for item in value]
        raise ValueError("command must be a list of argv tokens")


#: @guide Remove one listed MCP server by id, and delete the keychain items its `env` /
#: `headers` named (TD-5110). Unknown id is a typed error. Acked with `setup_state`
#: (TD-4403).
class DeleteMcpServer(ClientMessage):
    """Remove one listed MCP server (TD-4403). Unknown id is a typed error."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["delete_mcp_server"] = "delete_mcp_server"
    id: str = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _refuse_env(cls, value: Any) -> Any:
        """An ``env``, ``environment`` or ``headers`` key is refused: its values are secrets."""
        return _refuse_mcp_values(value)


#: @guide Store one env var (stdio) or header (http) of a listed MCP server
#: (`server_id`, `target`, `name`, `value`) in the keychain item
#: `tst-mcp.<server_id>.<entry>`; `config.yaml` gets only `keychain:<entry>`. The value
#: never appears in any event, log or audit record. Acked with `setup_state` (TD-5110).
class SetMcpSecret(ClientMessage):
    """Store one env var or header of a listed MCP server in the keychain (TD-5110).

    ``target`` is ``env`` for a stdio server and ``header`` for an http
    one. The value goes to the keychain item ``tst-mcp.<server_id>.<entry>``
    and ``config.yaml`` gets only ``keychain:<entry>``; a name that already
    names an entry keeps it. The value never appears in any event, log or
    audit record. Acked with ``setup_state``.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["set_mcp_secret"] = "set_mcp_secret"
    server_id: str = Field(min_length=1)
    target: Literal["env", "header"]
    name: str = Field(min_length=1)
    value: str = Field(min_length=1, repr=False)


#: @guide Remove one env var or header from a listed MCP server, and the keychain item
#: it named. Acked with `setup_state` (TD-5110).
class DeleteMcpSecret(ClientMessage):
    """Remove one env var or header from a listed MCP server (TD-5110).

    Drops the name from ``config.yaml`` and, when it named a keychain
    entry, deletes that item. Acked with ``setup_state``.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["delete_mcp_secret"] = "delete_mcp_secret"
    server_id: str = Field(min_length=1)
    target: Literal["env", "header"]
    name: str = Field(min_length=1)


#: @guide Read MCP servers out of pasted JSON (`text`: an `mcpServers` or `servers`
#: block or one bare entry; `//` comments and trailing commas allowed) and say what
#: importing would do. Saves and starts nothing. Answered with `mcp_import_preview`. A
#: paired phone needs the `mcp_servers` phone permission (TD-5253).
class PreviewMcpImport(ClientMessage):
    """Read MCP servers out of pasted JSON and say what importing would do (TD-5253).

    ``text`` is the block from a server's README (``mcpServers``, VS Code's
    ``servers``, or one bare entry; ``//`` comments and trailing commas are
    allowed). Nothing is saved or started. Answered with
    ``mcp_import_preview``, which never carries a value. From a paired
    phone this needs the ``mcp_servers`` phone permission.
    """

    type: Literal["preview_mcp_import"] = "preview_mcp_import"
    text: str = Field(min_length=1, max_length=262_144, repr=False)


class McpImportChoice(BaseModel):
    """What the person decided for one previewed server (TD-5253)."""

    source_name: str = Field(min_length=1)
    id: str = Field(min_length=1)
    #: Required true for a server on another machine. Off by default.
    allow_remote: bool = False
    #: Values the preview asked for, by name. Stored in the keychain.
    inputs: dict[str, str] = Field(default_factory=dict, repr=False)


#: @guide Save the chosen servers from the same `text`: `servers` is a list of
#: `{source_name, id, allow_remote, inputs}`. The daemon parses the text again and
#: checks every choice; each token goes to the keychain and `config.yaml` gets
#: `keychain:<entry>`; a server is saved whole or not at all. An id already listed, an
#: off-box server without `allow_remote`, a value still to be typed, or a refused server
#: (`sse`, `ws`, OAuth, `headersHelper`, a `${...}` placeholder in the command or url)
#: is `bad_request` and nothing is written. No error quotes a value. Acked with
#: `setup_state`. Same phone permission (TD-5253).
class ImportMcpServers(ClientMessage):
    """Save the chosen servers from the same pasted JSON (TD-5253).

    The daemon parses ``text`` again and checks every choice itself. Each
    token goes to the keychain and ``config.yaml`` gets ``keychain:<entry>``;
    a server is saved whole or not at all. An id already listed, an
    off-box server without ``allow_remote``, a missing value or a refused
    server is ``bad_request`` and nothing is written. Acked with
    ``setup_state``. Same phone permission as ``set_mcp_server``.
    """

    type: Literal["import_mcp_servers"] = "import_mcp_servers"
    text: str = Field(min_length=1, max_length=262_144, repr=False)
    servers: list[McpImportChoice] = Field(min_length=1, max_length=50)


#: @guide Run the doctor checks.
class RunDiagnostics(ClientMessage):
    """Ask the daemon to run the doctor checks (TD-1104 diagnostics).

    The daemon answers with a single ``diagnostics_report`` once every
    check completes — including the one-token provider probe, so the
    reply can take a second or two.
    """

    type: Literal["run_diagnostics"] = "run_diagnostics"


#: @guide Ask what carrying on with a newer version's data folder would take (TD-5399):
#: answered by `data_backup_plan`. Works in read-only mode.
class PlanDataBackup(ClientMessage):
    """Ask what a backup of a newer version's data folder would take (TD-5399).

    Answered by ``data_backup_plan``. Works in read-only mode.
    """

    type: Literal["plan_data_backup"] = "plan_data_backup"


#: @guide Copy the whole data folder next to it, verify file count and bytes, then stamp
#: it as this version's (TD-5399): answered by `data_backup_done`. Works in read-only
#: mode; restart to carry on.
class ContinueWithBackup(ClientMessage):
    """Copy the whole data folder, verify it, then carry on with this version (TD-5399).

    Answered by ``data_backup_done``. Works in read-only mode: it is the way out.
    """

    type: Literal["continue_with_backup"] = "continue_with_backup"


#: @guide Ask how much of the disk undo takes for all projects (TD-5585): answered by
#: `undo_size`.
class GetUndoSize(ClientMessage):
    """Ask how much of the disk undo takes for all projects (TD-5585).

    Answered by ``undo_size``.
    """

    type: Literal["get_undo_size"] = "get_undo_size"


#: @guide Ask for the port of this computer that leads to a server which a command started
#: in the chat's closed-off space (TD-5592): answered by `server_reached`. Loopback only.
class ReachServer(ClientMessage):
    """Before the window opens ``localhost:<port>`` for a chat (TD-5592).

    With commands in a closed-off space, their servers listen in there. The answer is
    ``server_reached``. Only the computer itself may send it: the port is one of its own.
    """

    type: Literal["reach_server"] = "reach_server"
    session_id: str
    port: int = Field(ge=1, le=65535)


#: @guide Forget everything that undo keeps, for all projects (TD-5585): answered by
#: `undo_size` with `freed_bytes`. "Restore files to here" then knows older messages'
#: file edits only, from git.
class FreeUpUndo(ClientMessage):
    """Forget everything that undo keeps, for all projects (TD-5585).

    Answered by ``undo_size`` with ``freed_bytes``.
    """

    type: Literal["free_up_undo"] = "free_up_undo"


#: @guide Ask for token and cost rollups by session, day and week (TD-1706), from
#: `audit.db` and every audit.db set aside in the data folder (TD-5420);
#: `usage_unreadable` when one of them cannot be read.
class GetUsage(ClientMessage):
    """Ask for the audit store's usage rollups (TD-1706).

    The daemon answers with one ``usage_report`` carrying every bucket —
    session, day, and week — split by tier.  Connection-scoped, like
    ``get_setup_state``: the audit database spans every session, so
    scoping the question to one of them would answer a different one.
    """

    type: Literal["get_usage"] = "get_usage"


#: @always format
#: @guide Write a usage export; the daemon chooses the path and reports it back, so the
#: verb cannot write anywhere the client names (TD-1706). Each row is one model call; a
#: `delegate`, `workflow` task or checker child's names its `worker_id` and
#: `parent_call_id` (TD-5423), empty for the session's own, and for a classifier or
#: judgment call made while classifying a child's call (recorded as the session's own).
class ExportUsage(ClientMessage):
    """Write the audit store's model-call records to a file (TD-1706).

    Carries the format and nothing else.  The destination is the daemon's
    own exports directory, deliberately not a client-supplied path: this
    message would otherwise be a general "write a file anywhere" verb
    reachable from the socket, which is a wider hole than the feature
    needs.  The chosen path comes back on ``usage_exported``.
    """

    type: Literal["export_usage"] = "export_usage"
    format: Literal["jsonl", "csv"] = "jsonl"


#: @guide One page of the audit log for Settings → Audit (TD-5421): `filters` (`kinds`,
#: among them `approval`; `session_id`, `tool`, `decision_class`, `decision`;
#: `approver`, part of an approver's device kind or name; `allowed_by`, part of the
#: shell allow list entry that let a call run; `since` inclusive and `until` exclusive
#: in Unix seconds), `cursor` (the last page's `next_cursor`, none for the first) and
#: `page_size` (at most 200). Read-only, from `audit.db`, the writes kept in memory and
#: every kept (set-aside) file, each row naming its file. Answered with `audit_rows`;
#: `audit_unreadable` names a file that cannot be read; `bad_request` for a cursor the
#: daemon did not make. Loopback-only (`peer_policy.LOOPBACK_VERBS`): a phone or another
#: computer gets `loopback_only`. Works in read-only mode.
class GetAuditRows(ClientMessage):
    """One page of the audit log for the Audit view (TD-5421).

    Read-only and loopback-only: this computer's window and ``tst`` ask; a
    phone or a paired computer is refused (``peer_policy.LOOPBACK_VERBS``).
    ``cursor`` is the ``next_cursor`` of the page before, None for the first.
    The answer is ``audit_rows``.
    """

    type: Literal["get_audit_rows"] = "get_audit_rows"
    filters: AuditFilters = Field(default_factory=AuditFilters)
    #: The previous page's ``next_cursor``; absent for the first page.
    cursor: str | None = Field(default=None, max_length=1000)
    page_size: int = Field(default=100, ge=1, le=MAX_PAGE_SIZE)


#: @guide List the browser's saved logins: site, address, username, never a password
#: (TD-5472). Loopback only (`LOOPBACK_VERBS`, checked again by the daemon); a refusal
#: is an `error` with `in_reply_to`. Acked with `browser_logins`.
class BrowserLoginsList(ClientMessage):
    """List the browser's saved logins: site, address, username (TD-5472).

    Loopback-only, like the import that fills it. Answered with ``browser_logins``.
    Never a password: those stay in the keychain.

    Refused in read-only mode, like the other three.
    """

    type: Literal["browser_logins_list"] = "browser_logins_list"


#: @guide Import a password manager's CSV export (Chrome, Apple Passwords, Firefox,
#: Bitwarden, 1Password) at `path` on this computer: each login becomes its own keychain
#: item, and `browser-logins.json` in the data dir indexes them without passwords
#: (TD-5472). Rows without an address or password are skipped. Loopback only; refused in
#: read-only mode. Acked with `browser_logins` carrying `imported`, `skipped` and
#: `import_path`.
class BrowserLoginsImport(ClientMessage):
    """Import a password manager's CSV export into the keychain (TD-5472).

    *path* is a file on this computer, picked in the window. Each login is
    its own keychain item; nothing of it is logged. Answered with
    ``browser_logins`` carrying ``imported``, ``skipped`` and ``import_path``.
    """

    type: Literal["browser_logins_import"] = "browser_logins_import"
    path: str = Field(min_length=1)


#: @guide Forget one saved login (`site`, `username`): its keychain item and its index
#: row (TD-5472). Loopback only. Acked with `browser_logins`.
class BrowserLoginRemove(ClientMessage):
    """Forget one saved login: its keychain item and its index row (TD-5472).

    Answered with ``browser_logins``.
    """

    type: Literal["browser_login_remove"] = "browser_login_remove"
    site: str = Field(min_length=1)
    username: str


#: @guide Delete an export file a `browser_logins_import` read since the daemon started,
#: since it holds passwords in plain text (TD-5472). Any other path is refused with
#: `not_an_import`. Loopback only. Acked with `browser_import_file_deleted`.
class BrowserImportFileDelete(ClientMessage):
    """Delete an export file this daemon imported: it holds passwords in plain text (TD-5472).

    Only a path a ``browser_logins_import`` read since the daemon started.
    Answered with ``browser_import_file_deleted``.
    """

    type: Literal["browser_import_file_delete"] = "browser_import_file_delete"
    path: str = Field(min_length=1)


#: @always format
#: @guide Write every row the `filters` match, headed by the chain check, as `jsonl` or
#: `csv` to the daemon's exports folder (0600), never a path the client names (TD-5421).
#: A broken chain still exports, marked in the header. Answered with `audit_exported`;
#: `export_failed` names a file that cannot be read. Loopback-only, like
#: `get_audit_rows`; `tst audit export` uses it and copies the file out.
class ExportAudit(ClientMessage):
    """Write the filtered audit rows, headed by the chain check, to a file (TD-5421).

    As ``export_usage``: the daemon's own exports folder, never a path the
    client names. Loopback-only, like ``get_audit_rows``. The answer is
    ``audit_exported``; ``tst audit export`` copies the file from there.
    """

    type: Literal["export_audit"] = "export_audit"
    format: Literal["jsonl", "csv"] = "jsonl"
    filters: AuditFilters = Field(default_factory=AuditFilters)


#: @guide Build a support bundle and say what it holds before anything is saved
#: (TD-5425): the Doctor report, versions, config.yaml as Settings → Configuration shows
#: it, the policy file, the end of each log, the data stamp, the audit chain check and
#: the data folder's file names and sizes, each scrubbed; no chats, audit rows, keys or
#: memory. Doctor names no device and not the open workspace; the logs' pydantic
#: `input_value=` quotes are hidden; a chat's artifacts, the browser profile and each
#: worktree are a file count and a size, no names (worktrees numbered `worktrees/1`,
#: `worktrees/2`, … in sorted order). The daemon keeps the bundle it built. Answered
#: with `support_bundle_plan`. Loopback-only; works in read-only mode.
class PlanSupportBundle(ClientMessage):
    """Ask what a support bundle will hold before it is saved (TD-5425).

    Loopback-only, like ``export_audit``. The daemon builds every entry now
    and keeps them; the answer is ``support_bundle_plan``.
    """

    type: Literal["plan_support_bundle"] = "plan_support_bundle"


#: @guide Write the bundle `plan_id` names, exactly as planned, as a zip to the daemon's
#: exports folder (0600), never a path the client names (TD-5425). Answered with
#: `support_bundle_saved`; `support_bundle_not_planned` when that plan is not the one
#: the daemon holds (none yet, or already saved). Loopback-only; `tst support-bundle`
#: uses both verbs.
class SaveSupportBundle(ClientMessage):
    """Save the support bundle a ``support_bundle_plan`` showed (TD-5425).

    ``plan_id`` names that plan: the zip holds exactly what it listed. As
    ``export_audit``: written to the daemon's own exports folder, never a
    path the client names. Loopback-only. The answer is ``support_bundle_saved``.
    """

    type: Literal["save_support_bundle"] = "save_support_bundle"
    plan_id: str = Field(min_length=1, max_length=64)


#: @guide List artifacts persisted with the session (TD-3201). Acked with
#: `artifact_list`.
class ListArtifacts(ClientMessage):
    """List artifacts persisted with a session (TD-3201).

    The daemon answers with ``artifact_list``.  Bytes stay off the wire.
    """

    type: Literal["list_artifacts"] = "list_artifacts"
    session_id: str


#: @guide Open one artifact by id. Acked with `artifact` (metadata and path, not bytes).
#: Unknown id is a typed error.
class OpenArtifact(ClientMessage):
    """Open one artifact by id (TD-3201).

    The daemon answers with ``artifact`` (metadata and path).  An unknown
    id is a typed error.  Huge bytes are not dumped on the socket.
    """

    type: Literal["open_artifact"] = "open_artifact"
    session_id: str
    artifact_id: str = Field(min_length=1)


# One ``artifact_chunk`` frame carries at most this many file bytes. As
# base64 in JSON that is about 700 KB, under the 1 MiB frame limit every
# websockets hop keeps by default (TD-5143).
CHUNK_MAX = 524_288


#: @guide Read up to 512 KiB of a file the agent sent (TD-5143), by artifact id and byte
#: offset. Answered with `artifact_chunk`. Only `send_file` artifacts can be read.
#: Forwarded for bridged ids.
class ReadArtifactChunk(ClientMessage):
    """Read part of a file the agent sent (TD-5143). Answered with ``artifact_chunk``.

    Only ``kind == "sent_file"`` artifacts, by id. No path is accepted, so
    this cannot become a "read anything" verb. ``length`` is capped at
    ``CHUNK_MAX`` so one reply fits a websockets frame on every hop.

    ``artifact_id`` is 32 lowercase hex characters; ``length`` is 1 to 524288.
    """

    type: Literal["read_artifact_chunk"] = "read_artifact_chunk"
    session_id: str = Field(min_length=1)
    artifact_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    offset: int = Field(ge=0)
    length: int = Field(default=CHUNK_MAX, ge=1, le=CHUNK_MAX)


#: @guide Ask the last computer-use surface (browser DOM or desktop AX) what is at a
#: CSS-pixel point (TD-3403 / TD-3406). Observe only. Acked with `design_hit`.
class DesignHitTest(ClientMessage):
    """Ask the last computer-use surface what is at a CSS-pixel point.

    Browser DOM (TD-3403) or desktop AX / UIA / AT-SPI (TD-3406). Observe
    only — never actuates. The reply is connection-scoped ``design_hit``,
    not a session-log event.
    """

    type: Literal["design_hit_test"] = "design_hit_test"
    session_id: str
    x: float
    y: float


#: @guide Re-probe computer-use OS permissions / integrity without raising a TCC prompt
#: (TD-3302, TD-3303, TD-2001). Acked with `cu_permissions`.
class CheckCuPermissions(ClientMessage):
    """Re-probe computer-use OS permissions / integrity (TD-3302, TD-3303).

    Connection-scoped.  The daemon answers with ``cu_permissions``.  The
    probe never raises a TCC prompt and never waits on a Windows grant
    dialog (there is none) — a hang is a defect.
    """

    type: Literal["check_cu_permissions"] = "check_cu_permissions"


#: @guide Reset this app's macOS TCC grants (Screen Recording, Accessibility) with
#: `tccutil reset`, forget the prompt stamps, and raise both prompts again (TD-4823). A
#: window action only, never a tool; off macOS it is just a re-probe. Acked with
#: `cu_permissions`.
class ResetCuPermissions(ClientMessage):
    """Reset this app's macOS TCC grants and re-request them (TD-4823).

    Connection-scoped.  The host runs ``tccutil reset`` for Screen
    Recording and Accessibility, forgets its prompt stamps, raises both
    prompts again, and the daemon answers with a fresh ``cu_permissions``.
    A user action from the window only — never exposed as a tool.  Off
    macOS (no host socket) this is just a re-probe.
    """

    type: Literal["reset_cu_permissions"] = "reset_cu_permissions"


#: @guide Engage or clear the process-wide computer-use kill-switch. Capture stops too
#: (CU-07). Acked with `cu_kill_state` (TD-3404). A phone may engage the stop; releasing
#: it (`killed: false`) is `loopback_only` from any phone, granted or not (TD-5297).
class SetCuKill(ClientMessage):
    """Engage or clear the process-wide computer-use kill-switch (TD-3404).

    Connection-scoped: the flag is shared across every session on this
    daemon, so the message carries no ``session_id``. Capture
    (screenshot) still runs. Acked with ``cu_kill_state``.
    """

    type: Literal["set_cu_kill"] = "set_cu_kill"
    killed: bool


#: @guide List persisted scheduled jobs. Acked with `job_list`. Does not run them
#: (TD-3805).
class ListJobs(ClientMessage):
    """List persisted scheduled jobs (TD-3805).

    Connection-scoped: jobs live in the user data dir, not a session.
    The daemon answers with ``job_list``. Does not run anything.
    """

    type: Literal["list_jobs"] = "list_jobs"


#: @guide Ask for the Code feed. Answered with this computer's `code_feed`; a viewer
#: then also gets each paired computer's copy. Reads only (TD-5440).
class GetCodeFeed(ClientMessage):
    """Ask for the Code feed (TD-5440).

    Connection-scoped: the feed is a folder other tools write, not a
    session. The daemon answers with this computer's ``code_feed``; a
    viewer then also gets one ``code_feed`` per paired computer the hub
    has a copy of. Reads only; never writes the folder.
    """

    type: Literal["get_code_feed"] = "get_code_feed"
    #: TD-5442: the feed version (``rev``) the client already holds. The reply is then
    #: only what changed since it (``base`` set), or the whole feed when that version is
    #: no longer known. A daemon that predates versions ignores it and sends the whole feed.
    since: str | None = None


#: @guide Create or replace a scheduled job from draft fields. A `next_run` without an
#: offset is read in `timezone`, else in the stored job's zone, else in the daemon's own
#: computer's, and a new job without a `timezone` gets the daemon's; a job already
#: stored without one stays on UTC (TD-5534). With `proposal_id` and
#: `proposal_session_id` it answers the agent's open proposal: the job is for that
#: session's project whatever `workspace` says and is stored with `origin: agent`; a
#: proposal that is not open, or an `id` of an existing job, is `proposal_not_found` and
#: nothing is saved (TD-5263). Optional `allow_skip_all` is the person's tick that lets
#: such a job run under skip-all; omitted keeps it, and for a new job of the agent's it
#: means no. An edit never changes a job's origin, so pausing or editing an
#: agent-proposed job does not make it the person's own. `job_list` rows carry `origin`
#: and `allow_skip_all`. Optional `preset` (a
#: catalog name) and `engine` (`native` or `grok`) pin that job's model; omitted uses
#: the window's current choice. On an edit, omitted keeps the stored pin and `""` clears
#: it (TD-3812). Optional `grace` is a duration phrase or a number of seconds (how late
#: a slot may be and still run); the job stores seconds. On an edit, omitted keeps the
#: stored grace and `""` clears it; omitted on create means a late slot still runs once
#: (TD-3813). Optional `retries` (0 to 3) is extra tries after a transient scheduled
#: failure, and `retry_delay` is a duration phrase or seconds (default 10 minutes when
#: retries is at least 1). On an edit, omitted retries keeps the stored count, 0 clears
#: it, omitted delay keeps the stored seconds, and `""` means the default; both are
#: ignored by Run now (TD-3814). An existing `id` edits that job and keeps its run
#: receipt; on that edit an omitted cadence or next run keeps the stored value and an
#: empty string clears it (TD-3810). Pause is this verb with `paused` set. Optional
#: `then` is another job's id, started once after this job ends ok; on an edit, omitted
#: keeps it and `""` clears it, and a cycle is refused. The child's own schedule is not
#: moved (TD-3817). Optional `max_run` is a duration phrase or seconds (1 to 60 minutes)
#: for this job's turn; the job stores seconds. On an edit, omitted keeps it and `""`
#: clears it so the job uses `scheduler.max_run_seconds`. Omitted on create means that
#: too. Templates may carry it (TD-3819). Does not run the job. Acked with `job_list`
#: (TD-3805). From a paired phone, every save but a pause of an existing job (`id` with
#: `paused: true`) is the phone permission `unattended_runs` (TD-5298), and one with
#: `permissions: free` or `allow_skip_all: true` is `approval_switches` too, also with a
#: pause. An agent's job whose `instruction` or `workspace` a phone without
#: `approval_switches` changes loses its `allow_skip_all` (TD-5586).
#: With `proposal_id` of a proposal that changes a job, that change is saved, with the
#: `instruction` and the `cadence` as the person edited them on the card (TD-5602).
class SaveJob(ClientMessage):
    """Create or replace a scheduled job (TD-3805, TD-3810).

    Draft fields, not a natural-language parse. An existing ``id`` updates
    that job and keeps its run receipt. On that update, an omitted cadence
    or next run keeps the stored value, and an empty string clears it so
    the job can switch between recurring and one-shot. Pause is this verb
    with ``paused`` set. Firing a job is ``run_job`` or the scheduler tick,
    never this verb. Acked with ``job_list``.
    """

    type: Literal["save_job"] = "save_job"
    id: str | None = None
    #: TD-5263: this save answers the agent's proposal on a card. The daemon
    #: checks the proposal is open on that session, then marks the job as
    #: agent-proposed itself; a client cannot assert that. Both or neither.
    proposal_id: str | None = None
    proposal_session_id: str | None = None
    #: TD-5263: an agent-proposed job runs under skip-all only when the
    #: person ticks this on that job. None keeps the stored value.
    allow_skip_all: bool | None = None
    #: TD-5586: whether this job's runs ask before they act, as ``set_permissions``
    #: is for a chat. On an edit, None keeps the stored choice; None on create means
    #: ``ask``. ``free`` from a paired phone also needs ``approval_switches``. Without it,
    #: a phone that changes the instruction or the workspace of a job that works freely
    #: puts that job back to ``ask``.
    permissions: ChatPermissions | None = None
    workspace: str | None = None
    instruction: str | None = None
    #: On an update, None keeps the stored value and "" clears it (TD-3810).
    cadence: str | None = None
    #: On an update, omitted keeps the stored value and ``""`` clears it.
    next_run: str | None = None
    deliver_to: Literal["window", "slack", "ntfy", "email"] | None = None
    paused: bool = False
    #: IANA name ("America/Chicago") a cron cadence is read in. Omitted on an
    #: edit keeps the job's current zone; None on create means UTC. The pane
    #: sends one on edit only for a legacy job whose cadence text changed.
    timezone: str | None = None
    #: Catalog preset name and engine kind (TD-3812). None on create uses
    #: whatever the window is using. On an edit, None keeps the stored pin
    #: and "" clears it back to that. The name only — never a slug, URL, or
    #: key. ``engine`` is ``native`` or ``grok``; "" clears and is not a kind,
    #: so the field stays a string until the job normalizes it.
    preset: str | None = None
    #: ``native`` or ``grok``. Same omit / ``""`` rules as ``preset``. ``""`` clears; it
    #: is not a kind.
    #: @values "", "native", "grok"
    engine: str | None = None
    #: How late a slot may be and still run (TD-3813). A phrase the
    #: scheduler already understands ("2 hours", "30 minutes", "every 2
    #: hours") or a positive number of seconds. The job stores seconds.
    #: On an edit, None keeps the stored grace and "" clears it back to
    #: always running a late slot once. Omitted on create means that too.
    grace: str | int | None = None
    #: Extra tries after a transient scheduled failure (TD-3814). 0-3.
    #: On an edit, None keeps the stored count. Omitted on create means
    #: never retry. Run now ignores this. 0 clears a count the way ""
    #: clears grace.
    retries: int | None = None
    #: Gap between those tries. A phrase ("10 minutes") or seconds. On an
    #: edit, None keeps the stored delay and "" means the 10-minute default
    #: when retries is at least 1. Omitted on create with retries set is
    #: that default. Ignored when retries is 0.
    retry_delay: str | int | None = None
    #: How long this job's turn may run (TD-3819). A phrase ("20 minutes")
    #: or a number of seconds, stored as seconds, from 1 to 60 minutes.
    #: On an edit, None keeps the stored limit and "" clears it so the
    #: job uses scheduler.max_run_seconds. Omitted on create means that too.
    max_run: str | int | None = None
    #: Another job's id to start once after this one ends ok (TD-3817).
    #: On an edit, None keeps the stored id and "" clears it. Omitted on
    #: create means no follow-on. A cycle is refused at save. The child's
    #: own schedule is not moved when it is started this way.
    then: str | None = None
    #: Absolute path of a local .ics file (TD-3818). On an edit, None keeps
    #: the stored path and "" clears it. Omitted on create means no calendar.
    #: The file must exist when the path is set or changed. Pause omits it.
    skip_calendar: str | None = None
    #: Case-insensitive substring, or several joined by "|". Blank matches
    #: every event. On an edit, None keeps the stored list and "" clears it
    #: back to every event. Omitted on create means every event.
    skip_match: str | None = None
    #: One address when ``deliver_to`` is email (TD-3820). On an edit, None
    #: keeps the stored address and "" clears it. Omitted on create with
    #: another channel means none. Pause omits it.
    email_to: str | None = None


#: @guide Remove a scheduled job by id and its run history, and clear `then` on any job
#: that pointed at this id. Acked with `job_list`. Unknown id is a typed error (TD-3805,
#: TD-3811, TD-3817). `restore_job` undoes it.
class DeleteJob(ClientMessage):
    """Remove a scheduled job by id (TD-3805).

    Also removes that job's run history (TD-3811) and clears ``then`` on
    any job that pointed at this id (TD-3817). Acked with ``job_list``.
    Unknown id is a typed error. Does not run anything. ``restore_job``
    undoes it until the daemon stops.
    """

    type: Literal["delete_job"] = "delete_job"
    job_id: str = Field(min_length=1)


#: @guide Bring a deleted job back to its place in the list, with its run history and
#: the `then` links that named it. The daemon keeps deleted jobs in memory until it
#: stops; nothing of them stays on disk. Acked with `job_list`. An id that is not in
#: `job_list`'s `restorable` is `job_not_found`. From a paired phone this is the phone
#: permission `unattended_runs` (TD-5533).
class RestoreJob(ClientMessage):
    """Bring a deleted job back, with its place, links and history (TD-5533).

    Acked with ``job_list``. An id that is not in its ``restorable`` is
    ``job_not_found``.
    """

    type: Literal["restore_job"] = "restore_job"
    job_id: str = Field(min_length=1)


#: @always text
#: @guide Turn natural language into a job draft. Does not persist. Acked with
#: `job_draft`. Save is a second call (TD-3803).
class ParseJob(ClientMessage):
    """Turn natural language into a job draft (TD-3803).

    Does not persist. The daemon answers with ``job_draft`` for the user
    to edit before ``save_job``. The parse is the worker-shaped schema
    (deterministic); it is not a model call and not a save.
    """

    type: Literal["parse_job"] = "parse_job"
    text: str = ""


#: @guide Fire one job now. Acked at once with `job_list` (`running` set); a second
#: `job_list` is pushed when the turn finishes. Does not move `next_run` or `paused`,
#: does not consult `grace`, and does not retry a transient failure (TD-3809, TD-3813,
#: TD-3814). A turn that stops on an approval card records `waiting` and does not move
#: the schedule; the same receipt is updated when that session finishes (TD-3815).
#: Unknown id is `job_not_found`; a job already in flight is `job_running`. From a
#: paired phone this is the phone permission `unattended_runs` (TD-5298).
class RunJob(ClientMessage):
    """Fire one scheduled job now (TD-3809).

    Connection-scoped. The daemon starts the turn as its own task and
    answers at once with ``job_list`` (``running`` set on that row). A
    second ``job_list`` is pushed when the turn finishes. Does not move
    ``next_run`` and does not change ``paused``, including on a job that
    is already paused. Unknown id is ``job_not_found``; a job already in
    flight is ``job_running``.
    """

    type: Literal["run_job"] = "run_job"
    job_id: str = Field(min_length=1)


#: @guide End the turn a job is running, whether the clock or `run_job` started it. The
#: run's chat stays open. The run is recorded `failed` ("stopped before it finished"),
#: is not retried and does not start `then`. Acked with `job_list` (`stopping` set until
#: the turn has ended). A job that is not running is left as it is, with no error
#: (TD-5533).
class StopJob(ClientMessage):
    """End the turn a scheduled job is running, clock or Run now (TD-5533).

    ``stop_turn`` for the run's own chat, which stays open. The run ends
    ``failed`` and is not retried. Acked with ``job_list``. A job that is
    not running is left as it is, so a click that lands late does nothing.
    """

    type: Literal["stop_job"] = "stop_job"
    job_id: str = Field(min_length=1)


#: @guide List one job's run history, newest first. Acked with `job_runs`. A slot
#: skipped for lateness is `status` `missed` with `trigger` `schedule`. A run parked on
#: an approval card is `status` `waiting`; that same line becomes `ok` or `failed` when
#: the session finishes. A slot skipped because the previous run is still parked is
#: `missed`. A retried slot sets `attempt` and `attempts` on each try; both are null for
#: Run now and for a job that does not retry. A fire started because another job ended
#: ok is `trigger` `chained`, with `scheduled_for` null and `note` naming the parent.
#: Unknown id is `job_not_found`. Does not run the job (TD-3811, TD-3813, TD-3814,
#: TD-3815, TD-3817).
class ListJobRuns(ClientMessage):
    """List one job's run history (TD-3811).

    Connection-scoped. The daemon answers with ``job_runs``, newest first.
    Unknown id is ``job_not_found``. Does not run the job. History is not
    part of ``job_list``: that push already happens on every fire, and a
    capped log does not belong on every pause.
    """

    type: Literal["list_job_runs"] = "list_job_runs"
    job_id: str = Field(min_length=1)


#: @guide List built-in and user job templates. Acked with `job_templates`. Does not
#: create a job or the template file (TD-3816).
class ListJobTemplates(ClientMessage):
    """List built-in and user job templates (TD-3816).

    Connection-scoped. The daemon answers with ``job_templates``. Does not
    create a job or a template file.
    """

    type: Literal["list_job_templates"] = "list_job_templates"


#: @guide Stop one background `delegate` worker (`worker_id`) of the session; its
#: siblings run on. One that is not running is `worker_not_found` (TD-5299).
class WorkerStop(ClientMessage):
    """Stop one background worker of a session (TD-5299). Its siblings run on.

    An id that is not running is ``worker_not_found``.
    """

    type: Literal["worker_stop"] = "worker_stop"
    session_id: str
    worker_id: str = Field(min_length=1)


#: @guide Dismiss the agent's schedule proposal (`proposal_id`); nothing is scheduled.
#: Logged as `schedule_proposal_decision` (`dismissed`). An id that is not open is
#: `proposal_not_found` (TD-5263).
class DismissScheduleProposal(ClientMessage):
    """Dismiss the agent's schedule proposal; nothing is scheduled (TD-5263).

    Answered on the session's log with ``schedule_proposal_decision``. An
    id that is not open is ``proposal_not_found``.
    """

    type: Literal["dismiss_schedule_proposal"] = "dismiss_schedule_proposal"
    session_id: str
    proposal_id: str = Field(min_length=1)


#: @always name
#: @guide Store the current job form as a new template. Create only; the daemon assigns
#: the id. An empty instruction is allowed. A secret-shaped field or an unknown preset
#: is `template_invalid`. Acked with `job_templates`. Does not create a job (TD-3816).
class SaveJobTemplate(ClientMessage):
    """Store the current job form as a new template (TD-3816).

    Create only. The daemon assigns the id, so a client cannot overwrite a
    built-in. An empty instruction is allowed: the weekday digest ships that
    way. Acked with ``job_templates``. Does not create a job. ``name`` is
    not ``min_length`` here — an empty or secret-shaped name is refused by
    the template check, whose message does not echo the text.
    """

    type: Literal["save_job_template"] = "save_job_template"
    name: str = ""
    instruction: str = ""
    cadence: str | None = None
    next_run: str | None = None
    deliver_to: Literal["window", "slack", "ntfy", "email"] | None = None
    grace: str | int | None = None
    retries: int | None = None
    retry_delay: str | int | None = None
    #: Same phrases as a job. Omitted means the config limit (TD-3819).
    max_run: str | int | None = None
    preset: str | None = None
    #: @values "", "native", "grok"
    engine: str | None = None
    workspace: str | None = None
    #: One address when ``deliver_to`` is email (TD-3820). Omitted means none.
    email_to: str | None = None


#: @always template_id
#: @guide Remove a user template by id. A built-in is `template_builtin` and is not
#: removed. Unknown id is `template_not_found`. Acked with `job_templates` (TD-3816).
class DeleteJobTemplate(ClientMessage):
    """Remove a user job template (TD-3816).

    Built-ins answer ``template_builtin`` and are not removed. Unknown id
    is ``template_not_found``. Acked with ``job_templates``.
    """

    type: Literal["delete_job_template"] = "delete_job_template"
    template_id: str = ""


#: @always session_id
#: @guide Read one chat into a job draft: workspace, preset, engine, and the earliest
#: remaining user message. Acked with `session_job_source`. Unknown id is
#: `session_not_found`. Does not create a job (TD-3816).
class GetSessionJobSource(ClientMessage):
    """Read one chat into a job draft (TD-3816).

    Connection-scoped. The daemon answers with ``session_job_source``.
    ``session_list`` has no engine and no full first message, so this is
    the read. It does not create a job. Unknown id is ``session_not_found``.
    """

    type: Literal["get_session_job_source"] = "get_session_job_source"
    session_id: str = ""


#: @guide Hold-to-talk audio. POSTs a clip to `speech.base_url`, or to `voice.base_url`
#: when that is empty. Refused when dictation is off or no endpoint is configured. Acked
#: with `transcript`. Not a tool (TD-4701).
class Transcribe(ClientMessage):
    """Hold-to-talk audio for speech-to-text (TD-4701).

    Used when Settings has dictation on. The daemon POSTs to
    ``voice.base_url`` or ``speech.base_url`` and answers with
    ``transcript``. ``audio_b64`` is the recording's bytes. There is no
    cloud default; OS dictation never reaches this verb.
    """

    type: Literal["transcribe"] = "transcribe"
    audio_b64: str = Field(min_length=1, max_length=2_800_000)
    mime: str = Field(default="audio/webm", min_length=1, max_length=128)


#: @guide Download the read-aloud voice to this computer (TD-5509). Machine-wide. Acked
#: with `read_aloud_state`, which then goes to every window and phone as the download
#: moves.
class InstallReadAloud(ClientMessage):
    """Download the read-aloud voice to this computer (TD-5509).

    Machine-wide, no session. Answered with ``read_aloud_state``, which is
    then sent to every window and phone as the download goes on.
    """

    type: Literal["install_read_aloud"] = "install_read_aloud"


#: @guide Speak one sentence (TD-5509): the window's own `id` and the `text`. Answered
#: with `read_aloud_audio`, in the order asked.
class ReadAloudRequest(ClientMessage):
    """Speak one sentence (TD-5509). Answered with ``read_aloud_audio``.

    ``id`` is the window's own and comes back with the audio. Sentences are
    spoken in the order they were asked for.
    """

    type: Literal["read_aloud"] = "read_aloud"
    #: This window's own; it comes back with the audio.
    id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=4_000)


#: @guide Forget the sentences this window asked for and has not been sent (TD-5509). No
#: reply.
class StopReadAloud(ClientMessage):
    """Forget the sentences this window asked for and has not got (TD-5509). No reply."""

    type: Literal["stop_read_aloud"] = "stop_read_aloud"


#: @guide Save email settings for scheduled-job email (TD-3820, TD-4853, TD-4854) and
#: alerts (TD-5507). `method` is `smtp`, `microsoft`, or `google`. `password` is written
#: to the keychain account `tst-smtp-password` and is not stored in config.
#: `google_client_secret` is written to `tst-google-client-secret`. Empty or omitted
#: leaves the stored secret alone. Acked with `setup_state`. From a phone, an SMTP
#: `host` other than the saved one needs `password` typed with it, or it is
#: `loopback_only` (TD-5301).
class SetEmailNotify(ClientMessage):
    """Save email settings (TD-3820, TD-4854). Acked with ``setup_state``.

    ``password`` is written to the keychain and never stored on
    ``setup_state``. None or "" leaves the stored password alone.
    ``google_client_secret`` is the same for the desktop client secret.
    """

    type: Literal["set_email_notify"] = "set_email_notify"
    enabled: bool = False
    #: smtp, microsoft, or google (TD-4853, TD-4854). Omitted means smtp.
    method: Literal["smtp", "microsoft", "google"] = "smtp"
    host: str = ""
    port: int = 587
    security: Literal["starttls", "tls"] = "starttls"
    username: str = ""
    from_address: str = ""
    #: Written to the keychain. Null or "" leaves the stored password alone.
    password: str | None = None
    #: Desktop client secret (TD-4854). Written to the keychain. None or ""
    #: leaves the stored secret alone. Never echoed on setup_state.
    google_client_secret: str | None = None


#: @guide Send one short sample report to `to` using the saved method, SMTP, Microsoft
#: Graph, or Gmail (TD-3820, TD-3821, TD-4853, TD-4854). The sample uses the same
#: newsletter renderer as a scheduled report. Acked with `email_test_result`.
class TestEmail(ClientMessage):
    """Send one short test to ``to`` (TD-3820). Acked with ``email_test_result``."""

    type: Literal["test_email"] = "test_email"
    to: str = ""


# A key path of config.yaml (TD-5203): mapping keys and list positions.
_CONFIG_PATH_PART_MAX = 200
_CONFIG_LIST_INDEX_MAX = 10_000
#: The longest value one edit writes, as JSON. A prompt or a command fits
#: many times over; the edit, its checks and the reload run on the event
#: loop, so a pasted blob of megabytes would stall every session.
CONFIG_VALUE_MAX_CHARS = 64 * 1024


def _check_config_path(value: Any) -> Any:
    """Refuse a path the editor could never have sent, before any lookup."""
    if not isinstance(value, list):
        return value
    for part in value:
        if isinstance(part, bool) or not isinstance(part, str | int):
            raise ValueError("a key path holds key names and list positions only")
        if isinstance(part, str) and not 0 < len(part) <= _CONFIG_PATH_PART_MAX:
            raise ValueError(f"a key name has 1 to {_CONFIG_PATH_PART_MAX} characters")
        if isinstance(part, str):
            try:
                part.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("a key name holds a character that cannot be saved") from None
        if isinstance(part, int) and not 0 <= part <= _CONFIG_LIST_INDEX_MAX:
            raise ValueError("a list position is out of range")
    return value


#: @guide Settings → Configuration (TD-5203): ask for every `config.yaml` key — the
#: schema read off the config models, the effective values, which keys the file sets,
#: and each fixed key's reset value. A file changed outside the app since the daemon
#: last read it is loaded first (TD-5536): its own `active_preset` counts, the MCP
#: servers it changed reconnect, every other window gets a `setup_state`, and the reply
#: has `loaded_changes`. One that does not load, or is gone, is left alone and the
#: running config stays: the answer is `config_invalid`, and every window gets a
#: `setup_state` with `config_error`. Loopback only: a phone or another computer gets
#: `loopback_only`.
class GetConfigEditor(ClientMessage):
    """Settings → Configuration (TD-5203): every config.yaml key, as a schema and values.

    Answered with ``config_editor``. Only the computer itself may ask: the
    file names this computer's commands, hosts and listener (peer_policy).
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["get_config_editor"] = "get_config_editor"


#: @always value
#: @guide Write one `config.yaml` value at `path` (mapping keys and list positions; one
#: past a list's end appends). The whole would-be file is loaded as the daemon loads it,
#: and checked like the dedicated Settings writers check theirs, before an atomic write
#: that keeps every other byte. Acked with `config_editor`, refused with
#: `config_value_rejected` and the file untouched. A path through a list position must
#: carry the `version` it was made against. A `secrets` map (an MCP server's `env` and
#: `headers`) and `credentials` are refused: their own pages keep tokens in the
#: keychain. So is a value that looks like a key or token or holds URL user info, a new
#: address or transport for an MCP server that holds a token or `allow_remote`, and a
#: key written through a YAML anchor, alias or merge. `value` holds at most 64 KiB as
#: JSON. Loopback only.
class SetConfigValue(ClientMessage):
    """Write one config.yaml value (TD-5203).

    ``path`` names the key by mapping keys and list positions; a position
    one past a list's end appends to it. The whole would-be file is loaded
    as the daemon loads it before an atomic write that keeps every other
    byte. Acked with ``config_editor``; refused with ``config_value_rejected``
    and the file untouched. ``version`` is the ``config_editor`` version the
    edit was made against: a path through a list position is refused once
    the file has changed since. Only the computer itself may send it.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["set_config_value"] = "set_config_value"
    path: list[str | int] = Field(min_length=1, max_length=16)
    value: JsonValue = Field(default=None, repr=False)
    #: The config_editor version the edit was made against.
    version: str = Field(default="", max_length=64)

    @field_validator("path", mode="before")
    @classmethod
    def _path_parts(cls, value: Any) -> Any:
        """Key names of 1 to 200 characters, and list positions up to 10,000.

        A position is a plain whole number here: 1.0 and true are refused.
        """
        return _check_config_path(value)

    @field_validator("value")
    @classmethod
    def _value_size(cls, value: JsonValue) -> JsonValue:
        """At most 64 KiB as JSON."""
        if len(json.dumps(value, ensure_ascii=False)) > CONFIG_VALUE_MAX_CHARS:
            raise ValueError(f"a value holds at most {CONFIG_VALUE_MAX_CHARS // 1024} KiB as JSON")
        return value


#: @guide Put one key back: a key at a fixed place to what the packaged `config.yaml`
#: has (else its built-in default), a key inside a list item or map entry to its
#: built-in default by removing its line. A path that ends at a list item or map entry
#: removes it. Acked and refused like `set_config_value`. Loopback only.
class ResetConfigValue(ClientMessage):
    """Put one config.yaml key back to its default (TD-5203).

    A key at a fixed place goes back to what TST Desk ships (the value in
    the packaged config.yaml, else the built-in one). A key inside a list
    item or map entry loses its line and takes the built-in default; a path
    that ends at a list item or map entry removes it. Acked and refused like
    ``set_config_value``.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["reset_config_value"] = "reset_config_value"
    path: list[str | int] = Field(min_length=1, max_length=16)
    version: str = Field(default="", max_length=64)

    @field_validator("path", mode="before")
    @classmethod
    def _path_parts(cls, value: Any) -> Any:
        """Key names of 1 to 200 characters, and list positions up to 10,000.

        A position is a plain whole number here: 1.0 and true are refused.
        """
        return _check_config_path(value)


#: @guide Start GitHub device-flow sign-in (TD-4852). Acked with `github_status`. The
#: device code stays in the daemon; the reply carries the user code and verification URL
#: only.
class GithubConnect(ClientMessage):
    """Start GitHub device flow (TD-4852). Acked with ``github_status``.

    The device code stays in the daemon. The reply carries the user code
    and the verification URL only.
    """

    type: Literal["github_connect"] = "github_connect"


#: @guide Delete the GitHub keychain item (TD-4852). Acked with `github_status`.
class GithubDisconnect(ClientMessage):
    """Delete the GitHub keychain item (TD-4852). Acked with ``github_status``."""

    type: Literal["github_disconnect"] = "github_disconnect"


#: @guide Start Microsoft authorization-code sign-in for email (TD-4853). Acked with
#: `microsoft_status`. The daemon opens the browser and listens on 127.0.0.1. The code
#: and the tokens stay in the daemon.
class MicrosoftConnect(ClientMessage):
    """Start Microsoft sign-in (TD-4853). Acked with ``microsoft_status``.

    The daemon opens the browser and listens on 127.0.0.1. The code, the
    verifier, and the tokens stay in the daemon.
    """

    type: Literal["microsoft_connect"] = "microsoft_connect"


#: @guide Delete the Microsoft keychain item (TD-4853). Acked with `microsoft_status`.
class MicrosoftDisconnect(ClientMessage):
    """Delete the Microsoft keychain item (TD-4853). Acked with ``microsoft_status``."""

    type: Literal["microsoft_disconnect"] = "microsoft_disconnect"


#: @guide Start Google authorization-code sign-in for email (TD-4854). Acked with
#: `google_status`. The daemon opens the browser and listens on 127.0.0.1. The code, the
#: client secret, and the tokens stay in the daemon.
class GoogleConnect(ClientMessage):
    """Start Google sign-in (TD-4854). Acked with ``google_status``.

    The daemon opens the browser and listens on 127.0.0.1. The code, the
    verifier, the client secret, and the tokens stay in the daemon.
    """

    type: Literal["google_connect"] = "google_connect"


#: @guide Delete the Google token keychain item (TD-4854). Acked with `google_status`.
#: The desktop client secret is left in place.
class GoogleDisconnect(ClientMessage):
    """Delete the Google token keychain item (TD-4854). Acked with ``google_status``.

    The desktop client secret is a different item and is left in place.
    """

    type: Literal["google_disconnect"] = "google_disconnect"


# ── Daemon → Client ────────────────────────────────────────────────────


#: @reply
#: @omits machine_id, desktop_name, engine_version
class HelloAck(BaseModel):
    """Out-of-band handshake reply to ``hello``. Not a sequenced daemon event.

    :func:`build_hello_ack` writes it. It is in neither union.
    """

    type: Literal["hello_ack"] = "hello_ack"
    version: int
    #: TD-5015: this daemon's identity (``mid_<16hex>``, not a secret) and its
    #: computer's name, sent only after auth. Absent from an older daemon.
    machine_id: str | None = None
    desktop_name: str | None = None
    #: TD-5508: this daemon confirms a ``user_message`` that carries an id and
    #: drops a second copy. Absent from an older daemon.
    message_ids: bool = False
    #: TD-5530: this daemon takes ``retry_turn``. Absent from an older daemon.
    retry_turn: bool = False
    #: TD-5599: this daemon sends a paired phone its alerts, on a connection that asks
    #: for them. False on one that asked and is no paired phone. Absent from an older
    #: daemon.
    alerts: bool = False
    #: TD-5603: this daemon's own version, for an app that finds one already at work.
    #: Absent from an older daemon.
    engine_version: str | None = None


#: @reply
#: @omits machine_id
class PairOk(BaseModel):
    """Out-of-band reply to ``pair`` (TD-5014), like ``hello_ack``.

    Not a sequenced event and in neither union. ``token`` is this device's own
    key; it goes straight to the attach store and is never shown or logged.
    :func:`build_pair_ok` writes it.
    """

    type: Literal["pair_ok"] = "pair_ok"
    version: int
    device_id: str
    device_name: str
    token: str = Field(repr=False)
    desktop_name: str
    #: TD-5015: the paired daemon's identity. Absent from an older daemon.
    machine_id: str | None = None


#: @reply
#: @omits session_id, machine, in_reply_to, tool_call_id, proposal_id, comment_ids,
#: message_id, fields, files, check_lacks
class ErrorReply(BaseModel):
    """An ``error`` sent straight to one client, such as a refused message or handshake.

    It never goes through a session's log, so it has no ``seq`` and no ``ts``,
    and that is how a reader tells it from the event of the same ``type``. Its
    other fields are those of :class:`Error`, which says what each one means.
    The window reads both as :class:`Error`, and does without the ``seq``.
    :func:`build_error` writes it.
    """

    type: Literal["error"] = "error"
    session_id: str | None = None
    code: str
    message: str
    machine: str | None = None
    in_reply_to: str | None = None
    tool_call_id: str | None = None
    proposal_id: str | None = None
    comment_ids: list[str] | None = None
    message_id: str | None = None
    fields: dict[str, str] | None = None
    files: list[str] | None = None
    check_lacks: bool | None = None


#: @guide A session state transition, with an optional reason. Additive `engine`
#: (`native` | `grok`) names the loop this session started with. Additive `stuck` with
#: `paused`: the app paused the turn because it was stuck, so a `user_message` goes on
#: with it; the window then sends the first message that waits in its own queue.
class SessionState(DaemonEvent):
    """Session state transition."""

    type: Literal["session_state"] = "session_state"
    session_id: str
    state: Literal[
        "idle",
        "running",
        "awaiting_approval",
        "paused",
        "complete",
        "failed",
        "cancelled",
        "interrupted",
    ]
    reason: str | None = None
    #: Agent engine this session is running. Additive; older clients ignore
    #: it. None on a log event written before the field existed — the UI
    #: must not invent native/grok from that silence. New events always
    #: stamp the loop the session actually started with.
    engine: Literal["native", "grok"] | None = None
    #: With ``paused``: the app paused the turn because it was stuck, so the
    #: next message goes on with it. False for a pause at a cap. Additive.
    stuck: bool = False


#: @guide The conversation forked or a sibling was selected. The viewer drops rows after
#: that user turn and replaces it.
class ConversationReset(DaemonEvent):
    """The conversation forked or a sibling was selected (TD-1708).

    The viewer drops every row after the ``user_index``-th user message,
    replaces that user message with ``content``, and treats later events
    as the active sibling.  ``seq`` is stamped by the session log.
    """

    type: Literal["conversation_reset"] = "conversation_reset"
    session_id: str
    user_index: int
    sibling_index: int
    sibling_count: int
    content: str
    #: User turns the conversation holds after a sibling is selected, in the
    #: window's numbering (TD-5129: the session index numbers turns from it).
    #: None for an edit, whose ``user_turn`` follows and is turn
    #: ``user_index + 1``.
    user_turns: int | None = None


#: @always hand_edited
class RestoreFileEntry(BaseModel):
    """One file "Restore files to here" would change (TD-5125).

    ``change`` is what restoring does: ``modify`` the content, ``delete`` a
    file the agent made, or ``recreate`` one it deleted. A ``hand_edited``
    file was changed by something other than the agent after the agent did;
    it is left alone unless the person ticks it.

    From the undo store (TD-5585) each entry also says who changed it.
    ``by``: ``this`` chat, one of its background programs that is ``running``,
    an ``other_chat`` (``chats`` names those that may have had a part, by
    session id), somebody by ``hand``, or ``unsure``. All but the first two
    come with ``hand_edited``. ``by_command``: a command or an outside tool may
    have had a part in it, not only a file tool. ``keeps_others``: only the
    agent's part is taken out, what others changed in the file stays. ``lost``:
    it can't come back, and why. ``name_only``: the file holds keys, so ``diff``
    leaves it out.
    """

    path: str
    change: Literal["modify", "delete", "recreate"]
    hand_edited: bool = False
    kind: Literal["file", "link", "folder"] = "file"
    by: Literal["this", "running", "other_chat", "hand", "unsure"] | None = None
    by_command: bool = False
    chats: list[str] = Field(default_factory=list)
    keeps_others: bool = False
    lost: str | None = None
    name_only: bool = False


class RestoreLeftOut(BaseModel):
    """A file or folder that a restore can't or didn't bring back, and why (TD-5585).

    ``path`` is "." for the whole project. ``why`` is one of a few words, or
    what the system said.
    """

    path: str
    why: str


class RestoreGitState(BaseModel):
    """A repository of the project that is not as it was at the turn (TD-5585).

    ``folder`` is "" for the project's own. A branch is null when there was no
    commit on it, or none was checked out. ``commits`` go when the repository
    is put back, ``commits_back`` come back; both 0 when only something else
    differs (what is staged, a tag, a stash), or when git can't tell.
    """

    folder: str = ""
    by: Literal["this", "running", "other_chat", "hand", "unsure"] = "this"
    branch: str | None = None
    branch_now: str | None = None
    commits: int = 0
    commits_back: int = 0


#: @always files, diff, diff_truncated
#: @guide Answer to `preview_restore_files` (TD-5125): `plan_id`, `files` (`path`
#: relative to the repository, `change` `modify` | `delete` | `recreate`, `hand_edited`)
#: and `diff`, each file from how it was before that turn to how it is now, cut at
#: 200,000 characters when `diff_truncated`. Scrubbed for secrets like a logged event,
#: and without files that hold keys (`.env`, ...). `covers` (TD-5585): `project` says
#: that whatever changed the project's files is known, commands too, and `file_edits`
#: that only the agent's own file edits are. For `project`, each file also has `by`
#: (`this` | `running` | `other_chat` | `hand` | `unsure`), `by_command`, `chats`,
#: `kind`, `keeps_others`, `lost` and `name_only`; `not_covered` lists what the undo
#: doesn't know (`path`, `why`), and `git_state` the repositories that differ (`folder`,
#: `by`, `branch`, `branch_now`, `commits`, `commits_back`). No files and no `git_state`
#: means nothing to restore.
class FilesRestorePreview(DaemonEvent):
    """What "Restore files to here" would undo (TD-5125). This connection only.

    ``files`` is every file the agent changed since the turn, with paths
    relative to the repository; ``diff`` shows each from how it was then to
    how it is now (the changes a restore takes away), cut at a size limit
    when ``diff_truncated``. ``covers`` says whether every change of the
    project's files is known or only the agent's own file edits, and
    ``not_covered`` what is missing even so (TD-5585). No files and no
    ``git_state`` means nothing to restore.
    """

    type: Literal["files_restore_preview"] = "files_restore_preview"
    seq: int = 1
    session_id: str
    turn_id: str
    plan_id: str
    files: list[RestoreFileEntry] = Field(default_factory=list)
    diff: str = ""
    diff_truncated: bool = False
    covers: Literal["file_edits", "project"] = "file_edits"
    not_covered: list[RestoreLeftOut] = Field(default_factory=list)
    git_state: list[RestoreGitState] = Field(default_factory=list)
    undoes: int | None = None


#: @always full_path, file, whole
#: @guide Answer to `open_result` (TD-5601): `full_path` where the file lies on the daemon's
#: computer, or, when `send` was asked for, `file`: the copy as `list_artifacts` has it, whose
#: bytes `read_artifact_chunk` gives. `whole` is false for a page that needs other files
#: beside it, which a copy does not have.
class ResultFile(DaemonEvent):
    """Answer to ``open_result`` (TD-5601). This connection only.

    ``full_path`` is for a window on this computer, which opens it with ``open_path``.
    ``file`` is the copy for any other. ``whole`` is false when the copy is a page with
    pictures, styles or scripts of its own beside it: they stay on the computer.
    """

    type: Literal["result_file"] = "result_file"
    seq: int = 1
    session_id: str
    path: str
    full_path: str | None = None
    file: ArtifactEntry | None = None
    whole: bool = True


class ChangedFile(BaseModel):
    """One file that a turn changed (TD-5601).

    ``by``: ``this`` chat, or one of its background programs that is ``running``. In
    ``turn_changes`` also a file that this chat did not change for certain: an ``other_chat``,
    somebody by ``hand``, or ``unsure``. ``also``: somebody else changed the file meanwhile as
    well. ``unseen`` says why ``diff`` does not have it: it holds ``keys``, is no ``text``, is
    too ``big``, or how it was is ``gone``.
    """

    #: Relative to the project's folder.
    path: str
    change: Literal["added", "changed", "removed"]
    by: Literal["this", "running", "other_chat", "hand", "unsure"] = "this"
    also: bool = False
    unseen: Literal["keys", "text", "big", "gone"] | None = None


#: @always files, diff, diff_truncated
#: @guide Answer to `show_turn_changes` (TD-5601): `files` (`path`, `change` `added` |
#: `changed` | `removed`, `by`, `also`, `unseen`), the ones this chat changed first, and
#: `diff`, each file from how it was before the turn to how it was at its end, cut at 200,000
#: characters when `diff_truncated`. Scrubbed for secrets like a logged event, and without
#: files that hold keys (`.env`, ...).
class TurnChanges(DaemonEvent):
    """The files that a turn changed, before and after it (TD-5601). This connection only."""

    type: Literal["turn_changes"] = "turn_changes"
    seq: int = 1
    session_id: str
    turn_id: str
    files: list[ChangedFile] = Field(default_factory=list)
    diff: str = ""
    diff_truncated: bool = False


#: @always kind, units, text_bytes, tokens, error_code, message
#: @guide Answer to `extract_attachment` (TD-5131): `request_id`, `name`, `kind` (`pdf`
#: | `docx` | `xlsx`), `units` (pages or sheets; 0 for DOCX), `text_bytes` (what the
#: caps measure) and `tokens` (an estimate at 4 characters a token). A refusal sets
#: `error_code` (`attachment_too_large`, `attachment_unreadable`, `attachment_no_text`,
#: `attachment_not_document`, ...) and `message`, with the counts 0.
class AttachmentExtracted(DaemonEvent):
    """Answer to ``extract_attachment`` (TD-5131). This connection only.

    On success: ``kind`` (``pdf`` | ``docx`` | ``xlsx``), ``units`` (pages
    or sheets; 0 for DOCX), ``text_bytes`` (what the caps measure) and
    ``tokens`` (an estimate at the daemon's chars-per-token). On a refusal
    ``error_code`` and ``message`` say why, in the copy the same file would
    earn on send, and the counts stay 0. A file that is not a document is
    ``attachment_not_document``.
    """

    type: Literal["attachment_extracted"] = "attachment_extracted"
    seq: int = 1
    session_id: str
    request_id: str
    name: str
    kind: Literal["pdf", "docx", "xlsx"] | None = None
    #: Pages for a PDF, sheets for an XLSX, 0 for a DOCX.
    units: int = 0
    #: UTF-8 size of the extracted text: what the caps measure.
    text_bytes: int = 0
    tokens: int = 0
    error_code: str | None = None
    message: str = ""


#: @always restored, removed, left_alone, lfs_pointers
#: @guide Files were put back as they were before a user turn (TD-5125): `restored`,
#: `removed`, `left_alone` (hand-edited files nobody ticked) and `lfs_pointers` (written
#: as a pointer because the object is not stored locally), all named from `root`.
#: From the undo store (TD-5585): `not_done` (`path`, `why`) was asked for and stayed,
#: `git_state` names the repositories that went back, `undoes` is the `seq` of the
#: restore that this one took back, and `undo_point` is set when `preview_restore_files`
#: can take this one back by its `seq`.
class FilesRestored(DaemonEvent):
    """Files were put back as they were before a user turn (TD-5125).

    ``restored`` were written, ``removed`` were deleted, ``left_alone`` are the
    hand-edited files nobody ticked, and ``lfs_pointers`` were written as a
    git-lfs pointer because the object is not stored locally. All are named
    from ``root``, the folder of the repository; an engine from before TD-5582
    leaves it out. ``undo_point`` is where the undo store keeps the files as
    they were just before (TD-5585): with it this can be taken back.
    """

    type: Literal["files_restored"] = "files_restored"
    session_id: str
    turn_id: str
    restored: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    left_alone: list[str] = Field(default_factory=list)
    lfs_pointers: list[str] = Field(default_factory=list)
    root: str = ""
    not_done: list[RestoreLeftOut] = Field(default_factory=list)
    git_state: list[str] = Field(default_factory=list)
    undo_point: int | None = None
    undoes: int | None = None


#: @always after_tool_call_ids
class SteerPoint(BaseModel):
    """Where a message sent mid-turn joined the running turn (TD-5112).

    ``turn_id`` is the running turn's own ``user_turn`` id. ``step`` counts
    the model calls that turn had made (0: it still waited for its model
    server, or does so again after a restart), and ``after_tool_call_ids`` is
    the tool batch whose results the model read just before this message.
    """

    turn_id: str
    step: int = Field(ge=0)
    after_tool_call_ids: list[str] = Field(default_factory=list)


#: @guide A user message the loop accepted, so replay can show the user's side without
#: inventing it. `turn_id` is the queued message's own id (TD-5155). `steer` is set when
#: a message sent mid-turn joined the running turn at a tool-batch boundary, or while it
#: waited for its model server, instead of starting one (TD-5112): `turn_id` (the
#: running turn's), `step` (its model calls so far, 0 before the first) and
#: `after_tool_call_ids` (the batch the model read just before it); the audit database
#: records the same point in `steers`. Logging it moves the session's `updated_at`, so
#: `session_list` orders by use (TD-5111). `run_permissions` echoes the `tst run` rules
#: the turn runs under (TD-5118), `null` for a turn without them. `line_comments`
#: (TD-5132) are the diff comments a `submit_line_comments` message carried (`id`,
#: `path`, `start_line`, `end_line`, `body`, `base_seq`), so the window can mark each
#: resolved once a later write touches its lines (writes between `base_seq` and the turn
#: carry the range; one that touches it leaves it outdated); `null` for any other turn.
class UserTurn(DaemonEvent):
    """A user message the loop has accepted (needed for honest replay).

    The client echoes locally on send. This event exists so a restarted
    daemon can replay the user's side of the transcript without inventing
    it. ``turn_id`` lets a live echo and the replayed event be the same
    row rather than a duplicate.

    ``steer`` is set when the message was sent while a turn ran and the
    loop handed it to that turn at a tool-batch boundary (TD-5112): no
    new turn starts, and the model reads it before its next step.
    Additive; ``None`` for a message that starts a turn.

    ``run_permissions`` (TD-5118) are the ``tst run`` rules this turn runs
    under, as the daemon took them, so the run can tell they were applied
    and a replay shows why a call ran or was refused without asking.
    Additive; ``None`` for a turn with none.

    ``line_comments`` (TD-5132) are the diff comments this message carried,
    as the daemon took them, so the window can mark each one resolved when
    a later write touches its lines. Additive; ``None`` for any other turn.
    """

    type: Literal["user_turn"] = "user_turn"
    session_id: str
    turn_id: str
    content: str
    #: Set when the message steered a running turn instead of starting one (TD-5112).
    #: Additive: older daemons omit it, and null starts a turn.
    steer: SteerPoint | None = None
    #: The ``tst run`` rules this turn runs under (TD-5118). Additive: older daemons
    #: omit it, and null is a turn without them.
    run_permissions: RunPermissions | None = None
    #: The diff comments this message carried (TD-5132), so the window can mark each
    #: resolved once a later write touches its lines. Additive.
    line_comments: list[LineCommentAnchor] | None = None
    #: CHAT-02: ``content`` folds a text file's body in for the model. The
    #: window shows ``typed`` and a chip per ``attachments`` instead, and
    #: matches its own echo on ``typed``. Additive; None when there were no
    #: files or the daemon predates it.
    typed: str | None = None
    attachments: list[TurnAttachment] | None = None
    #: Additive (TD-5581): ``[REDACTED]`` in this row hides a value on the screen that
    #: the model did read. Set by the log's scrub; None when it hid nothing.
    masked: bool | None = None
    #: Additive (TD-5602): no person wrote it. The app started the turn, because a
    #: background command ended; ``content`` says it in one sentence.
    from_app: bool = False


#: @guide The `user_message` with this `message_id` is saved, now or earlier (TD-5508).
#: Written straight to the connection that sent it, never logged: the `user_turn` and
#: `queued_messages` rows of a replay carry the same id, so a client that missed this
#: one finds out there or by sending the message again. The window keeps each message it
#: sends in browser storage until one of the three names its id, and sends it again with
#: that id after a reconnect. A daemon that does not know ids sends none of this, so the
#: window sends it nothing twice: a message whose turn never began goes back to the
#: composer.
class UserMessageAccepted(DaemonEvent):
    """The message with this id is saved on disk (TD-5508).

    Answers a ``user_message`` that carried a ``message_id``, to that
    connection only, once its queue file is written: from here a restart
    keeps it. Never logged. The ``user_turn`` cannot do this job alone, as
    it comes when the turn starts, which for a queued message is a whole
    turn later. A lost answer costs nothing: the window sends the message
    again and gets another, and a replay's ``user_turn`` or
    ``queued_messages`` with the id confirms it as well.

    The ``user_turn`` it becomes carries the same id as its ``turn_id``.
    """

    type: Literal["user_message_accepted"] = "user_message_accepted"
    seq: int = 1
    session_id: str
    message_id: str


#: @always images_dropped
class QueuedMessageEntry(BaseModel):
    """One message a restart left held (TD-5155).

    ``content`` is the text the ``user_turn`` will show. ``images_dropped``
    counts attached images that were not kept: the message goes out without
    them. They are kept, unless their file is gone, an older version wrote the
    queue, or the chat is on the Grok engine.
    """

    queued_id: str
    content: str
    images_dropped: int = 0


#: @always messages
#: @guide The messages a restart left held, in order, whole each time (TD-5155):
#: `queued_id`, `content` (what the `user_turn` will show) and `images_dropped`
#: (attached images that are not there any more). Nothing in it is sent until the person
#: picks Send. `following` names in the same way those that wait for a turn that goes on
#: after the restart, that were next when no turn was cut, or that came while TST Desk was
#: about to restart: each begins by itself, and is no longer waiting once a `user_turn`
#: has its id (TD-5587). `remove_queued` takes one out before that. Logged after a restart
#: that left any and on every `send_queued` or `remove_queued`, and logged again when the log window
#: trimmed the last one away, so the latest in a replay is the list.
class QueuedMessages(DaemonEvent):
    """The session's held messages, in order, whole each time (TD-5155).

    A message the daemon accepted but no turn had started when it stopped
    comes back here instead of being sent: the person picks ``send_queued`` or
    ``remove_queued``. In ``following`` are those that begin by themselves.
    Logged when the list changes and after a restart that left any, so the
    latest one in a replay is the list.
    """

    type: Literal["queued_messages"] = "queued_messages"
    session_id: str
    messages: list[QueuedMessageEntry] = Field(default_factory=list)
    following: list[QueuedMessageEntry] = Field(default_factory=list)


#: @guide A streamed chunk of assistant output. Additive `response_id` names the model
#: response it belongs to (TD-5159); text the daemon writes itself (a failure, a
#: progress note) has none.
class AssistantDelta(DaemonEvent):
    """A streamed chunk of assistant output.

    ``response_id`` (TD-5159, additive) names the model response the text
    belongs to, so an ``assistant_retract`` can withdraw exactly that
    response. Lines the daemon writes itself (a failure, a progress note)
    and older daemons leave it ``None``; such text is never withdrawn.
    """

    type: Literal["assistant_delta"] = "assistant_delta"
    session_id: str
    delta: str
    #: The model response this text belongs to (TD-5159), so an ``assistant_retract``
    #: can withdraw exactly it. Absent or null on text the daemon writes itself (a
    #: failure, a progress note) and from older daemons; such text is never withdrawn.
    response_id: str | None = None


#: @guide Which tier and model write the response `response_id`, sent before its text.
#: The window labels each reply with it and shows a hand-over line when the tier changes
#: (JOURNEY1-10). `continues` (additive) says that the response before it was cut at the
#: output cap and this one goes on from it. `clean` (additive, TD-5607): the text of this
#: response holds only what is for the person; what the agent wrote for the app comes as
#: `assistant_reasoning` with `for_app`. `corrects` (additive, TD-5607) comes in a second
#: event for the same response, before its first text: this report takes the place of the
#: one above it, which stays.
class AssistantModel(DaemonEvent):
    """Which tier and model write the response ``response_id`` (JOURNEY1-10).

    Sent once per model response, before its text. The window labels each
    reply with it and marks the point where a chat moves from one tier to
    another, so the person can see who is answering.

    ``continues`` (additive): the response before it was cut at the output cap
    in plain text, and this one goes on from where it stopped (TD-5502).

    ``clean`` (additive, TD-5607): the response's text is for the person alone, without the
    lines the app asked for. ``corrects`` (additive): sent once more for the same response,
    before its first text, when that text takes the place of the report above it.
    """

    type: Literal["assistant_model"] = "assistant_model"
    session_id: str
    response_id: str
    tier: Literal["brain", "worker", "validator"]
    model: str
    #: The response before it was cut at the output cap, and this one goes on from where
    #: it stopped. Absent from older daemons.
    continues: bool = False
    #: Its text holds nothing that is for the app (TD-5607). Absent from older daemons, whose
    #: replies may hold such lines.
    clean: bool = False
    #: Its text takes the place of the report above it (TD-5607).
    corrects: bool = False


#: @guide A streamed chunk of a reasoning model's thinking. Separate from
#: `assistant_delta` because it is not part of the answer: the window folds it behind a
#: disclosure, one per step in place among that reply's tool calls and text, so the live
#: step's thinking sits under the earlier calls (TD-5470), and it is never replayed to
#: the provider as assistant speech. OpenRouter `reasoning_details` flatten into this
#: event for the UI; the raw array is echoed on the next assistant message after tools,
#: not as speech. Carries the same `response_id` as the deltas (TD-5159). `for_app`
#: (additive, TD-5607): the agent wrote this in its reply, as the answer to a question of
#: the app's, so it is no part of what the person reads.
class AssistantReasoning(DaemonEvent):
    """A streamed chunk of a reasoning model's thinking (TD-1901).

    Deliberately not an ``assistant_delta`` with a flag.  The transcript
    has to be able to tell thinking from answer long after the stream
    ended — to fold one and not the other, and to keep reasoning out of
    what is replayed to the provider — and a flag on a shared type makes
    that a runtime check every consumer has to remember to perform.

    It has the same shape as ``assistant_delta``, and only that one's content is
    the answer.
    """

    type: Literal["assistant_reasoning"] = "assistant_reasoning"
    session_id: str
    delta: str
    #: The model response this thinking belongs to (TD-5159), as on
    #: ``AssistantDelta``.
    response_id: str | None = None
    #: What the agent wrote in its reply for the app (TD-5607): how the goal stands, whether
    #: a step does its part. Absent on thinking.
    for_app: bool = False


#: @guide Withdraw every `assistant_delta` and `assistant_reasoning` with this
#: `response_id`, and the loop asks again under a new id. `reason` says why: the
#: provider went quiet partway through that response (`stream_stalled`, TD-5159), the
#: endpoint cut it off (`stream_interrupted`, TD-5183), the reply guard cut it
#: (`reply_guarded`, TD-5175), or the response ended at the output cap with only
#: thinking and is asked again with a larger `max_tokens` (`output_cap_thinking`,
#: TD-5233), or ended there inside a tool call (`output_cap_tool_call`, TD-5461). With
#: four reasons nothing is asked again: the response said nothing to the person, and the
#: reply before it stands. `not_asked_for`: "Not asked for", the message does not want
#: the older work (`todo_loop`, `older_asked`). `goal_met`: "Goal: met", the answer to a
#: question about the goal. `nothing_to_do`: "Nothing to do now" (`todo_loop`,
#: `promise_asked`). `nothing_new`: it said the same as the reply before it, or held
#: only sentences of the app's own note; a goal line at its end is still read. Also for
#: "Goal: needs the user, ..." alone once more, after the question whether the request
#: is not the go-ahead already: the comparison (`goal_check`) and the ending say what it
#: needs. Also for an answer to the app's question that broke off when the call failed.
#: The turn can go on after a `goal_met`. Before a move to a backup it is the failed
#: call's error code (TD-5120), or `insufficient_credits` or `quota_exhausted` when the
#: account ran dry partway. Tool calls already run and earlier responses in the turn
#: stay. An older client drops the event and keeps the withdrawn text above the retry.
class AssistantRetract(DaemonEvent):
    """Withdraw one model response's shown text and thinking (TD-5159).

    The provider went quiet partway through the reply (``reason`` is the
    error code, ``stream_stalled``), and the loop asks again. The same
    goes for a reply the endpoint cut off (``stream_interrupted``,
    TD-5183), one the reply guard cut (``reply_guarded``, TD-5175), and
    one that spent the whole output cap thinking and is asked again with
    a larger cap (``output_cap_thinking``, TD-5233), or stopped there
    inside a tool call (``output_cap_tool_call``, TD-5461), and for one that
    TST Desk's own restart cut off (``restart``, TD-5587). One goes and is
    not asked again: an answer that is only a line for the app, so the reply
    before it stands. That is "Not asked for" to its question about older open
    work (``not_asked_for``, after ``todo_loop`` ``older_asked``), "Goal:
    met" to one about the goal (``goal_met``) and "Nothing to do now"
    (``nothing_to_do``, after ``promise_asked``), and an answer that repeats the
    reply before it or the app's own words, that is only "Goal: needs the user, ..."
    once more, or that broke off (``nothing_new``). Every
    ``assistant_delta`` and ``assistant_reasoning`` carrying this
    ``response_id`` is no longer part of the reply: a client removes it,
    and the retry streams under a new id. Nothing else on the row goes:
    tool calls that already ran, and text from earlier responses in the
    turn, stay. The partial text never entered the model's conversation.
    A client that does not know this event drops it and keeps showing the
    withdrawn text above the retry.
    """

    type: Literal["assistant_retract"] = "assistant_retract"
    session_id: str
    response_id: str
    reason: str


#: @guide A tool call about to execute, with its decision class. The class is judged on
#: the same workspace-joined paths dispatch uses, so a relative path shows the class the
#: call runs with; `arguments` stay as the model sent them (TD-5148). `worker_id` and
#: `parent_call_id` are set when a `delegate`, `workflow` task or checker child made the
#: call (TD-5423): the child's run (`run-` and twelve hex digits, new for each run) and
#: the `delegate` or `workflow` call that started it. A child's `tool_call_id` is
#: `<worker_id>/<the child model's own id>`, unique to the run. The child's calls are
#: relayed onto the parent's log, so the audit writer records them and a window nests
#: them in Activity under the call `worker_run_started` named; the chat, the Files pane,
#: its review comments' open/resolved status, `tst run`'s refusal count and the history
#: before a window leave them out. Null for the session's own calls; an older client
#: ignores both.
class ToolCall(DaemonEvent):
    """A tool call about to be executed."""

    type: Literal["tool_call"] = "tool_call"
    session_id: str
    tool_call_id: str
    name: str
    arguments: dict[str, Any]
    decision_class: Literal["A", "B", "C"] | None = None
    #: TD-5423: set when a delegate, workflow task or checker child made the
    #: call: ``worker_id`` names that child's run, ``parent_call_id`` the
    #: ``delegate`` or ``workflow`` call that started it. The child's events
    #: are relayed onto the parent's log; a window nests them under the call
    #: its ``worker_run_started`` named, never by matching this id.
    worker_id: str | None = None
    #: TD-5423: the ``delegate`` or ``workflow`` call that started that child.
    parent_call_id: str | None = None


#: @guide A `delegate` or `workflow` call started a child's run (TD-5423): its
#: `worker_id` and the starting call's `parent_call_id`. Logged once per run, at spawn,
#: while that call is being dispatched (for a background worker too), before any event
#: of the run; so the call is the one waiting under that id. Activity nests the run
#: under it, and the audit writer records the run on that call's own row
#: (`spawned_runs`); when two calls wait under the id (one reply naming two calls alike)
#: neither does, and the run stands alone.
class WorkerRunStarted(DaemonEvent):
    """A ``delegate`` or ``workflow`` call started a child's run (TD-5423).

    Logged on the parent's log once per run, at spawn, while that call is
    the one being dispatched: a foreground ``delegate``, a ``workflow``
    task or checker, or a background ``delegate`` (whose run may wait for a
    slot after its call returned). So the call it names is the latest
    earlier ``tool_call`` with ``parent_call_id``: call ids repeat across
    replies (``call_0``), and this is what says which one started the run.
    Every event of the run carries the same ``worker_id``; the audit writer
    records the run on that call's own ``tool_calls`` row
    (``spawned_runs``).
    """

    type: Literal["worker_run_started"] = "worker_run_started"
    session_id: str
    worker_id: str
    parent_call_id: str


class WorkerStep(BaseModel):
    """One step of a delegated worker's run, for display only (TD-5117).

    The worker's transcript rides on the ``delegate`` call's
    ``tool_result`` so the window can show it. The parent model never
    sees it: its tool message is the capped summary in ``output``.
    ``text`` is cut to a few thousand characters per step, and
    ``truncated`` says so.
    """

    kind: Literal["task", "reply", "tool_call", "tool_result", "note"]
    text: str
    tool: str | None = None
    status: Literal["success", "error"] | None = None
    #: The step's text was cut to a few thousand characters.
    truncated: bool = False


#: @always duration_ms
class AfterWriteRun(BaseModel):
    """One after-write hook, a formatter or a linter, that ran on a write's files (TD-5135).

    ``status`` is ``passed`` (exit 0), ``failed`` (another exit code),
    ``timed_out`` (killed at its ``timeout_seconds``) or ``error`` (it
    could not start). ``changed`` says it rewrote a file, as a formatter
    does. The output goes to the model in the call's ``output``; this is
    the step timeline's record of it.
    """

    name: str
    status: Literal["passed", "failed", "timed_out", "error"]
    exit_code: int | None = None
    duration_ms: int = 0
    #: The hook rewrote a file, as a formatter does.
    changed: bool = False


#: @always truncated
#: @guide The outcome of a tool call, with an error code and diff when applicable.
#: `allowed_by` names the read-only shell list entries that let the call run without
#: asking, and is empty when a policy rule, an approval or any other class default
#: decided (TD-5103). `transcript` holds a `delegate` child's steps (task, replies, tool
#: calls and results, notes), for display only: the model gets the capped summary in
#: `output`. A `workflow` call's holds each worker's and checker's steps under a header
#: (TD-5195). It is empty for every other tool (TD-5117). `waits_for` is `goal` when the
#: call was refused only because the chat has no goal yet: the window says "waiting for
#: the goal first", not "failed" (TD-5536). A child's relayed result carries its
#: `worker_id` and `parent_call_id`, as on its `tool_call` (TD-5423), and is sent as
#: soon as that call ends; a child call its run never finished has `status` `error` and
#: `error_code` `cancelled` (the run was stopped or cancelled) or `worker_failed` (a
#: crash escaped dispatch), its output starting "Not finished", or `approval_stopped`
#: (stopped while its approval card was still open; output "Not run"). An approval entry
#: reads cancelled only when its call ends `approval_stopped`; one the person approved
#: stays approved when the run is stopped after. `hooks` lists the after-write hooks (a
#: formatter or linter from `hooks.after_write`) that ran on an `fs_write` or
#: `fs_edit`'s files: each `name`, `status` (`passed`, `failed`, `timed_out`, `error`),
#: `exit_code`, `duration_ms` and whether it `changed` a file. The step timeline shows
#: their time; a failure's output is already in `output`, for the model (TD-5135).
class ToolResult(DaemonEvent):
    """The result of a tool call."""

    type: Literal["tool_result"] = "tool_result"
    session_id: str
    tool_call_id: str
    status: Literal["success", "error"]
    output: str
    truncated: bool = False
    #: Machine-readable code for ``error`` status ("approval_denied",
    #: "policy_denied", "boundary_refusal", …).  Carried so the UI can
    #: distinguish "denied by user" from a generic handler error (TD-1007).
    error_code: str | None = None
    #: Unified diff of what a write changed (TD-604), for display.
    diff: str | None = None
    #: The read-only shell list entries that let the call run without
    #: asking (TD-5103). Empty when anything else decided: a policy rule,
    #: an approval, or another class default. The audit row keeps them.
    allowed_by: list[str] = Field(default_factory=list)
    #: A ``delegate`` call's worker transcript (TD-5117), for display.
    #: Empty for every other tool.
    transcript: list[WorkerStep] = Field(default_factory=list)
    #: The after-write hooks that ran on an fs_write or fs_edit's files
    #: (TD-5135), with how long each took. Empty for every other call.
    hooks: list[AfterWriteRun] = Field(default_factory=list)
    #: TD-5423: a worker's call, as on its ``tool_call``.
    worker_id: str | None = None
    parent_call_id: str | None = None
    #: TD-5536: the call was held back, not broken: it runs once the agent has
    #: written its goal. ``None`` for every other result, and in older logs.
    waits_for: Literal["goal"] | None = None
    #: Additive (TD-5581): ``[REDACTED]`` in ``output`` hides a value on the screen that
    #: the model did read. Set by the log's scrub; None when it hid nothing.
    masked: bool | None = None
    #: Additive (TD-5590): how the check that the call was ended, from a tool that knows:
    #: 0 when it passed. ``None`` for every other tool, ``shell`` too: its exit code
    #: stands in ``output``.
    check_code: int | None = None


#: @guide A streamed chunk of a shell command's stdout or stderr.
class ShellOutput(DaemonEvent):
    """A streamed chunk of a shell command's stdout or stderr (TD-605).

    Emitted by the shell handler as output arrives, so the timeline shows
    command output live rather than one block at the end.
    """

    type: Literal["shell_output"] = "shell_output"
    session_id: str
    tool_call_id: str
    stream: Literal["stdout", "stderr"]
    chunk: str


#: @guide Progress an MCP server reported for a running tool call: count, optional total
#: and message (TD-5105). Thinned to two a second.
class ToolProgress(DaemonEvent):
    """Progress a long tool reported while it runs (TD-5105).

    MCP servers send ``notifications/progress`` against the call's token.
    ``total`` is absent when the server does not know it.  Events are
    thinned to two a second per call.
    """

    type: Literal["tool_progress"] = "tool_progress"
    session_id: str
    tool_call_id: str
    progress: float
    total: float | None = None
    message: str | None = None


class PolicyRuleSummary(BaseModel):
    """A saved policy rule, surfaced to clients (TD-803).

    ``(tool, args)`` is the identity used for individual revocation in
    settings.  ``exact`` (TD-5149) is the one text ``args`` matches when it
    has no wildcard, with Always allow's escapes read back
    (``app/[[]id]/page.tsx`` → ``app/[id]/page.tsx``), so the window can
    show the path a rule is for; ``None`` for a glob.
    """

    tool: str
    args: str
    effect: Literal["auto", "ask", "never"]
    #: The one text ``args`` matches when it has no wildcard, with Always allow's
    #: escapes read back (``app/[[]id]/page.tsx`` → ``app/[id]/page.tsx``). Null for a
    #: glob; absent from an older daemon (TD-5149).
    exact: str | None = None


class ApprovalWorker(BaseModel):
    """Which child is asking, on a child's approval card (TD-5268).

    A ``delegate`` or ``workflow`` child's call parks on its parent's
    session, and the card used to read as if the session's own agent had
    asked. ``id`` is the child's run (its ``worker_id`` since TD-5423, the
    prefix of its tool-call ids); ``parent_call_id`` is the ``delegate`` or
    ``workflow`` call that started it. ``tier`` is the tier's name, never a
    model slug.
    """

    id: str
    parent_call_id: str
    via: Literal["delegate", "workflow"]
    kind: Literal["worker", "research", "check"]
    agent: str | None = None
    #: A workflow task's number, from 1. None for a ``delegate`` child.
    index: int | None = None
    label: str = ""
    task: str = ""
    tier: str = ""
    #: Set when the child works in a worktree of its own: the paths on the
    #: card are in that copy, not in the session's folder.
    worktree_branch: str | None = None


class ApprovalSandbox(BaseModel):
    """What a shell command on an approval card would run in (TD-5294).

    ``level`` ``none`` with ``outside`` true: the closed-off space is off for this
    workspace or the command is excluded, so it runs on the computer.
    ``level`` ``none`` without it: the closed-off space applies but cannot run here,
    so the command is refused. ``line`` is the card's own sentence.
    """

    level: Literal["full", "partial", "none"]
    backend: str
    outside: bool = False
    gaps: list[str] = Field(default_factory=list)
    line: str


#: @guide A tool call parked for approval, with the summary, the reason, and the rule
#: "always allow" would write (none for class C or a chained shell command, while the
#: workspace config is not trusted, or when it would replace a saved `ask` or `never`
#: rule for the same call, TD-5149). A shell call carries `sandbox`: the `level`
#: (`full`, `partial` or `none`), `backend`, `gaps`, `outside` when it runs on the
#: computer, and the card's `line` (TD-5294). A child's card carries `worker` (who is
#: asking, TD-5268; its `id` is the run) and, as its relayed calls do, `worker_id` and
#: `parent_call_id` (TD-5423): the window puts the card with that run, and takes it away
#: with the card's own call's result. A browser action on a site where the person is
#: signed in carries `always_allow_label` ("Always allow on <site>", TD-5471) instead of
#: a rule: Always allow then adds the site to the global list in `browser-sites.json`.
#: A call of an MCP or plugin tool also carries `proposed_allow_tool`, the rule for that
#: tool with any input, which `always_allow_tool` saves (TD-5586).
class ApprovalRequest(DaemonEvent):
    """A request for user approval of a tool call (TD-802).

    ``summary`` is the human-readable action ("Run `npm test`");
    ``reason`` is why approval is required ("decision class B requires
    approval", "policy rule `shell: rm *` → ask").

    ``proposed_always_allow`` (TD-803) is the rule that "always allow in
    this workspace" would write, or ``None`` when the call is a class-C
    decision that can never be always-allowed, or when the workspace config
    is not trusted and no rule could be saved into it (TD-5113), or when an
    ``ask`` or ``never`` rule with the same ``(tool, args)`` is saved and
    Always allow would replace it (TD-5149).  The client shows it before
    the user commits to saving it.
    """

    type: Literal["approval_request"] = "approval_request"
    session_id: str
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    #: APPROVE-03: for fs_write and fs_edit, the unified diff the call would
    #: write, computed before it is parked. None when it cannot be known.
    diff: str | None = None
    decision_class: Literal["A", "B", "C"]
    summary: str
    reason: str
    proposed_always_allow: PolicyRuleSummary | None = None
    #: TD-5471: the card's own Always allow offer, when it is not a workspace rule:
    #: "Always allow on <site>" for a signed-in site, which Always allow adds to the
    #: browser's global site list. Set: the card offers it, and ``always_allow`` takes
    #: it. None: the workspace rule above.
    always_allow_label: str | None = None
    #: TD-5586: the rule ``always_allow_tool`` would write: this outside tool (MCP or
    #: plugin) with any input. None: one of the app's own tools, a class-C call, a
    #: worker's card, or a rule that would not let this call run. Additive.
    proposed_allow_tool: PolicyRuleSummary | None = None
    #: TD-5294: for a shell call, what it would run in. None: not a shell
    #: call, or an autonomy run (its own container).
    sandbox: ApprovalSandbox | None = None
    #: TD-5268: the child that is asking. None: the session's own agent.
    #: Additive; an older viewer reads the same thing in ``summary``.
    worker: ApprovalWorker | None = None
    #: TD-5423: the child's run and the call that started it, as on its
    #: relayed ``tool_call``: a window puts the card with that run.
    worker_id: str | None = None
    parent_call_id: str | None = None

    @field_validator("summary")
    @classmethod
    def _summary_shows_what_runs(cls, value: str) -> str:
        """Hidden and direction-changing characters are written out, so a reader sees what runs."""
        # RENDERSEC-02: every reader of an approval sees the logical order.
        return reveal(value)


#: @guide An answer to an `approval_request` was taken (TD-5611), whoever gave it and
#: where: `outcome` is `approved`, `denied`, `always_allowed`, `skip_all`, `stopped` or
#: `timed_out`. Logged at that moment, before the call runs: the card goes then, in every
#: window, and an approved call shows as running. A card that was cut off with nobody
#: answering has only the call's `tool_result`. An older daemon sends none, and there the
#: result takes the card away as before.
class ApprovalAnswered(DaemonEvent):
    """A parked approval has its answer, before the call runs (TD-5611).

    Beside ``question_answered`` and ``plan_reviewed``, which say it for theirs. Without
    it a window that didn't give the answer kept the card until the command had ended.
    """

    type: Literal["approval_answered"] = "approval_answered"
    session_id: str
    tool_call_id: str
    outcome: ApprovalResult


#: @always description
class QuestionOption(BaseModel):
    """One choice on an ``ask_user`` question (TD-5121)."""

    label: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)


#: @always header, multi_select
class Question(BaseModel):
    """One ``ask_user`` question: 2-4 options, plus the person's own words."""

    question: str = Field(min_length=1, max_length=1000)
    header: str = Field(default="", max_length=40)
    options: list[QuestionOption] = Field(min_length=2, max_length=4)
    multi_select: bool = False


#: @guide An `ask_user` call parked its turn on one to four questions, each with 2-4
#: options (`label`, optional `description`), an optional `header` and `multi_select`
#: (TD-5121). The session goes to `awaiting_approval` with reason "waiting for your
#: answer" until `answer_question`, Stop, cancel, or `policy.approval_timeout_seconds`.
#: The window and the phone show the options as buttons; the call's `tool_result` clears
#: the card. Not emitted in an unattended run or a `tst run --on-ask deny-and-continue`
#: turn (TD-5118): the tool refuses there with `ask_user_unattended`. Nor for a question
#: whose text (question, header, label or description) the event log's secret scrub
#: would change: that is refused with `ask_user_secret_shaped`, so every client shows
#: the very labels the daemon checks answers against.
class QuestionRequest(DaemonEvent):
    """An ``ask_user`` call parked its turn on one to four questions (TD-5121).

    The turn waits like an approval (the session is ``awaiting_approval``)
    until ``answer_question`` answers or declines, Stop, cancel, or the
    approval timeout. The ``tool_result`` for the same ``tool_call_id``
    clears the card.
    """

    type: Literal["question_request"] = "question_request"
    session_id: str
    tool_call_id: str
    questions: list[Question] = Field(min_length=1, max_length=4)


QuestionOutcomeKind = Literal["answered", "declined", "stopped", "timed_out", "cancelled"]


#: @always answers
#: @guide How a parked `ask_user` call ended (TD-5121): `outcome` is `answered` (with
#: `answers`), `declined`, `stopped`, `timed_out` or `cancelled`. Logged before the
#: call's `tool_result`; the audit database records the questions and the answer in
#: `questions`.
class QuestionAnswered(DaemonEvent):
    """How a parked ``ask_user`` call ended, with the answers (TD-5121).

    Logged before the call's ``tool_result``; the audit database records
    the questions and this answer in ``questions``. ``answers`` is empty
    unless ``outcome`` is ``answered``.
    """

    type: Literal["question_answered"] = "question_answered"
    session_id: str
    tool_call_id: str
    outcome: QuestionOutcomeKind
    answers: list[QuestionAnswer] = Field(default_factory=list, max_length=4)


#: @guide An `exit_plan_mode` call parked its turn on the model's plan, in Markdown
#: (TD-5123). The session goes to `awaiting_approval` with reason "waiting for your plan
#: review" until `review_plan`, Stop, cancel, or `policy.approval_timeout_seconds`. The
#: window and the phone show the plan with Approve, Edit and Reject; the call's
#: `tool_result` clears the card. Only in plan mode, never in an unattended run or a
#: `tst run --on-ask deny-and-continue` turn (`exit_plan_unattended`), and not for a
#: plan the secret scrub would change (`plan_secret_shaped`). `tst run` exits
#: `approval_needed` on it in every mode.
class PlanReview(DaemonEvent):
    """An ``exit_plan_mode`` call parked its turn on a plan (TD-5123).

    The turn waits like an approval (the session is ``awaiting_approval``)
    until ``review_plan`` approves or rejects it, Stop, cancel, or the
    approval timeout. The window and the phone show the plan with
    Approve, Edit and Reject; the call's ``tool_result`` clears the card.
    """

    type: Literal["plan_review"] = "plan_review"
    session_id: str
    tool_call_id: str
    plan: str = Field(min_length=1, max_length=PLAN_MAX_CHARS)


PlanOutcomeKind = Literal["approved", "rejected", "stopped", "timed_out", "cancelled"]


#: @always plan, edited, feedback
#: @guide How a parked plan review ended (TD-5123): `outcome` is `approved` (with the
#: approved `plan`, `edited` when it is the person's edit), `rejected`, `stopped`,
#: `timed_out` or `cancelled`, plus the person's `feedback`. On approval the
#: `tier_state` with `plan: false` and the `plan_pinned` come first. Logged before the
#: call's `tool_result`.
class PlanReviewed(DaemonEvent):
    """How a parked plan review ended (TD-5123).

    Logged before the call's ``tool_result``. ``plan`` is the plan as
    approved (the person's edit when ``edited``), empty otherwise;
    ``feedback`` is what the person said with their decision.
    """

    type: Literal["plan_reviewed"] = "plan_reviewed"
    session_id: str
    tool_call_id: str
    outcome: PlanOutcomeKind
    plan: str = Field(default="", max_length=PLAN_MAX_CHARS)
    edited: bool = False
    feedback: str = Field(default="", max_length=4000)


#: @guide The plan the person approved, pinned to the session (TD-5123). The newest one
#: is the pinned plan: the Plan pane shows it, and every compaction carries it into its
#: summary ahead of the task list. `open` says whether it still has to be carried out:
#: `true` from the approval, `false` once a turn that carries it out has compared its
#: work with the goal and found it met; without it (an older version's event) the plan
#: counts as closed. The notes to the model quote an open plan only in the turns it
#: belongs to: the one it was approved in, one told to go on, one tried again after a
#: failure, and one that took it up when asked. Logged again as soon as the log window
#: rotates the last one out, and on attach if it is missing; a restart reads it back.
class PlanPinned(DaemonEvent):
    """The plan the person approved, pinned to the session (TD-5123).

    The newest one is the pinned plan. The Plan pane shows it, and every
    compaction carries it into its summary. Logged again when the log
    window rotates the last one out, and on attach if it is missing.

    ``open``: whether the plan still has to be carried out. Logged as False
    once the agent has compared its work with the goal and found it met. None
    is from an older version, which kept no such mark, and counts as closed:
    its plan may have been finished long ago.
    """

    type: Literal["plan_pinned"] = "plan_pinned"
    session_id: str
    plan: str = Field(min_length=1, max_length=PLAN_MAX_CHARS)
    #: The job still has this plan to carry out. Null or absent: an older version logged
    #: it, and it counts as closed.
    open: bool | None = None


#: @guide A decision appended to the autonomy ledger. A child's carries its `worker_id`
#: and `parent_call_id`, relayed onto the parent's log (TD-5423).
class DecisionLogged(DaemonEvent):
    """A decision appended to the autonomy ledger."""

    type: Literal["decision_logged"] = "decision_logged"
    session_id: str
    decision_class: Literal["A", "B", "C"]
    what: str
    why: str
    #: The revertable commit SHA; ``None`` for an uncommitted Class B
    #: entry (Class A always names one — TD-704 AC 3).
    commit: str | None = None
    #: TD-5423: a worker's decision, as on its ``tool_call``.
    worker_id: str | None = None
    parent_call_id: str | None = None


#: @guide A one-time notice that checkpointing is degraded.
class CheckpointNotice(DaemonEvent):
    """A one-time checkpoint degradation notice (TD-705).

    Emitted at most once per code per session — e.g. the workspace is
    not a git repository, or has pre-existing uncommitted changes.
    """

    type: Literal["checkpoint_notice"] = "checkpoint_notice"
    session_id: str
    code: str
    message: str


#: @always kind
#: @guide A line of a chat's saved `events.jsonl` could not be read, or names an event
#: this build does not know (ERR2B-05). Made on load at the seq that line held, so a
#: replay has no hole; `kind` is the event's type when the line still names one, else
#: empty. The window says so once per chat.
class EventUnreadable(DaemonEvent):
    """A line of a chat's saved log could not be read; it stands in its place (ERR2B-05).

    Written only on load, at the seq the unreadable line held, so a replay
    has no hole: a window read the hole as a lost frame and re-attached
    for ever. ``kind`` is the event's type when the line still names one
    (a newer build's event), else empty. Session-scoped, in the log.
    """

    type: Literal["event_unreadable"] = "event_unreadable"
    session_id: str
    #: The event's type when the line still names one (a newer build's event), else "".
    kind: str = ""


#: @always kept_as
#: @guide One of a chat's two files could not be read, and the chat goes on with what the
#: other one has (TD-5574). `lost` says which: `conversation` (what the model knows of the
#: chat; made again from the log, so results of older steps may be shortened and pictures
#: are gone) or `log` (what a window shows; it was empty, and what the conversation has
#: comes as `conversation_history`). `kept_as` is the damaged file's new name in the
#: chat's folder, empty when it was gone. `gaps` (TD-5605): messages from before an edit
#: may be missing, too. Session-scoped, in the log, once per loss; the window shows it as
#: a line of the chat.
class ChatRecovered(DaemonEvent):
    """A chat goes on with what was left of its files (TD-5574).

    Logged when the chat is first used after the loss, so the chat itself
    says from where on the model may know less, or the window show less,
    than was there.
    """

    type: Literal["chat_recovered"] = "chat_recovered"
    session_id: str
    #: Which of the two was damaged or gone.
    lost: Literal["conversation", "log"]
    #: The damaged file's new name in the chat's folder; empty when it was gone.
    kept_as: str = ""
    #: Some of the messages from before an edit may be missing: the log lost its
    #: beginning in an older version, and nobody can number what came before the edit.
    gaps: bool = False


#: @guide `sessions.json`, `scheduler/jobs.json` or `audit.db` could not be read at
#: start (ERR2B-04, ERR2B-06), or `sessions.json` was gone: `store` (`sessions`, `jobs`
#: or `audit`), `kept_as` (the damaged file's new name beside it, never written again;
#: empty for a `sessions.json` that was gone, TD-5568), `from_backup` (rows read
#: back from `<name>.bak`, which every save keeps) `rebuilt` (chats rebuilt from their
#: own `sessions/<id>/` folders) and `memory_only` (the audit log could not be opened at
#: all, so this run keeps it in memory). A small file is told the same way (TD-5569): the
#: `stars`, `pins`, folder `trust`, a `project_pins` file, a chat's `queue`, `chat_files`
#: or `grok` conversation, the job `templates`, the `phone_key` or a `setting`. It starts
#: anew, and `kept_as` is its path in the data folder, for `project_pins` the whole path.
#: So are the paired `phones` and `computers`, a chat's `conversation` (made again from
#: its log, see `chat_recovered`) and its `earlier` messages, those from before its log
#: (TD-5574).
#: Sent to each of the computer's own windows when it connects, for as long as the daemon
#: runs, and to the open ones when a file is found damaged later; Doctor shows a
#: `store:<name>` row too.
class StoreRecovered(DaemonEvent):
    """A store file could not be read at start and was kept aside (ERR2B-04).

    Sent to each of this computer's windows when it connects, for as long as
    the daemon runs. ``store`` says what the file held; ``kept_as`` is the
    damaged file's new name beside it, never written again, and empty for a
    chat list that was gone (TD-5568); ``from_backup``
    the rows read back from the last good copy; ``rebuilt`` the chats
    rebuilt from their own folders. Only the chat list and the jobs have
    either; a small file (TD-5569) starts anew.
    """

    type: Literal["store_recovered"] = "store_recovered"
    seq: int = 1
    store: Literal[
        "sessions",
        "jobs",
        "audit",
        "stars",
        "pins",
        "trust",
        "project_pins",
        "queue",
        "chat_files",
        "grok",
        "templates",
        "phone_key",
        "setting",
        "phones",
        "computers",
        "conversation",
        "earlier",
    ]
    kept_as: str
    from_backup: int
    rebuilt: int
    #: ERR2B-06: the audit log could not be opened at all (a read-only data
    #: folder); this run's audit records are kept in memory only.
    memory_only: bool = False


#: @guide An after-write review started running (TD-5158). It runs after `turn_complete`
#: and holds the loop until its `verify_result`, so the window shows Stop in that span
#: (Stop ends it, TD-5151). Not in the timeline. A review a restart cut off gets a
#: `verify_result` (`error`, "Not reviewed: TST Desk restarted during the review.") on
#: restore.
class VerifyStarted(DaemonEvent):
    """An after-write review started running (TD-5158).

    It runs after ``turn_complete`` and holds the loop until its
    ``verify_result``; Stop ends it (TD-5151). The window offers Stop in
    that span. Not shown in the timeline.
    """

    type: Literal["verify_started"] = "verify_started"
    session_id: str


#: @guide Interactive validator review of a write turn. Timeline only; not a chat bubble
#: (TD-4204). `verdict` is `pass`, `fail` or `error`; `error` means not reviewed: no
#: answer, or one that states no verdict (TD-5520). An unattended run's drift check that
#: gave no readable answer is reported the same way.
class VerifyResult(DaemonEvent):
    """Interactive validator review of a write turn (TD-4204).

    Timeline activity, not a chat bubble. ``pending`` is ask-mode only:
    the validator has not run until the human confirms.
    """

    type: Literal["verify_result"] = "verify_result"
    session_id: str
    verdict: Literal["pass", "fail", "error"]
    summary: str
    cost: float = Field(ge=0)
    pending: bool = False


#: Why a provider read again what a chat had sent before (TD-5588). "model": another model
#: went on with the chat; "level": the thinking level changed; "tools", "instructions": the
#: tools or the system prompt; "summary": older steps were summed up; "picture", "result",
#: "message": an older one changed; "pause": over five minutes since the last answer;
#: "forgotten": nothing of that, the provider did not have it any more.
FullReadReason = Literal[
    "model",
    "level",
    "tools",
    "instructions",
    "summary",
    "picture",
    "result",
    "message",
    "pause",
    "forgotten",
]


#: @always extra_cost
class FullRead(BaseModel):
    """What a chat paid in full again for one reason (TD-5588)."""

    reason: FullReadReason
    times: int = Field(ge=1)
    #: Tokens that had been sent before and were read anew, over all those times.
    tokens: int = Field(ge=1)
    #: Dollars more than if the provider had remembered them, at the model's prices.
    #: 0 when it has none.
    extra_cost: float = Field(default=0.0, ge=0)


#: @always classifier_cost, cost_by_tier
#: @guide Accrued spend: this turn, this session, all time, by tier, and the classifier
#: separately. A `consult` call (TD-5119) counts on the tier it asked, in the turn that
#: made it; a delegate child's lands on its parent's session, and so does each
#: `workflow` worker's and checker's (TD-5195). A host's own `usage.cost` wins over the
#: tier's prices; `unpriced_calls` and `unpriced_models` count calls to a remote model
#: with no prices whose host reported no cost, which the figures above count as 0, so
#: the meter shows a floor (`$1.20+`) and says the spend cap cannot see them (TD-5458).
#: `full_reads` says why the provider read again at full price what the chat had sent
#: before (TD-5588). The calls that keep a provider's memory while a turn waits
#: (`keep_prompt_warm`, TD-5596) count in this session's spend and not in the turn's.
class CostUpdate(DaemonEvent):
    """Accrued cost for the session."""

    type: Literal["cost_update"] = "cost_update"
    session_id: str
    #: Spend on the current turn so far, across every provider call it has
    #: made — a turn using a tool emits several of these, each carrying the
    #: running total, and the last agrees with turn_complete.cost (TD-1806).
    turn_cost: float = Field(ge=0)
    session_cost: float = Field(ge=0)
    total_cost: float = Field(ge=0)
    #: Decision-classifier worker calls (TD-703), tracked separately from
    #: main-loop cost.
    classifier_cost: float = Field(default=0.0, ge=0)
    #: Per-tier session spend (TD-1006) — keys are tier names that spent.
    #: Powers the title bar's hover breakdown. Classifier calls go to
    #: classifier_cost, not here.
    cost_by_tier: dict[str, float] = Field(default_factory=dict)
    #: TD-5458: calls whose cost is unknown (a remote model with no prices whose host
    #: reported no cost), and those models. The costs above count them as 0, so the
    #: window says the figure is a floor, not the spend, and that a spend cap cannot see
    #: them. Older daemons omit it, meaning 0.
    unpriced_calls: int = Field(default=0, ge=0)
    #: The models those calls went to, sorted (TD-5458).
    unpriced_models: list[str] = Field(default_factory=list)
    #: Why the provider read again, at full price, what this chat had sent before
    #: (TD-5588): one line for each reason, the dearest first. Empty when it never
    #: happened or the provider says nothing of its memory. Older daemons omit it.
    full_reads: list[FullRead] = Field(default_factory=list)


#: TD-5435: what decided whether a tier takes images. "none": its server's list named
#: the model and said nothing; "unlisted": its server was asked and its list does not
#: name the model; "unreachable": asking failed; "unchecked": its server has not been
#: asked yet.
VisionSource = Literal["config", "host", "name", "none", "unlisted", "unreachable", "unchecked"]
"""What decided whether a tier takes images (TD-5435): ``model_vision.image_support``.

``none``: its server's list named the model and said nothing about images.
``unlisted``: its server was asked and its list does not name the model.
``unreachable``: asking its server failed.
``unchecked``: its server has not been asked yet.
"""


#: @guide Whether this chat asks before it acts (TD-5586). Sent when it changes, and when
#: a chat is opened that does not ask: a chat with none of these asks. `permissions` is
#: what the person chose for this chat; the computer-wide switch
#: (`setup_state.skip_all_approvals`) and a managed lock stand above it.
class ChatPermissionsChanged(DaemonEvent):
    """What a chat may do without asking, as the person chose it (TD-5586)."""

    type: Literal["chat_permissions"] = "chat_permissions"
    session_id: str
    permissions: ChatPermissions


#: @always reason, decision_class, arguments, questions, plan
class HeldAsk(BaseModel):
    """One thing a chat with "Ask me once, at the end" held for the end (TD-5593).

    ``kind``: ``call`` is a tool call that would have asked, ``import`` a file from outside
    the project that its instructions name, ``question`` an ``ask_user`` call with its
    ``questions``, ``plan`` a finished ``plan``. ``arguments``, ``diff``, ``sandbox`` and
    ``worker`` are as on ``approval_request``. ``id`` is the app's own and new each time, so
    that no answer is ever one to something else; ``tool_call_id`` names the call. ``place``:
    the site or the window that a click or a key was meant for, and a yes counts for.
    ``ahead``: the agent asks for a later step, which runs after a yes only when the steps
    before it are done. ``parts``: the commands of a ``shell`` line that ask, when there are
    several; the answer is for all of them, ``arguments`` has them below each other, and
    ``summary`` names the first.
    """

    id: str
    tool_call_id: str = ""
    place: str = ""
    kind: Literal["call", "import", "question", "plan"]
    tool_name: str
    summary: str
    reason: str = ""
    decision_class: Literal["A", "B", "C"] = "B"
    arguments: dict[str, Any] = Field(default_factory=dict)
    diff: str | None = None
    sandbox: ApprovalSandbox | None = None
    worker: ApprovalWorker | None = None
    questions: list[Question] = Field(default_factory=list)
    plan: str = ""
    ahead: bool = False
    parts: list[str] = Field(default_factory=list)

    @field_validator("summary")
    @classmethod
    def _summary_shows_what_runs(cls, value: str) -> str:
        """As on ``approval_request``."""
        return reveal(value)


#: @guide What a chat with "Ask me once, at the end" (`set_permissions` `at_end`) held for
#: the end and the person has yet to answer (TD-5593): the whole list, sent before the
#: `turn_complete` of a turn that changed it, when some of it is answered, and when a chat
#: is opened that has one. An empty list means nothing waits. Each held call got a
#: `tool_result` with `error_code` `ask_held` when it was made; nothing of it ran. Of a
#: `shell` line one entry has only the commands that ask, as `parts` when there are several,
#: and one with `ahead` is a later step that the agent asked for with `ask_ahead`.
#: `answer_held_asks` answers it.
class AsksWaiting(DaemonEvent):
    """What the person is asked at the end, once (TD-5593)."""

    type: Literal["asks_waiting"] = "asks_waiting"
    session_id: str
    asks: list[HeldAsk]


#: @always override, model_slugs
#: @guide The active tier, any pinned override, slugs, preset, hosts (TD-1720),
#: plan-mode lock (TD-4603; read-only since TD-5123), the picked `effort`, Fast (`fast`,
#: `fast_available`, `fast_note`; TD-5176) and Ultracode (`ultracode`,
#: `ultracode_available`; TD-5195). An older daemon omits `ultracode_available`, so a
#: window hides the switch; a logged or bridged `tier_state` with effort `ultracode`
#: reads as `max` with `ultracode` on. Native-engine sessions only. Additive `fallbacks`
#: maps a tier that moved to a backup endpoint this turn to the backup's 1-based
#: position in its list; `model_slugs` and `hosts` then name the backup (TD-5120), also
#: in one the daemon sends mid-turn for `set_plan`, `set_tier` or `set_preset`
#: (TD-5161).
class TierState(DaemonEvent):
    """Active model tier and configured slugs (TD-1006, TD-1720).

    Emitted when a session opens, when a ``set_tier`` override lands, and
    whenever the router changes tier between turns (lead-turns handoff,
    failure escalation). ``tier`` is what handles the next turn;
    ``override`` is the pinned override when the user picked one.
    ``preset`` and ``hosts`` are the identity the title bar paints;
    ``hosts`` is hostname:port from the URL the client will call, not
    a guess from the slug (TD-1718). ``plan`` is the brain lock
    (TD-4603). Additive — no PROTOCOL_VERSION bump.
    """

    type: Literal["tier_state"] = "tier_state"
    session_id: str
    tier: TierName
    override: TierName | None = None
    #: tier name → configured model slug, "brain"/"worker"/"validator".
    model_slugs: dict[str, str] = Field(default_factory=dict)
    #: Preset this session opened with. Omitted by older daemons.
    preset: str = ""
    #: TD-5235: a switch asked for while a turn was running. It applies when
    #: that turn completes. None when nothing is waiting. Additive.
    pending_preset: str | None = None
    #: tier name → hostname:port the provider client will call. Older daemons omit it.
    hosts: dict[str, str] = Field(default_factory=dict)
    #: Plan mode (TD-4603): when true, every completion is brain until cleared. Default
    #: false so older fixtures and emitters stay valid. Older daemons omit it: treat as
    #: off.
    plan: bool = False
    #: Active tier accepts image attachments (TD-4705): its ``vision`` line, or, with
    #: none, what its model was found to take (TD-5435). Default false. Older daemons
    #: omit it: treat as off.
    vision: bool = False
    #: TD-5435: what decided ``vision`` (see ``VisionSource``): the tier's own line
    #: (``config``), its server's model list (``host``), its name in ``vision_models``
    #: (``name``), or nothing: the list named it without a word (``none``), does not
    #: name it (``unlisted``), could not be read (``unreachable``), or its server has
    #: not been asked yet (``unchecked``). The composer words its refusal by it, and
    #: leaves an unchecked one to the daemon, which asks. Additive.
    vision_source: VisionSource = "none"
    #: Tiers this turn moved to a backup endpoint (TD-5120): tier name → 1-based
    #: position in its ``fallbacks`` list. ``model_slugs`` and ``hosts`` already name
    #: the backup for those tiers. Empty when every tier is on its own model; the next
    #: turn starts there again. Older daemons omit it: treat as none.
    fallbacks: dict[str, int] = Field(default_factory=dict)
    #: Reasoning effort the session sends (the model picker). Additive. Older daemons
    #: omit it: treat as ``medium``.
    effort: EffortLevel = "medium"
    #: Fast mode (TD-5176): on, offered by this preset, and one line of status
    #: ("Switching to fast, about 2 min", "Fast ended after 20 min idle"). Additive.
    #: Older daemons omit it: treat as off.
    fast: bool = False
    #: This model has a Fast mode. Omitted by older daemons — treat as no.
    fast_available: bool = False
    #: One line of Fast status ("Switching to fast", "Fast ended (idle 20 min)").
    fast_note: str = ""
    #: Ultracode (TD-5195): the workflow switch, and whether this daemon has it (an
    #: older one omits both, so a newer window hides the row). Additive. Older daemons
    #: omit it: treat as off.
    ultracode: bool = False
    #: This daemon has the Ultracode switch. Omitted by older daemons — hide the row.
    ultracode_available: bool = False

    @model_validator(mode="before")
    @classmethod
    def _legacy_ultracode(cls, data: Any) -> Any:
        """An older peer's effort ``ultracode`` is ``max`` with ``ultracode`` on."""
        # An older log line or peer says effort "ultracode": Max, switch on.
        if isinstance(data, dict) and data.get("effort") == LEGACY_ULTRACODE:
            data = {**data, "effort": "max", "ultracode": True}
        return data


class LoosenedSetting(BaseModel):
    """One setting a workspace config loosens, for the trust card (TD-5113)."""

    key: str
    value: str
    default: str


class ConfigTrust(BaseModel):
    """Whether the workspace's ``.tst/config.yaml`` is in force (TD-5113).

    ``pending``: it loosens something and the user has not decided on
    this hash; ``declined``: they kept the defaults. Both run on packaged
    defaults. ``trusted``: it applies.
    """

    state: Literal["pending", "trusted", "declined"]
    sha256: str
    loosened: list[LoosenedSetting]
    #: STATES1-08: the repository's ``worktree.setup`` command, which trusting
    #: runs at once in this chat's worktree and again in every new chat in
    #: the project. None: the file names none.
    setup_command: str | None = None


class FolderTrustFile(BaseModel):
    """One project file the folder trust card names (SECUX2-01).

    ``text`` is the file as the agent would read it, up to a cap
    (``truncated`` says the rest was left off), so the card shows what is
    being trusted rather than a path. ``changed`` marks a file trusted
    before whose content has changed since. Additive.
    """

    kind: Literal["instructions", "rules", "skills", "workers", "memory", "commands"]
    path: str
    #: The file's text as the agent would read it, up to a cap (audit of 0.5.8).
    #: Additive: older daemons send paths only.
    text: str = ""
    truncated: bool = False
    #: Trusted before, and new or changed since.
    changed: bool = False
    #: Hash of the file's bytes; sent back with Trust. Empty when the file is
    #: too long to show in full, and then Trust does not cover it.
    sha256: str = ""


class FolderTrustLocalFile(BaseModel):
    """One card file's own text, for this computer's window (TD-5401)."""

    path: str
    text: str
    #: (start, end) in ``text`` of each value shown here that the log redactor would
    #: mask: marked "shown only on this computer". ``end`` is one past the last
    #: character.
    marks: list[list[int]] = Field(default_factory=list)
    #: The hash of the bytes this text was made from: the window shows it
    #: only when it matches the card's ``sha256``, the bytes Trust covers.
    sha256: str = ""


class FolderTrust(BaseModel):
    """Whether this project's own instructions load (SECUX2-01).

    ``pending``: there are files the person has not trusted (all of them, or
    only kinds new since they trusted the folder); ``declined``: they chose
    not to load them. ``files`` is what the card asks about.
    """

    folder: str
    state: Literal["pending", "declined"]
    files: list[FolderTrustFile]
    #: Files past the card's limit, not listed and so not trusted by this card.
    more: int = 0
    #: Kinds already trusted here, which keep loading while new ones wait.
    trusted_kinds: list[str] = Field(default_factory=list)


class TrustedFolder(BaseModel):
    """One folder whose own instructions load, for Settings (SECUX2-01)."""

    folder: str
    kinds: list[str]


#: @always spend_usd, wall_clock_hours, max_iterations
#: @guide The resolved workspace boundary and caps, and where they came from. Additive
#: `config_trust` (TD-5113) is set when the workspace config loosens anything: `state`
#: (`pending`, `trusted` or `declined`), its `sha256`, and each loosened setting with
#: its default. Pending and declined run on packaged defaults.
class BoundaryUpdate(DaemonEvent):
    """The workspace boundary, emitted when a session opens (TD-706).

    The UI shows the wall (TD-1006); the daemon resolves it from
    ``.tst/config.yaml`` or defaults.
    """

    type: Literal["boundary_update"] = "boundary_update"
    session_id: str
    writable_paths: list[str]
    allowed_commands: list[str]
    network: str | list[str]
    spend_usd: float | None = Field(default=None, ge=0)
    wall_clock_hours: float | None = Field(default=None, ge=0)
    max_iterations: int | None = Field(default=None, ge=1)
    #: Config file path, "defaults", or "defaults — invalid config (…)". A path
    #: may be followed by why its approval rules are not in force (TD-5506).
    source: str
    #: True when this workspace's file sets caps.spend_usd, or a charter
    #: supplies the cap. False means the built-in pause, which the title
    #: bar does not present as the user's budget. Omitted by older daemons.
    spend_configured: bool = False
    #: Attachment caps (TD-1709), so the composer refuses oversize files against this
    #: workspace's real numbers instead of a hardcoded guess. Additive with a default: a
    #: client that ignores it behaves as it did. An older daemon does not send it.
    attachments: AttachmentLimits = Field(default_factory=AttachmentLimits)
    #: TD-5113: set when the workspace config loosens anything, so the window can ask
    #: before it applies. None when there is nothing to ask. Older daemons omit it.
    config_trust: ConfigTrust | None = None
    #: SECUX2-01: set while the project has instructions, rules, skills or
    #: workers that do not load because the folder is not trusted for them.
    folder_trust: FolderTrust | None = None


#: How a job ended (TD-5521). ``checked``: its last check passed and ran after the last
#: edit. ``unchecked``: nothing says so. ``needs_you``: something is left for the
#: person, listed in ``needs``.
TurnOutcome = Literal["checked", "unchecked", "needs_you"]


class TurnNeed(BaseModel):
    """One thing a finished turn leaves for the person to look at (TD-5521).

    ``blocked`` and ``open`` are items of the task list, ``check`` a check
    that still fails, and ``goal`` the goal the agent never wrote (TD-5524):
    each of the four makes it ``needs_you``. ``unsettled`` alone makes it
    ``unchecked``: a check that has not passed on the work as it is, because it
    failed and only another one passed after it, or gave no result (a pipe hid
    its exit code, or it was stopped). Once the review rounds are used up, a
    test, build, lint or type check that failed makes it ``needs_you`` by
    itself. ``left`` makes it ``unchecked`` at best: a
    step that is open only because a later list of the agent's left it out, or one from
    before the message that the message seems to name, when the agent has neither done it
    nor said that the goal is met, or the approved plan with no step on the list, or a
    file that a change which came back unrun was to write, when the turn made none. So does
    ``unclear``: the job ended without a clear answer to whether its goal is met, and
    ``text`` is what the reply named as not done, or ``reason`` why no answer came.
    ``short`` is a step that stayed done though by the agent's own answer it
    fell short. ``dropped`` is a step the agent took off the job in this turn. Neither
    changes the ending by being named. ``ask`` is what the chat held for the end
    (``asks_waiting``): the first of it, and how many more. It makes any turn ``needs_you``
    that did not fail and was not stopped. ``changed`` names the files that changed after the
    last check that passed, when nothing else says why the job is ``unchecked``.
    ``unclear`` and the approved plan may also come with a turn that has none.
    ``reason`` is the item's note, or what it asks the person for or waits for
    (TD-5607), or how the check or the step fell short.
    """

    kind: Literal[
        "goal",
        "blocked",
        "open",
        "check",
        "unsettled",
        "changed",
        "short",
        "left",
        "unclear",
        "dropped",
        "ask",
    ]
    text: str = Field(max_length=200)
    reason: str | None = Field(default=None, max_length=500)


#: What the card at the end of a turn says in its title (TD-5607): "Needs you", "Not
#: finished", "Waiting", "Done, not checked" and "Done".
CardState = Literal["needs_you", "not_finished", "waiting", "unchecked", "done"]


#: @always line, more
class TurnCard(BaseModel):
    """The card that ends a turn, made by the engine alone (TD-5607).

    Every place that tells the person how a turn ended shows this, and none has words of
    its own: ``state`` is the title and ``line`` the one plain sentence below it, null when
    the title says all. ``needs_you`` asks them something and ``waiting`` says what comes
    without them, both in the agent's words. ``more`` counts what else is asked of them.
    ``wakes``: the app goes on by itself once that has come (TD-5602), and rings then, not
    now. A ``waiting`` without it has a button for them to say that it has.
    """

    state: CardState
    line: str | None = None
    #: How many more things there are of the kind ("2 more things").
    more: int = Field(default=0, ge=0)
    wakes: bool = False


#: @always raw, model, host, credential
class TurnFailure(BaseModel):
    """What went wrong at the model's provider, for the window's card (TD-5530).

    ``detail`` is the sentence for it and ``raw`` the provider's own reply,
    cut short, when it had one. ``credential`` is the stored key the call
    uses, empty when it sends none, so the window can take a new one. The
    model never reads any of this.

    ``credential`` and ``host`` are empty for a chat on another computer.
    """

    detail: str
    raw: str = ""
    model: str = ""
    host: str = ""
    credential: str = ""


#: @always failed, error_code
#: @guide A finished turn: tokens, cost, tier, duration, and any failure code. A turn a
#: restart cut goes on (`turn_resumed`, TD-5587); one that cannot is sealed once at revive
#: with `failed`, zeros and `error_code: interrupted_by_restart` (TD-5018). A turn whose
#: loop raised ends once with `failed` and `error_code: loop_crashed`, before the
#: `failed` state (TD-5507). A turn that was a job (it wrote a file, worked from a
#: list, or was judged by a done-check) says how it ended in
#: `outcome` (TD-5521): `checked` (its last check passed after the last edit, and none
#: that failed is left), `unchecked` (no check says so), or `needs_you`, with `needs`
#: listing the blocked and open items and the checks that still fail (nothing passed
#: after them), or the goal the agent never wrote (TD-5524), each `{kind, text,
#: reason}`. With `unchecked`, `needs` names each check that has not passed on the work
#: as it is, because it failed and only another one passed after it, or gave no result:
#: a pipe hid its exit code, it was stopped, or it was not found (`kind: unsettled`;
#: beside a blocked or open item it is listed under `needs_you`, and once the review
#: rounds are used up a test, build, lint or type check that failed makes it `needs_you`
#: by itself). When files changed after the last check that passed and nothing else says
#: why, one entry names them (`kind: changed`). A check the last ending named is listed
#: again when this job goes on with it: the message says no job by itself or names the
#: check, the job changes a file the earlier one changed, works on a step of its list,
#: or runs the check. Otherwise it is in `before`, once, and changes no outcome. A step
#: from before the message is read by the same rule: it is the job's own when "continue"
#: or its list takes it up, `left` when the message seems to name it, it is still to do,
#: and the agent, told of it, has not said that the goal is met, and otherwise in
#: `before` (`open` or `blocked`), once, until a "continue". An older approved plan
#: (`left`) and what an earlier job left without a clear end (`unclear`) are in `before`
#: as well, until they are done. `before` may come with a turn that was no job.
#: `not_run` is the line for calls that never ran because no goal was written ("Not run:
#: npm run deploy", TD-5524), also on a turn that was no job, and null otherwise. `kind:
#: short` names a step that stayed done though by the agent's own answer it fell short,
#: with what fell short; it stands beside `unchecked` or `needs_you` and changes
#: neither. `dropped`, a step the agent took off this job, with its reason, changes no
#: outcome either, and comes with any or with none. Two more allow `unchecked` at best:
#: `left`, a step that is open only because a later list left it out, or an approved
#: plan with no step on the list, and `unclear`, when nothing clear was said about the
#: goal, with what the reply named as not done in `text`, or with why no answer came in
#: `reason` when a review of the finished list got none. A turn that was no job, a
#: stopped one, plan mode and older daemons send no outcome; charter runs and Grok turns
#: that change files send outcomes and cards too (TD-5604). A
#: scheduled run whose model stops twice with items open ends this way instead of
#: pausing. `card` (TD-5607) is what a person is shown of all this: one title (`state`),
#: at most one plain sentence (`line`) and how many `more` things there are, `{state,
#: line, more}`. A client shows it and makes nothing of its own from `outcome`, `needs`
#: and `before`; it is null for a turn that has no card, and not there from an older
#: engine. `failure` (TD-5530) says what went wrong when a model call failed: `detail`
#: the sentence for it, `raw` the start of the provider's own reply, `model`, `host`,
#: and `credential`, the stored key the call used. A key store that is locked ends the
#: turn with `keychain_locked`, a model the managed policy does not allow with
#: `managed_by_policy`, and only a key that is not there with `missing_api_key`; a turn
#: on the Grok engine that could not start or was cut off has a `failure` too (TD-5536).
#: None of it is assistant text and the model is never sent it; before TD-5530 the
#: sentence was an `assistant_delta` starting "I encountered an error: " and part of the
#: conversation. A machine peer gets `host` and `credential` empty. With a `card` come
#: (TD-5601) `result`, up to three files that hold what the job made, the one to open
#: first at the front; `changed_count`, how many files the turn changed, commands
#: included, null when nobody can tell; `changed`, the first fifty of them (`path`,
#: `change`); and `turn_id`, the message this ends, for `show_turn_changes`. A turn that
#: "Good enough, stop here" ended has them too, beside `error_code` `stopped`.
class TurnComplete(DaemonEvent):
    """Summary of a completed turn.

    ``tokens``, ``cost`` and ``duration`` cover the whole turn — every
    provider call it made, tool round-trips included — not just the call
    that produced the final response (TD-1806).

    ``failed`` marks a turn that ended on a provider/keychain error rather
    than a model response; ``error_code`` carries the typed cause (e.g.
    ``auth_failed``, ``rate_limited``, ``missing_api_key``) so clients can
    show tailored copy (TD-1008). A reply with no answer fails the turn
    too: ``output_cap_thinking`` when it spent the whole output cap
    thinking, after one retry with a larger cap where there was room
    (TD-5233), and ``empty_completion`` when it ended without writing
    anything and did not stop at the cap.

    ``outcome`` says how a job ended (TD-5521), and ``needs`` what it leaves
    for the person: what ``needs_you`` waits for, or the failed checks that
    make it ``unchecked``. ``before`` is what an earlier job left and what
    says nothing of this one: checks, steps, an approved plan, an end that was
    not clear. A check and a step are named there once. None of it changes the
    outcome, and it may come with a turn that has none. ``outcome`` is ``None``
    for a turn that
    was no job (a question answered), one that failed on an error or was
    stopped, plan mode and older daemons; charter runs and Grok turns that
    change files send outcomes and cards too (TD-5604).

    ``card`` is the title and the sentence the person is shown for all of that
    (TD-5607), ``None`` when there is nothing to say.

    ``not_loaded`` names the project files the turn started without, because
    the folder's trust card was unanswered or declined (TD-5529): "AGENTS.md
    and 2 more". ``None`` when it had them all.

    ``not_run`` says what the turn left unrun because no goal was written
    (TD-5524): "Not run: npm run deploy". ``None`` when nothing was left so.

    ``failure`` says more about a call to a model that failed (TD-5530).
    Before it existed the same sentence was logged as an
    ``assistant_delta`` starting "I encountered an error: ".

    ``result`` is what a person opens to see what the job made (TD-5601): paths as on
    ``todo_loop``, the first one first. ``changed`` names the files this chat's calls
    changed since the message, commands included, the first fifty; ``changed_count`` counts
    them all, and is ``None`` when nobody can tell: the undo is off, or a look at the folder
    takes too long. ``turn_id`` is the message's, for ``show_turn_changes``. All four come
    only with a card.
    """

    type: Literal["turn_complete"] = "turn_complete"
    session_id: str
    tokens: int = Field(ge=0)
    cost: float = Field(ge=0)
    tier: Literal["brain", "worker", "validator"]
    duration: float = Field(ge=0)
    #: TD-1008: a failed turn (provider/keychain error) is machine-visible so
    #: notifications can key tailored copy off the typed cause.
    failed: bool = False
    error_code: str | None = None
    #: Null for a turn that was no job, and absent from an older daemon.
    outcome: TurnOutcome | None = None
    needs: list[TurnNeed] = Field(default_factory=list)
    #: What an earlier job left and what says nothing of this one: checks, steps, a
    #: plan, an unclear end. It may come with a turn that has no outcome.
    before: list[TurnNeed] = Field(default_factory=list)
    #: What the person is shown of the ending (TD-5607). Null for a turn without a card,
    #: and absent from an older engine.
    card: TurnCard | None = None
    #: The project files this turn started without (TD-5529): "AGENTS.md and 2 more".
    not_loaded: str | None = None
    #: What never ran because no goal was written (TD-5524): "Not run: npm run deploy".
    not_run: str | None = None
    #: TD-5530: what went wrong, when a model call failed. Absent on any other end, and
    #: from a daemon before it, which wrote the sentence as a reply.
    failure: TurnFailure | None = None
    #: How many things the chat held for the end and the person has yet to answer
    #: (TD-5593); the newest ``asks_waiting`` has them. 0 from a daemon before it.
    asks_waiting: int = 0
    #: The files that hold the job's result, the one to open first at the front (TD-5601).
    result: list[str] = Field(default_factory=list, max_length=3)
    #: The files the turn changed, by path: the first fifty of ``changed_count``.
    changed: list[ChangedFile] = Field(default_factory=list, max_length=50)
    #: Null when nobody can tell how many, and from an older daemon.
    changed_count: int | None = None
    #: The message that this ends, on a turn with a ``result`` or a ``changed_count``.
    turn_id: str | None = None
    #: The undo's point at the end of the turn; for the daemon alone.
    undo_point: int | None = None


#: @guide The failed last turn runs again (TD-5530, `retry_turn`). It starts a turn as
#: `user_turn` does, with no new message: `turn_id` is the `user_turn` it runs again,
#: and a `turn_complete` ends it.
class TurnRetried(DaemonEvent):
    """The failed last turn runs again (TD-5530, ``retry_turn``).

    It starts a turn as ``user_turn`` does, without a new message: ``turn_id``
    is the ``user_turn`` it runs again. A ``turn_complete`` ends it.
    """

    type: Literal["turn_retried"] = "turn_retried"
    session_id: str
    turn_id: str


#: @guide TST Desk stopped in the middle of this turn and goes on with it (TD-5587): the same
#: `turn_id`, no new message, and the turn is still open. What the chat showed of an answer that
#: was lost is withdrawn before it (`assistant_retract`, reason `restart`), and a call that was
#: cut has its `tool_result` (`cut_by_restart`: it may have partly run; `not_begun`: it never
#: ran). A card, a question or a plan that was open is asked again under the same
#: `tool_call_id`. A client shows one line with Stop.
class TurnResumed(DaemonEvent):
    """An open turn goes on after TST Desk was restarted (TD-5587).

    ``turn_id`` is the ``user_turn`` it goes on with. Nothing ended: the turn's own
    ``turn_complete`` is still to come.
    """

    type: Literal["turn_resumed"] = "turn_resumed"
    session_id: str
    turn_id: str


class ProviderWait(BaseModel):
    """A turn that waits for its model server and goes on by itself.

    ``failure`` is the server's last failure in a sentence. ``since`` is when
    the wait began, ``next_try`` when the server is asked again, and ``tries``
    how often it failed the turn, or a helper the turn waits for, since it
    last gave a whole reply. 1 comes once per outage: that one is the alert.
    """

    #: The server's last failure, in a sentence.
    failure: str
    #: When the wait began (ISO 8601).
    since: datetime
    #: When the server is asked again (ISO 8601).
    next_try: datetime
    #: How often it failed the turn, or a helper it waits for, since it last gave a
    #: whole reply. 1 comes once per outage: that one is the alert.
    tries: int = Field(ge=1)


#: @guide A call to the model failed and is tried again after a wait (TD-5530):
#: `attempt` is the try that comes next, `of` how many there are in all
#: (`provider_retry.max_retries` plus the first), `code` the failure's error code.
#: `waiting` is set once those tries are spent and the turn waits for its model server:
#: `failure` (the sentence for it), `since` (when the outage began), `next_try` and
#: `tries` (how often it failed the chat so far, this wait included: the turn and the
#: helpers it waits for count together, so 1 comes once per outage, and that one sends
#: the alert). `attempt` and `of` are then both the number of the next try. It is null
#: for the short wait inside one call. The wait is over with the next model output, a
#: `turn_complete`, or another `provider_retry`. The window shows it as a card in the
#: failure card's place, "Waiting for the model server", with Try now (`retry_turn`) and
#: Stop (`stop_turn`).
class ProviderRetry(DaemonEvent):
    """A call to the model failed and is tried again after a wait (TD-5530).

    ``attempt`` is the try that comes next, 2 for the first repeat, and
    ``of`` how many there are in all (``provider_retry.max_retries`` plus the
    first). ``code`` is the failure's error code.

    ``waiting`` is set once those tries are spent and the turn waits for the
    server: ``attempt`` and ``of`` are then both the number of the next try.
    Additive: None is the short wait inside one call, and an older engine.
    """

    type: Literal["provider_retry"] = "provider_retry"
    session_id: str
    attempt: int = Field(ge=1)
    of: int = Field(ge=1)
    code: str
    #: Those tries are spent and the turn waits for the server; ``attempt`` and ``of``
    #: are then both the number of the next try. Null/absent: the short wait inside one
    #: call, and an older engine.
    waiting: ProviderWait | None = None


#: @guide Older turns were compacted to fit the context window. Never silent. Additive
#: `trigger` (`auto` | `manual` | `from_here`) and `guidance` say who asked and what to
#: keep (TD-5109). The trigger `inflight_trim` is not compaction: the loop trimmed the
#: middles of this turn's tool results and no message left, so `dropped_messages` counts
#: the results trimmed. The window shows it as a quieter "Trim" row that leads with the
#: results trimmed and the tokens freed (TD-5150). The trigger `clear_stale` is not
#: compaction either: before any turn is compacted, tool results from earlier turns were
#: replaced with a one-line placeholder naming the tool, its target and the size that
#: went (`clear_tool_results` in config.yaml), and no message left, so
#: `dropped_messages` counts the results cleared. The window shows it as the same quiet
#: "Trim" row, previewed "Cleared earlier tool results" (TD-5115). The trigger
#: `size_refusal` is the shrink after the model's host refused the request as too big
#: (HTTP 413, or a 400 naming its window): every image but the newest two and those the
#: model has not answered yet was made smaller in one step, when that was not enough
#: those as well, and then the oldest left the prompt (never the newest two; TD-5480,
#: TD-5556), and/or the session lowered the window it budgets for, and the request was
#: sent again, at most twice in a row; a call that goes through gives a later refusal
#: its own two tries (TD-5465). `dropped_messages` counts the images removed (0 when
#: images were only made smaller or only the window was lowered), and additive
#: `images_shrunk` those made smaller and still sent (TD-5556). The window shows the
#: same quiet row, titled with the images removed, else with the images made smaller,
#: and previewed "The model refused the request as too big" (TD-5456). The trigger
#: `fold` is a long turn's older steps folded into one note with the task list, the
#: latest steps kept word for word (`compaction.fold_at_tokens`); `dropped_messages`
#: counts the messages folded away. The window shows the same quiet row, titled with the
#: messages folded and the tokens freed and previewed "Folded this turn's older steps"
#: (TD-5460). Additive `fallback`: why the summary model wrote no summary, so that the
#: last good one stayed whole with the newest messages under it, shortened; the window
#: titles the row "Summary failed, messages shortened". Null when the summary was
#: written or when `compaction.summary` is `extractive` (TD-5519). Whether recent files
#: came back under the summary does not change the event (TD-5128).
class ContextCompacted(DaemonEvent):
    """Emitted when older conversation turns are compacted to stay inside
    the tier's context window (TD-405). Never silent: the timeline shows
    exactly what compaction did.

    ``trigger: "inflight_trim"`` (TD-5150) is not compaction: the loop
    shortened the middles of this turn's tool results (TD-5010) and no
    message left the conversation.  ``dropped_messages`` then counts the
    tool results trimmed, and ``kept_messages`` is every message.  The
    window shows it as a quieter "Trimmed tool output" row.

    ``trigger: "clear_stale"`` (TD-5115) is not compaction either: tool
    results from earlier turns were replaced with a one-line placeholder
    before any turn had to be compacted.  ``dropped_messages`` counts the
    results cleared and ``kept_messages`` is every message.  The window
    shows it as the same quiet row, "Cleared earlier tool results".
    ``trigger: "size_refusal"`` (TD-5456): the model's host refused the
    request as too big, so the loop shrank it before sending it again.
    ``dropped_messages`` counts the images removed and ``images_shrunk``
    those made smaller (TD-5556; both 0 when only the window was
    lowered), ``kept_messages`` is every message, and the tokens are the
    text estimate before and after.
    ``trigger: "fold"`` (TD-5460): a long turn passed its fold point, so
    its older steps became one note with the task list and the latest
    steps stayed word for word.  ``dropped_messages`` counts the messages
    folded away and ``kept_messages`` is every message left."""

    type: Literal["context_compacted"] = "context_compacted"
    session_id: str
    dropped_messages: int = Field(ge=0)
    kept_messages: int = Field(ge=0)
    tokens_before: int = Field(ge=0)
    tokens_after: int = Field(ge=0)
    #: What asked for it (TD-5109): the budget (``auto``), ``/compact`` or the gauge
    #: (``manual``), or "Summarize from here" (``from_here``). Older daemons omit it,
    #: meaning ``auto``. ``inflight_trim`` is not compaction: the loop trimmed this
    #: turn's tool results, no message left, and ``dropped_messages`` counts the results
    #: trimmed (TD-5150). ``clear_stale`` is not compaction either: tool results from
    #: earlier turns became one-line placeholders, no message left, and
    #: ``dropped_messages`` counts the results cleared (TD-5115). ``size_refusal``: the
    #: model's host refused the request as too big, so the loop shrank it and sent it
    #: again; ``dropped_messages`` counts the images removed and ``images_shrunk`` those
    #: made smaller, both 0 when only the window was lowered (TD-5456, TD-5556).
    #: ``fold``: a long turn passed its fold point, so its older steps became one note
    #: with the task list; ``dropped_messages`` counts the messages folded away
    #: (TD-5460).
    trigger: Literal[
        "auto", "manual", "from_here", "inflight_trim", "clear_stale", "size_refusal", "fold"
    ] = "auto"
    guidance: str | None = None
    #: Why no new summary was written (TD-5519): the summary model failed, so the last
    #: good summary stayed whole and the newest folded messages went under it,
    #: shortened. None when the summary was written, or when the person chose the plain
    #: extract. An older daemon leaves it out.
    fallback: str | None = None
    #: Images made smaller and still sent (TD-5556), with ``size_refusal``. An older
    #: daemon leaves it out.
    images_shrunk: int = Field(default=0, ge=0)


#: @guide The next request's estimated tokens against the tier's window and its
#: compaction point, for the title-bar gauge. Sent before each model call and after a
#: compaction (TD-5109). Additive `model` names the model the figures are for, and
#: `fallback` its 1-based position in the tier's `fallbacks` (0 for the tier's own
#: model): on a backup the window and the calibrated estimate are the backup's
#: (TD-5120).
class ContextUsage(DaemonEvent):
    """The prompt the next model call sends, against the tier's window
    (TD-5109).  ``used_tokens`` is the daemon's calibrated estimate
    (TD-5013), tool definitions included.  ``compact_at`` is where
    compaction triggers.  ``tier`` is the role (brain, worker,
    validator), as ``TierState`` names it.  Sent before each model call
    and after a compaction."""

    type: Literal["context_usage"] = "context_usage"
    session_id: str
    tier: str
    used_tokens: int = Field(ge=0)
    context_window: int = Field(gt=0)
    compact_at: int = Field(ge=0)
    #: The model the figures are for (TD-5120, additive). On a backup
    #: endpoint the window and the estimate are the backup's, and
    #: ``fallback`` is its 1-based position in the tier's list; 0 is the
    #: tier's own model. ``None`` from an older daemon.
    model: str | None = None
    #: 1-based position of the backup endpoint in use, 0 (or absent) for the tier's own
    #: model (TD-5120).
    fallback: int = Field(default=0, ge=0)


#: A task list item's state (TD-5122). ``blocked``: the model can't do it, and ``note``
#: says why (TD-5459). ``dropped``: the job goes without it, and ``note`` says why.
TaskStatus = Literal["pending", "in_progress", "done", "blocked", "dropped"]


#: @always status
class TaskListItem(BaseModel):
    """One item on the native loop's task list (TD-5122).

    ``check`` names the real check for the item (TD-5459): the tests, the
    launch, the screenshots or the run that shows it works. ``note`` says
    what was done or found; for a ``blocked`` or ``dropped`` item it is the reason.
    Both are ``None`` from a model or an older daemon that sent neither. ``by_app``
    marks an item the app added from the comparison with the goal, and ``kept_open`` one
    that the app opened again after the model had ticked it off, or kept when a later list
    left it out; both until the model sends the item in a list of its own. Of a
    ``blocked`` item ``ask`` says what the person must decide, give or do, and
    ``waits_for`` what else it waits for, each as a sentence to them (TD-5607).
    """

    content: str = Field(min_length=1, max_length=200)
    status: TaskStatus = "pending"
    #: The real check for the item (TD-5459). Absent or null from an older daemon.
    check: str | None = Field(default=None, max_length=300)
    #: What was done or found; the reason for a blocked (TD-5459) or a dropped item.
    note: str | None = Field(default=None, max_length=500)
    #: The app added the item, not the model. Absent from an older daemon.
    by_app: bool = False
    #: The app opened the item again after the model had ticked it off, or kept it when
    #: a later list left it out. Absent from an older daemon.
    kept_open: bool = False
    #: What the person must decide, give or do for a blocked item (TD-5607), as a sentence
    #: to them. Absent or null from an older daemon.
    ask: str | None = Field(default=None, max_length=300)
    #: What else a blocked item waits for, as a sentence to the person. Absent or null from
    #: an older daemon.
    waits_for: str | None = Field(default=None, max_length=300)


class WorkGoal(BaseModel):
    """The goal the model wrote for its work (TD-5466), heading its task list.

    ``request`` is the user's request in the model's words, ``quality`` what
    top quality means for this task, and ``check`` how it will be checked.
    When the model writes none, ``request`` is the user's own words (TD-5524).
    """

    #: The user's request, in the agent's words, or in the user's own when the app wrote
    #: it (TD-5524).
    request: str = Field(min_length=1, max_length=600)
    #: What top quality means for this task.
    quality: str = Field(min_length=1, max_length=600)
    #: How the work will be checked.
    check: str = Field(min_length=1, max_length=600)


class LiftedRule(BaseModel):
    """A rule that holds no longer (TD-5597), so that an older message does not make one of
    it again.

    ``now`` is how the user worded it anew in the Plan pane, and None when it was taken back.
    ``by_agent``: the agent lifted it, on the user's word in the chat.
    """

    text: str
    #: The number of the chat's last event before that: words written later count.
    at: int = Field(default=0, ge=0)
    now: str | None = None
    by_agent: bool = False


#: @always items
#: @guide The session's whole task list after the native loop's `task_list` tool changed
#: it: items, each with `content`, a `status` of `pending`, `in_progress`, `done`,
#: `blocked` or `dropped`, an optional `check` (the real check for the item) and `note`
#: (what was done or found; the reason for a blocked or dropped item) (TD-5122,
#: TD-5459), `ask` or `waits_for` on a blocked one (a sentence to the person: what they
#: must decide, give or do, or what else it waits for; TD-5607), and, until the model sends
#: the item in a list of its own, `by_app` on one
#: the app added from the comparison with the goal and `kept_open` on one the app opened
#: again after the model had ticked it off, or kept when a later list left it out,
#: headed by an optional `goal` (`request`, `quality`, `check`: the user's request in
#: the model's words, or in the user's own when the app wrote the goal, TD-5524; what
#: top quality means; how it will be checked; TD-5466). The newest one is the list; an
#: empty list clears it. A list the model sends without a step that is still open keeps
#: that step, and the call's result says so: a step leaves only as `done` or `dropped`.
#: A goal the app wrote can come with an empty list. The Plan pane and the task strip
#: above the composer (what the phone shows) read it. Logged again as soon as the log
#: window rotates the last one out, and on attach if it is missing, so a restart and a
#: late window always find it. Additive `rules`: what the user said once and holds for
#: the whole chat, each in their own words and never shortened (TD-5597). The agent
#: files them with `task_list` and every request ends with them; a new job keeps them.
#: `lifted`: those that hold no longer, with `now` when the user worded one anew
#: (`edit_rule`) and `by_agent` when the agent lifted it. Both absent when there are none.
class TaskList(DaemonEvent):
    """The session's whole task list, after a ``task_list`` call (TD-5122).

    The native loop's counterpart of ``grok_plan``. Each event carries the
    full list, so the newest one is the truth; an empty list clears it.
    ``goal`` is the goal that heads it (TD-5466), ``None`` before one is
    written and from an older daemon. One the app wrote (TD-5524) can come
    with an empty list. ``rules`` stand beside both: they hold for the chat, not
    for one job (TD-5597).
    """

    type: Literal["task_list"] = "task_list"
    session_id: str
    items: list[TaskListItem] = Field(default_factory=list, max_length=50)
    #: TD-5466. Absent or null before a goal is written, and from an older daemon.
    goal: WorkGoal | None = None
    #: TD-5597: what the user said once and holds for the whole chat, in their words.
    #: Absent or null when there is none, and from an older daemon.
    rules: list[str] | None = None
    #: Those that hold no longer. Absent or null when there are none.
    lifted: list[LiftedRule] | None = None


#: What the todo loop did (TD-5459): asked for a list, sent the model back to an open
#: item, started or finished a review round, asked the setup's stronger model about a
#: stuck job, or paused (no longer, TD-5580). ``older_asked``: it asked whether the message
#: wants the work still open from before. ``compared``: the end of a turn without a list is compared
#: with the request. ``promise_asked``: it asked about words that stood for work: a
#: promise, or a call that never ran. The chat shows none of the three, nor the line
#: that answers them (app-ask.ts).
TodoLoopKind = Literal[
    "list_asked",
    "sent_back",
    "review_started",
    "review_clean",
    "review_failed",
    "review_unchecked",
    "review_limit",
    "older_asked",
    "compared",
    "promise_asked",
    "advice_asked",
    "advice_given",
    "advice_failed",
    "paused",
    "goal_set",
    "goal_changed",
]


#: @always round, open_items, next_item
#: @guide The todo loop acted on the model's task list (TD-5459). `kind`: `list_asked`
#: (work began with no list, so the model was asked for one), `sent_back` (the model
#: ended the turn with `open_items` still pending or in progress and was sent back to
#: `next_item`, or was asked by name about the steps the app keeps open, or that were
#: blocked before the user wrote), `review_started` (every item was done or blocked, so
#: review round `round` began), `review_clean` (that round changed nothing and its last
#: check passed, so the turn ends), `review_failed` (it changed nothing and a check,
#: named in `check`, failed with nothing passed after it), `review_unchecked` (no check
#: gave a clear result in it: none ran to its end, its exit code was another command's,
#: or the one named in `check` has not passed although another did), `review_limit`
#: (round `round` was the last `loop.review_rounds` allows, and it changed the work or
#: left `open_items`; a command line that ran in an earlier round is no change), each of
#: these four naming the items left blocked in `blocked_items` (TD-5520), all five with
#: how many rounds there can be in `round_limit` (TD-5522), `older_asked` (the turn only
#: answered while `open_items` were still open from before its message, or an approved
#: plan was, or a job had left something without a clear end, so the model was asked
#: whether the message wants that work; `about` marks what the question named, and the
#: same is not asked about twice, unless a message names a step of it; a client shows
#: neither the question nor the "Not asked for" that answers it, which an
#: `assistant_retract` withdraws), `compared` (the turn worked without a list of its
#: own, so its end is compared with the request without a review round; a client shows
#: no line for it), `promise_asked` (the turn changed nothing and its reply ends with
#: what the agent will do next, so the model was asked once to do it now, if the message
#: asks for it, or it ends in words while a call had come back unrun for want of a goal;
#: a client shows neither the question nor the "Nothing to do now" that answers it),
#: `advice_asked` (the job is still not right before its last review round, when the
#: model gives up earlier while a check fails, or when it ended twice with items open, so
#: the app asked the setup's stronger model, named in `model`, once a turn),
#: `advice_given` (its answer is in `advice` and goes to the working model with the next
#: round or the open item), `advice_failed` (it gave none), `paused` (only in
#: chats from before TD-5580: the model ended twice with items open and no tool call in
#: between, and the turn waited for Resume; it ends now, and its ending names the items),
#: `goal_set` or `goal_changed` (the model wrote or changed the goal heading its list,
#: carried in `goal`, so a goal never changes unseen; TD-5466). On `goal_set`, `by_app`
#: is true when the model wrote none and the app wrote it from the user's own message
#: (TD-5524). `asks_goal` is true once a note of the turn has asked for the line that
#: says how the goal stands: a report and `tst run` leave that line out of the replies
#: after it. `result` (TD-5601), only on the first `review_started` and once a job,
#: names up to three files that hold the job's first version: "A first version is ready:
#: index.html. It is still being checked." A path is as the project has it, a full one for a
#: file outside the project; empty when the job made no file. The window shows each as one
#: line on the reply. Not emitted for plan mode or delegate children.
class TodoLoop(DaemonEvent):
    """The todo loop acted on the model's task list (TD-5459).

    ``list_asked``: work began with no list, so the model was asked for
    one. ``sent_back``: the model ended the turn with items open and was
    sent back to ``next_item``, or it was asked by name about those that the app
    keeps open, or that were blocked before the user wrote. ``review_started``: every item was done
    or blocked, so review round ``round`` began. ``review_clean``: that
    round changed nothing and its last check passed, so the turn ends.
    ``review_failed`` (TD-5520): it changed nothing and ``check`` failed, with
    nothing passed after it. ``review_unchecked``: no check gave a clear result
    in it, or ``check`` has not passed, though another did.
    Each end names the items left ``blocked_items``. ``review_limit`` (TD-5485):
    round ``round`` was the last ``loop.review_rounds`` allows, so the turn
    ends although it changed the work, or although ``open_items`` are left
    and the model stopped twice (TD-5521). ``paused``, only in chats from before
    TD-5580: the model ended twice in a row with items open and nothing done in
    between, and the turn waited for the user. ``older_asked``: the turn only answered, and the
    model was asked whether the message wants the ``open_items`` still open from
    before it, or the approved plan; a client shows neither that nor the "Not asked
    for" that answers it, which an ``assistant_retract`` withdraws.
    ``compared``: the turn worked without a list of its own, so no review round comes, and
    its end is compared with the request by one question; no client shows a row for it.
    ``promise_asked``: the turn had words for work, and the model was asked about that. It
    changed nothing and only said what comes next, or a call of it had come back unrun for
    want of a goal; no client shows a row for that either.
    ``advice_asked``: the last review round comes and the job is still not right (a
    check fails, an item is blocked, something is missing for the second time), the model
    gives up earlier while a check fails, or it ended twice with items open, so
    the app asked the stronger ``model``, once a turn; ``advice_given`` holds its
    ``advice``, which goes to the working model with the next round or the open item, and
    ``advice_failed`` says it gave none.
    ``goal_set`` and ``goal_changed`` (TD-5466):
    the model wrote its goal, or changed it, and ``goal`` is the new one,
    so a goal never drifts out of the user's sight. ``by_app`` (TD-5524,
    additive) on a ``goal_set``: the model wrote none, so the app did, from
    the user's own message.

    ``round_limit`` (TD-5522) is how many review rounds this turn may run, so
    a window can say "round 1 of up to 5"; 0 when nothing counts them. ``about``, on
    ``older_asked``, marks the work that question named: the same is not asked about twice.
    ``asks_goal`` (additive): a note of this turn asked for the line that says how the goal
    stands, so from here on that line is for the app.

    ``result`` (TD-5601, additive), only on the first ``review_started``, which is round 2 when
    round 1 went after what was missing (``sent_back``): the files that hold the job's first
    version, so a person can open it while it is still being checked. A job says so once, also
    when a later message or a restart goes on with it: whoever sends an alert for it needs no
    memory of its own.
    """

    type: Literal["todo_loop"] = "todo_loop"
    session_id: str
    kind: TodoLoopKind
    round: int = Field(default=0, ge=0)
    #: How many review rounds the turn may run (TD-5522); 0 when uncounted.
    round_limit: int = Field(default=0, ge=0)
    open_items: int = Field(default=0, ge=0)
    next_item: str | None = Field(default=None, max_length=200)
    #: The new goal, on ``goal_set`` and ``goal_changed`` (TD-5466).
    goal: WorkGoal | None = None
    #: On ``goal_set``: the agent wrote no goal, so the app wrote it from the user's own
    #: message (TD-5524).
    by_app: bool = False
    #: The items left blocked, on the events that end a review (TD-5520).
    blocked_items: list[str] = Field(default_factory=list, max_length=50)
    #: The check that still fails, on ``review_failed``, or that has not passed, on
    #: ``review_unchecked`` (TD-5520).
    check: str | None = Field(default=None, max_length=200)
    #: On ``older_asked``: a mark of the work it named, for the daemon alone.
    about: str | None = None
    #: A note of this turn asked for the goal line. Absent from an older daemon.
    asks_goal: bool = False
    #: The stronger model, on the three advice kinds.
    model: str | None = None
    #: What it answered, on ``advice_given``.
    advice: str | None = None
    #: On the first ``review_started``, once a job: the files of its first version, as the
    #: project has them (TD-5601). Empty when there is none, and from an older daemon.
    result: list[str] = Field(default_factory=list, max_length=3)


GoalAnswer = Literal["closer", "not_closer", "not_sure", "needs_user", "unanswered"]


#: @always reason, item, kept, undone, undo_note
#: @guide The model answered whether its work brought the project closer to its goal
#: (TD-5466). `scope` is `step` (after a step that changed the work: a write, an edit, a
#: delegate, or a shell command the read-only list does not cover), `item` (after it
#: marked items done, named in `item`) or `goal` (the whole work, before the turn ends).
#: `answer` is `closer` (for an item: it does its own part of the goal; for the goal: it
#: is met), `not_closer`, `not_sure`, `needs_user` (only for the goal: the rest cannot
#: be done without the person; with `waits` it comes without them, TD-5607), or
#: `unanswered` (asked again twice with no answer).
#: `reason` is the model's why; for the goal it is what is missing, or what a reply that
#: called the goal met named as not done. `left`, for the goal, is what the chat's jobs
#: have left missing without a clear end, until a question that named it is answered
#: with "Goal: met". An item that is `not_closer` or `not_sure` is reopened, or, with
#: `kept`, left as done because no change was seen since it was last reopened; one
#: answer about several items logs one event for those reopened and one for those left.
#: A `not_sure` step waits for its check, or, with `kept`, is left as it is because no
#: change was seen since the last not sure. A `not_closer` step is undone unless `kept`:
#: what its calls changed, commands too, goes back from the chat's undo (TD-5478,
#: TD-5585). `undone` lists the files put back, `undo_note` says why nothing was, or
#: what was not (a file that something else changed too, or what commands changed in a
#: folder too large to look through). The window shows each as one line on the reply.
#: Only under `loop.enforcement: enforce`.
class GoalCheck(DaemonEvent):
    """The model answered whether its work brought the project closer to its goal (TD-5466).

    ``scope``: ``step`` after a step that changed the work, ``item`` after
    it marked an item done, ``goal`` for the whole work before the turn ends:
    ``closer`` says that the goal is met, ``not_closer`` that ``reason`` is missing
    and on the list now, ``needs_user`` that ``reason`` cannot be done without the
    user, and ``not_sure`` that the reply called the goal met and named ``reason``
    as not done. ``answer`` is ``closer`` (for an item: it does its own
    part of the goal), ``not_closer``, ``not_sure``, or ``unanswered`` when
    the model did not answer after being asked again. ``reason`` is the
    model's why. ``left``, for a goal: what the chat's jobs have left missing without a
    clear end, "" when none said what, None when nothing is. An item that is not
    ``closer`` is reopened, unless ``kept``:
    no change was seen since it was last reopened, so it stays done and the
    comparison with the goal settles it. A ``not_closer`` step is undone from
    the chat's undo (TD-5478, TD-5585), unless ``kept`` (the model said
    why it stays): ``undone`` lists the files put back, and ``undo_note``
    says why nothing was undone, or what was not. A ``not_sure``
    step waits for its check, unless ``kept``: no change was seen since the last
    not sure, so it is left as it is. An item that falls short is reopened;
    ``kept``, it stays done, since nothing changed after it was reopened last
    (TD-5521). ``waits``, with ``needs_user``: ``reason`` comes without the user.
    """

    type: Literal["goal_check"] = "goal_check"
    session_id: str
    scope: Literal["step", "item", "goal"]
    answer: GoalAnswer
    reason: str | None = Field(default=None, max_length=500)
    item: str | None = Field(default=None, max_length=200)
    #: On a goal: what the chat's jobs left missing without a clear end. Absent from an
    #: older daemon.
    left: str | None = None
    #: With ``needs_user``: ``reason`` is not theirs to give, it comes by itself (TD-5607).
    #: Absent from an older engine.
    waits: bool = False
    kept: bool = False
    undone: list[str] = Field(default_factory=list, max_length=200)
    undo_note: str | None = Field(default=None, max_length=300)


#: A background shell job's state (TD-5137). ``lost``: the daemon restarted while it
#: ran.
ShellJobStatus = Literal["running", "exited", "stopped", "lost"]


#: @always status, exit_code, ended_at
class ShellJobInfo(BaseModel):
    """One background shell job, as the window lists it (TD-5137).

    ``status`` is ``running``, ``exited`` (the command finished by itself;
    ``exit_code`` says how), ``stopped`` (``shell_stop``, or the session
    ended and the daemon killed it) or ``lost`` (the daemon restarted while
    it ran, so nothing reads it any more). ``started_at`` and ``ended_at``
    are Unix seconds.
    """

    job_id: str = Field(min_length=1, max_length=32)
    command: str = Field(max_length=500)
    status: ShellJobStatus = "running"
    exit_code: int | None = None
    #: Unix seconds.
    started_at: float
    ended_at: float | None = None
    #: Additive (TD-5602): the turn is over, and the chat goes on once this ends.
    awaited: bool = False


#: @always jobs
#: @guide The session's background shell jobs after any of them changed (TD-5137): each
#: with `job_id`, `command`, a `status` of `running`, `exited` (with `exit_code`),
#: `stopped` (by `shell_stop`, or killed because the session ended) or `lost` (the
#: daemon restarted while it ran), and `started_at` / `ended_at` in Unix seconds. The
#: newest one is the list. The daemon owns the jobs; the Plan pane lists them. Logged
#: when a job starts (`shell` with `background: true`, or a command that outlives its
#: time), exits, or is stopped, and on revive when the old daemon's jobs are marked
#: `lost`.
class ShellJobs(DaemonEvent):
    """The session's background shell jobs, after any of them changed (TD-5137).

    Each event carries the whole list, so the newest one is the truth.
    The daemon owns the jobs; the window only lists them.
    """

    type: Literal["shell_jobs"] = "shell_jobs"
    session_id: str
    jobs: list[ShellJobInfo] = Field(default_factory=list, max_length=64)


#: @always job_id, command, file, until, why
class TurnWaitsFor(BaseModel):
    """What a turn waits for (TD-5602): a background command, a file, a time, or the first
    of them."""

    #: The background command, as `shell_jobs` lists it; null without one.
    job_id: str | None = None
    command: str | None = Field(default=None, max_length=500)
    #: The file's path in the project, or the whole one outside of it; null without one.
    file: str | None = Field(default=None, max_length=500)
    #: Unix seconds; null without a time.
    until: float | None = None
    #: What the agent says it waits for.
    why: str = Field(default="", max_length=2000)


#: What woke the agent. ``stop``: the turn was stopped while it waited.
TurnWokenBy = Literal["job", "file", "time", "message", "go_on", "stop"]


#: @always waiting, woken_by
#: @guide The running turn waits, or was woken (TD-5602). `waiting` is what it waits for:
#: a background command (`job_id`, `command`), a `file`, a time (`until`, Unix seconds) or
#: the first of them, and `why` in the agent's words; no model call runs meanwhile, and
#: `end_wait` ends it early. `waiting` null says that the agent goes on, and `woken_by`
#: what woke it: `job` (the command ended), `file` (it is there, or has changed), `time`,
#: `message` (the person wrote), `go_on` (`end_wait`) or `stop`.
#: Also logged with `job` when a turn that did not wait hears of a command that ended. The
#: newest one is the truth; a `turn_complete` after it ends the wait too.
class TurnWait(DaemonEvent):
    """The running turn waits for something, or something woke the agent (TD-5602)."""

    type: Literal["turn_wait"] = "turn_wait"
    session_id: str
    waiting: TurnWaitsFor | None = None
    woken_by: TurnWokenBy | None = None


WorkerState = Literal[
    "queued", "running", "awaiting_approval", "done", "failed", "stopped", "interrupted"
]


#: @always state, calls, cost_usd, last_step
class WorkerJobInfo(BaseModel):
    """One background ``delegate`` worker, as the window lists it (TD-5299).

    A worker belongs to the turn that started it: the turn does not end
    while one is alive. ``interrupted`` is set only when a daemon restart
    ended it. ``started_at`` and ``ended_at`` are Unix seconds.
    """

    worker_id: str = Field(min_length=1, max_length=16)
    label: str = Field(max_length=80)
    kind: str
    agent: str | None = None
    task: str = Field(max_length=300)
    state: WorkerState = "queued"
    stopped: str | None = None
    calls: int = 0
    cost_usd: float = 0.0
    started_at: float
    ended_at: float | None = None
    branch: str | None = None
    worktree_path: str | None = None
    last_step: str = Field(default="", max_length=200)


#: @always workers
#: @guide The session's background `delegate` workers after any changed (TD-5299): each
#: with `worker_id` (`w-N`), `label`, `kind`, `agent`, `task` (cut to 300), a `state` of
#: `queued`, `running`, `awaiting_approval`, `done`, `failed`, `stopped` (with why in
#: `stopped`) or `interrupted` (a restart ended it), `calls`, `cost_usd`, `branch` and
#: `worktree_path` when it has its own worktree, `last_step`, and `started_at` /
#: `ended_at`. The newest one is the list; progress ticks are at most one a second per
#: worker. A worker belongs to the turn that started it.
class WorkerJobs(DaemonEvent):
    """The session's background workers, after any of them changed (TD-5299).

    Each event carries the whole list, so the newest one is the truth.
    """

    type: Literal["worker_jobs"] = "worker_jobs"
    session_id: str
    workers: list[WorkerJobInfo] = Field(default_factory=list, max_length=64)


#: @always transcript
#: @guide A background worker settled (TD-5299): its `state`, `summary`, `branch`,
#: `stopped`, and the `transcript` of its steps for the window. The parent model gets
#: the summary as a note; the steps never reach it.
class WorkerResult(DaemonEvent):
    """A background worker settled: its summary and its steps, for the window.

    The parent model is given the summary as a note; the steps never reach
    it, as with a foreground ``delegate`` (TD-5299).
    """

    type: Literal["worker_result"] = "worker_result"
    session_id: str
    worker_id: str
    state: WorkerState
    summary: str
    transcript: list[WorkerStep] = Field(default_factory=list)
    branch: str | None = None
    stopped: str | None = None


#: @always worktree, note
#: @guide The session's git worktree changed: made, set up, or closed (TD-5126).
#: `worktree` is the state now (`branch`, `path`, `main_dirty`, `setup`, `setup_note`),
#: null once the session works in the folder it was opened on; `note` says what happened
#: in a sentence (a setup failure, a merge, or why no worktree could be made). The
#: window refreshes the session list on it.
class WorktreeState(DaemonEvent):
    """A session's worktree changed (TD-5126): made, set up, or closed.

    ``worktree`` is the state now; None means the session works in the
    folder it was opened on. ``note`` says what happened in a sentence:
    the setup's result, a merge, or why no worktree could be made.
    """

    type: Literal["worktree_state"] = "worktree_state"
    session_id: str
    worktree: SessionWorktreeInfo | None = None
    note: str = ""


StopCheckOutcome = Literal["passed", "retry", "failed", "unchecked"]


class StopCheckItem(BaseModel):
    """One item of a done-check, after it ran (TD-5124)."""

    #: The check as configured (``$ ...`` or a statement), or the goal.
    item: str = Field(min_length=1, max_length=4000)
    source: Literal["workspace", "goal"]
    via: Literal["shell", "worker"]
    passed: bool
    #: False when the check could not be judged: the person declined the
    #: command, a policy refused it, or the worker gave no verdict.
    decided: bool = True
    #: The command output's start and tail, or the worker's reply; capped.
    detail: str = Field(default="", max_length=2000)


#: @always items
#: @guide The done-check ran because the model ended an interactive turn (TD-5124): the
#: workspace's `stop_check.checks` and the session's `/goal`, each item with its
#: `source` (`workspace` or `goal`), `via` (`shell` or `worker`), `passed`, `decided`
#: and a capped `detail`. `outcome` is `passed` (the turn ends), `retry` (the failure
#: went back to the model as a user message and the turn goes on; `attempt` counts from
#: 1), `failed` (still failing after `max_retries` tries: the turn ends with
#: `turn_complete.error_code` `stop_check_failed`) or `unchecked` (no item failed but
#: one could not be judged, such as a declined command, so the turn ends and nothing
#: went back; when one item failed and another could not be judged, the failure decides
#: and only it goes back). A `$` check's command also logs its own `tool_call` and
#: `tool_result`. The window shows the check on the assistant's reply. Not emitted for
#: unattended runs, which poll their charter's definition of done, delegate children, or
#: a turn that ends while read-only plan mode (TD-5123) is on.
class StopCheck(DaemonEvent):
    """The done-check ran because the model ended an interactive turn (TD-5124).

    ``outcome``: ``passed`` (the turn ends), ``retry`` (the failure went
    back to the model as a user message and the turn goes on),
    ``failed`` (still failing after ``max_retries`` tries, so the turn
    ends with ``turn_complete.error_code`` ``stop_check_failed``) or
    ``unchecked`` (no item failed but one could not be judged, so the
    turn ends and nothing went back; a failed item outranks it).
    ``attempt`` counts the checks run this turn,
    from 1. The window shows it on the assistant's reply.
    """

    type: Literal["stop_check"] = "stop_check"
    session_id: str
    outcome: StopCheckOutcome
    attempt: int = Field(ge=1)
    max_retries: int = Field(ge=0)
    items: list[StopCheckItem] = Field(default_factory=list)


HookEventName = Literal["session_start", "user_prompt", "before_tool", "after_tool", "stop"]
HookResult = Literal["ok", "context", "block", "ask", "error", "timeout"]


#: @guide One hook ran (TD-5134): `hook_id` (`<source>:<event>:<n>`), `source` (`user`
#: or `workspace`), `event` (`session_start`, `user_prompt`, `before_tool`,
#: `after_tool`, `stop`), `command`, `result` (`ok`, `context`, `block`, `ask`, `error`,
#: `timeout`), `exit_code`, `reason`, `context`, the start of its `output`,
#: `duration_ms`, and the `tool_name` and `tool_call_id` for a tool hook. The audit
#: writer stores every one in `hook_runs`.
class HookRun(DaemonEvent):
    """One hook ran (TD-5134). Each run also lands in the audit DB.

    ``result``: ``ok`` (nothing to say), ``context`` (text added for the
    model), ``block`` (exit 2 or ``{"decision": "block"}``: the prompt,
    the tool call, or the stop was refused with ``reason``), ``ask``
    (``before_tool`` only: a call that would have run must be approved),
    ``error`` (another exit code, unreadable output, or it would not
    start) or ``timeout`` (killed after ``timeout_seconds``). An error or
    a timeout changes nothing: hooks only ever tighten. ``hook_id`` is
    ``<source>:<event>:<index>``. ``output`` is the start of what the
    command printed.
    """

    type: Literal["hook_run"] = "hook_run"
    session_id: str
    #: ``<source>:<event>:<index>``.
    hook_id: str
    source: Literal["user", "workspace"]
    event: HookEventName
    command: str
    result: HookResult
    exit_code: int | None = None
    reason: str = ""
    context: str = ""
    output: str = ""
    duration_ms: int = Field(ge=0)
    tool_name: str | None = None
    tool_call_id: str | None = None


class HookInfo(BaseModel):
    """One active hook on the inspector, with its last run in this session."""

    id: str
    source: Literal["user", "workspace"]
    event: HookEventName
    command: str
    name: str | None = None
    timeout_seconds: float
    tools: list[str] = Field(default_factory=list)
    last: HookRun | None = None


#: @always hooks
#: @guide Response to `get_hooks`: each active hook with its command, `timeout_seconds`,
#: `tools` globs and `last` run, plus the workspace config's trust state and why a
#: workspace `hooks` block was set aside.
class HooksState(DaemonEvent):
    """Response to ``get_hooks``: the session's active hooks (TD-5134).

    ``workspace_state`` is the workspace config's trust state
    (``none``, ``pending``, ``trusted``, ``declined``); a workspace's
    hooks are listed only while its config applies. ``workspace_error``
    says why a workspace ``hooks`` block was set aside.
    """

    type: Literal["hooks_state"] = "hooks_state"
    seq: int = 1
    session_id: str
    hooks: list[HookInfo] = Field(default_factory=list)
    workspace_state: str = "none"
    workspace_error: str | None = None


#: @always goal
#: @guide The session's goal after `/goal <statement>` set it (`change: set`), `/goal
#: clear` cleared it (`cleared`) or a passing done-check met it (`met`); `goal` is
#: `null` once cleared (TD-5124). The newest one is the goal: a restart restores it, and
#: the daemon logs it again when the log window rotates it out or an attach finds it
#: missing.
class SessionGoal(DaemonEvent):
    """The session's goal after ``/goal`` changed it, or a done-check met it (TD-5124).

    ``goal`` is ``None`` once cleared. ``change`` says why: ``set`` by
    ``/goal <statement>``, ``cleared`` by ``/goal clear``, ``met`` when a
    done-check passed with the goal in it. The newest one is the goal; a
    restart restores it from the log.
    """

    type: Literal["session_goal"] = "session_goal"
    session_id: str
    goal: str | None = Field(default=None, max_length=4000)
    change: Literal["set", "cleared", "met"]


#: @guide Steering files were re-resolved after a detected change.
class SteeringReloaded(DaemonEvent):
    """Emitted when steering files are re-resolved after a detected change.

    Two token figures, because they answer different questions and one
    cannot stand in for the other: ``prefix_tokens`` is the size of the
    whole cache prefix (base prompt + workspace root + steering), which is
    what the provider re-bills when the hash moves, while
    ``steering_tokens`` is the size of the steering block alone — what the
    user's own files cost.  Reporting only the prefix figure under a
    "steering reloaded" heading overstates steering by the fixed cost of
    the machinery around it (TD-1810 block [1b] and the base prompt).
    """

    type: Literal["steering_reloaded"] = "steering_reloaded"
    session_id: str
    prefix_hash: str
    #: The whole cache prefix (base prompt + workspace root + steering), which is what
    #: gets re-billed when the hash moves — not the cost of the user's steering files.
    #: That is steering_tokens (TD-1810).
    prefix_tokens: int = Field(ge=0)
    steering_tokens: int = Field(ge=0)
    source_count: int = Field(ge=0)


#: @guide A path-scoped rule entered the prompt because a matching file was touched.
class RuleActivated(DaemonEvent):
    """A path-scoped rule entered the prompt because the session touched a
    matching file (TD-503).

    Emitted once per rule per session, at the first assembly where the
    rule's ``appliesTo`` globs match a touched path.  The timeline shows
    the injection so context changes are never silent.
    """

    type: Literal["rule_activated"] = "rule_activated"
    session_id: str
    rule_path: str  # workspace-relative path of the rule file


class SteeringFileWritten(BaseModel):
    """One file in a ``steering_written`` event."""

    #: Relative to ``workspace_path``.
    path: str = Field(min_length=1)
    kind: Literal["skill", "worker", "memory", "command"]
    #: Made now; False for one that was changed.
    new: bool = False


#: @always files
#: @guide The agent wrote a skill, a helper's definition, a command or a memory file of
#: the project, whichever tool it used (TD-5579). Such a file loads in later chats of the
#: project, so the chat names it, with a way to open it. Nothing was held back or asked.
#: At most 20 `files` are named; `more` counts the rest.
class SteeringWritten(DaemonEvent):
    """The agent wrote files that steer later chats in this project (TD-5579)."""

    type: Literal["steering_written"] = "steering_written"
    session_id: str
    #: The folder the files are in: the chat's, which may be a worktree.
    workspace_path: str
    files: list[SteeringFileWritten] = Field(default_factory=list)
    more: int = Field(default=0, ge=0)


#: @guide A tier's endpoint failed after its retry budget (`reason`: a refused or
#: dropped connection, 5xx, rate limit, timeout or stalled stream; `stream_interrupted`
#: for a reply the endpoint cut off partway by dropping or with an in-band 429 or 5xx),
#: or its account is out of credit (`insufficient_credits` or `quota_exhausted`; no
#: retry first), and the same request went to the next backup in the tier's `fallbacks`:
#: `from_model`/`from_host` to `to_model`/`to_host`, `fallback` its 1-based position
#: (TD-5120). Text the failed call showed was withdrawn first (`assistant_retract`).
#: Later calls in the turn stay on the backup; the next turn starts on the tier's own
#: model. For an account out of credit the chat shows the move as a line on the reply.
class ModelFallback(DaemonEvent):
    """A tier's endpoint failed and the turn moved to a backup (TD-5120).

    Sent once the retry budget for ``from_model`` on ``from_host`` is spent
    and the failure is one a backup can help with (``reason`` is its error
    code: a refused connection, a 5xx, a rate limit, a timeout or a stalled
    stream). An account with nothing left to pay with is not asked again:
    the turn moves at once, and ``reason`` is ``insufficient_credits`` or
    ``quota_exhausted``. The same request goes to ``to_model`` on ``to_host``, which is
    ``fallback`` (1-based) in the tier's ``fallbacks`` list. Hosts are
    hostname:port, as on ``TierState``. Text the failed call had shown was
    withdrawn first with an ``assistant_retract``. Every later call in the
    turn stays on the backup; the next turn starts on the tier's own model.
    """

    type: Literal["model_fallback"] = "model_fallback"
    session_id: str
    tier: TierName
    from_model: str
    from_host: str
    to_model: str
    to_host: str
    fallback: int = Field(ge=1)
    reason: str


#: @guide The active tier was overridden, naming the previous tier.
class TierSwitched(DaemonEvent):
    """Emitted when a session's active tier is overridden via ``set_tier``.

    The timeline shows this as an explicit entry so a manual routing change
    is visible alongside the automatic tier decisions (TD-1005). ``previous``
    records the tier before the override so the entry reads as a transition.
    """

    type: Literal["tier_switched"] = "tier_switched"
    session_id: str
    tier: Literal["brain", "worker", "validator"]
    previous: Literal["brain", "worker", "validator"] | None = None


class ImportedFile(BaseModel):
    """One resolved ``@path`` import, flattened with its nesting depth.

    ``depth`` 1 is a direct import of the source carrying it; deeper
    values nest under the preceding entry one level up (TD-1201 renders
    the tree from this). ``issue`` is set when resolution failed (missing
    file, cycle, depth exceeded) so the panel can flag it in place.
    """

    path: str
    depth: int = Field(ge=1)
    issue: str | None = None


#: @always active, warnings, is_fallback
class InstructionStackEntry(BaseModel):
    """One resolved steering source in the instruction stack."""

    path: str
    precedence: str
    active: bool = True
    tokens: int = Field(ge=0)
    token_method: str
    warnings: list[str] = Field(default_factory=list)
    subtree: str | None = None
    is_fallback: bool = False
    #: Path of the ``CLAUDE.md`` this source shadows (it is an AGENTS.md at
    #: the same location), when applicable (TD-1201).
    shadowed_path: str | None = None
    #: ``appliesTo`` globs from rule-file frontmatter — what a path-scoped
    #: rule matched against (TD-1201).
    applies_to: list[str] | None = None
    imports: list[ImportedFile] = Field(default_factory=list)


class InstructionFileEntry(BaseModel):
    """One file on the project home's Instructions column (TD-2802)."""

    path: str
    name: str
    kind: Literal["agents", "claude", "rule"]


class MemoryFileDiff(BaseModel):
    """One file in a ``memory_proposal`` (TD-2401)."""

    action: Literal["create", "replace", "delete"]
    path: str
    diff: str
    before: str | None = None
    after: str | None = None


#: @guide Distill produced file diffs the user must accept, edit, or reject (TD-2401).
class MemoryProposal(DaemonEvent):
    """Distill produced diffs the user must accept, edit, or reject (TD-2401)."""

    type: Literal["memory_proposal"] = "memory_proposal"
    session_id: str
    proposal_id: str
    files: list[MemoryFileDiff]


#: @guide The proposal of that id is decided, so its card does not come back with the log
#: (TD-5574, TD-5581): the user's `saved`, `edited` (saved with the user's changes) or
#: `dismissed`, or the daemon's `expired`, for one that nothing can accept any more when the
#: user decides it (nothing written). What was written is not in it. One without a decision
#: is still open, also after a restart. An older chat's log has none.
class MemoryProposalDecision(DaemonEvent):
    """What became of a ``memory_proposal`` (TD-5574, TD-5581).

    A proposal in the log with no decision after it is still open, also after
    a restart. A log from before this event has none.
    """

    type: Literal["memory_proposal_decision"] = "memory_proposal_decision"
    session_id: str
    proposal_id: str
    decision: Literal["saved", "edited", "dismissed", "expired"]


class SteeringFileDiff(BaseModel):
    """One file in a ``steering_proposal`` or ``steering_decision`` (TD-5140).

    ``path`` is workspace-relative. ``before`` is null when the file does
    not exist yet (``create``).
    """

    action: Literal["create", "replace"]
    path: str
    diff: str
    before: str | None = None
    after: str | None = None


class JobAsItIs(BaseModel):
    """A scheduled job before a change that the agent proposes (TD-5602)."""

    instruction: str
    cadence: str | None = None
    next_run: str | None = None
    timezone: str | None = None


#: @guide The agent proposed a scheduled job with `schedule_propose`; nothing is
#: scheduled. Carries `proposal_id`, the whole `instruction`, `cadence` or `next_run`,
#: `timezone`, `next_runs` (the next few times, UTC) and `workspace`, which is the
#: proposing session's project and never the model's choice. Without a zone from the
#: model, `timezone` is the one the person's last message was sent from (TD-5534). Only
#: the person's Save creates the job, by sending `save_job` with `proposal_id` and
#: `proposal_session_id`; the daemon then marks the job `origin: agent` itself, and such
#: a job does not run under skip-all (TD-5263). With `job_id` it changes that job of the
#: same project instead (TD-5602): the fields are the job as it would be, `was` is the job
#: as it is, `paused` whether it would be paused, and `asks_again` that its `permissions`
#: go from `free` back to `ask`, because the agent gives it other work. `stop` pauses it
#: and changes nothing else; `instruction` is empty then, and `was` has it. Save is the
#: same message, without an `id`.
class ScheduleProposal(DaemonEvent):
    """The agent proposed a scheduled job; nothing is scheduled yet (TD-5263).

    The card shows ``instruction`` whole, when it would run and the
    ``workspace``, which is the proposing session's project and never the
    model's choice. Only the person's Save creates the job, by sending
    ``save_job`` with this ``proposal_id``. ``next_runs`` are the next few
    times it would run, UTC.
    """

    type: Literal["schedule_proposal"] = "schedule_proposal"
    session_id: str
    proposal_id: str
    tool_call_id: str = ""
    workspace: str
    instruction: str
    cadence: str | None = None
    next_run: str | None = None
    timezone: str | None = None
    next_runs: list[str] = Field(default_factory=list)
    job_id: str | None = None
    stop: bool = False
    paused: bool = False
    asks_again: bool = False
    was: JobAsItIs | None = None


#: @guide How a schedule proposal ended: `saved` (with `job_id`), `dismissed`, or
#: `expired` when a restart dropped it (TD-5263).
class ScheduleProposalDecision(DaemonEvent):
    """How a schedule proposal ended (TD-5263).

    ``saved`` carries the job's id. ``dismissed`` scheduled nothing.
    ``expired`` is the daemon's: a restart dropped the open proposal.
    """

    type: Literal["schedule_proposal_decision"] = "schedule_proposal_decision"
    session_id: str
    proposal_id: str
    decision: Literal["saved", "dismissed", "expired"]
    job_id: str | None = None


#: @guide The agent proposed a steering edit with `propose_steering_edit`; nothing is
#: written until the user decides (TD-5140). Shaped like `memory_proposal`: a proposal
#: id, then action (`create` or `replace`), path, diff, before and after per file.
#: `replaces` names a stale proposal this fresh diff supersedes; `autonomy` marks one an
#: unattended run parked for its summary. Only emitted when the event's secret scrub
#: leaves it unchanged, so the card shows exactly what Accept writes.
class SteeringProposal(DaemonEvent):
    """The agent proposed a steering edit; nothing is written yet (TD-5140).

    Shaped like ``memory_proposal``. ``replaces`` names a stale proposal
    this fresh diff supersedes (the file changed before Accept).
    ``autonomy`` marks one an unattended run parked for its summary.
    """

    type: Literal["steering_proposal"] = "steering_proposal"
    session_id: str
    proposal_id: str
    files: list[SteeringFileDiff]
    tool_call_id: str = ""
    #: A stale proposal this fresh diff supersedes.
    replaces: str | None = None
    #: Parked by an unattended run for its summary.
    autonomy: bool = False


#: @guide The decision on a steering proposal, with its diff (TD-5140): the user's
#: `accepted`, `edited` (the diff is what was written) or `rejected`, or the daemon's
#: `expired`, logged when it restores a session whose proposal a restart dropped
#: (nothing written).
class SteeringDecision(DaemonEvent):
    """The user's decision on a steering proposal, with its diff (TD-5140).

    ``accepted`` wrote the proposed text, ``edited`` wrote the user's own
    text (the diff is what was written), ``rejected`` wrote nothing.
    ``expired`` is the daemon's, not the user's: a restart dropped the open
    proposal, so it was closed when the session was restored and nothing
    was written.
    """

    type: Literal["steering_decision"] = "steering_decision"
    session_id: str
    proposal_id: str
    decision: Literal["accepted", "edited", "rejected", "expired"]
    files: list[SteeringFileDiff]


class MemoryFileEntry(BaseModel):
    """One ``.tst/memory/`` file the Memory pane lists (TD-2601)."""

    path: str = Field(min_length=1)
    name: str = Field(min_length=1)
    content: str


#: @always files
#: @guide The workspace's Memory column: `.tst/memory/*.md` with contents (TD-2601).
class MemoryFiles(DaemonEvent):
    """Reply to ``list_memory``. Connection-scoped."""

    type: Literal["memory_files"] = "memory_files"
    seq: int = 1
    workspace_path: str
    files: list[MemoryFileEntry] = Field(default_factory=list)


#: @guide The workspace's Charter column: parsed §12.4 fields, or absent (TD-4002).
class CharterDocument(DaemonEvent):
    """Reply to ``get_charter`` / ``save_charter`` (TD-4002). Connection-scoped.

    ``charter`` reuses :class:`tstd.autonomy.charter.Charter` — one
    schema.  Absent file: ``present`` is false and ``charter`` is null.
    """

    type: Literal["charter"] = "charter"
    seq: int = 1
    workspace_path: str
    present: bool
    charter: Charter | None = None
    notes: str = ""


#: @guide Reply to `start_autonomy`: signed, ready, optional `session_id` of the
#: daemon-owned run, or the refusal (TD-4003, TD-4101).
class AutonomyStart(DaemonEvent):
    """Reply to ``start_autonomy`` (TD-4003). Connection-scoped.

    ``ready`` is true only when the charter is signed and the container
    is live. When ready, ``session_id`` is the daemon-owned unattended
    run (TD-4101). Interactive sessions are not this event. Seq stays
    connection-scoped (fixed at 1); ``session_id`` is the run to attach.
    """

    type: Literal["autonomy_start"] = "autonomy_start"
    seq: int = 1
    workspace_path: str
    ready: bool
    signed: bool
    error: str | None = None
    session_id: str | None = None


#: @always changed, refusals, ledger_excerpt
#: @guide Unattended-run wrap-up: stop reason, turns, spend, refusals (TD-4303), and
#: `steering_proposals`, the steering edits the run proposed that wait for the user
#: (TD-5140).
class AutonomySummary(DaemonEvent):
    """Wake-up card for an unattended run that stopped (TD-4303).

    Session-scoped: persisted on the event log so a closed window still
    sees it on attach. Interactive sessions never emit this type.
    """

    type: Literal["autonomy_summary"] = "autonomy_summary"
    session_id: str
    reason: str
    branch: str
    ledger_path: str
    changed: list[str] = Field(default_factory=list)
    refusals: list[str] = Field(default_factory=list)
    ledger_excerpt: str = ""
    #: TD-5140: steering edits the run proposed, waiting for the user's
    #: decision on the card. A run never accepts one by itself.
    steering_proposals: list[str] = Field(default_factory=list)
    #: The steps of the run's list that wait for the person, each with its reason (TD-5593).
    waiting: list[str] = Field(default_factory=list)


class ContextPinEntry(BaseModel):
    """One pinned path on the Context column (TD-2804)."""

    path: str
    name: str
    kind: Literal["file", "dir"]
    lines: int = Field(ge=0)


#: @always pins
#: @guide The workspace's Context column: pinned files and folders (TD-2804).
class ContextPins(DaemonEvent):
    """Reply to ``list_pins`` / ``add_pin`` / ``remove_pin``."""

    type: Literal["context_pins"] = "context_pins"
    seq: int = 1
    workspace_path: str
    pins: list[ContextPinEntry] = Field(default_factory=list)
    instruction_tokens: int = Field(default=0, ge=0)
    memory_tokens: int = Field(default=0, ge=0)
    pin_tokens: int = Field(default=0, ge=0)
    capacity_cap: int = Field(default=0, ge=0)
    dropped: list[str] = Field(default_factory=list)


#: @always files
#: @guide The workspace's Instructions column: root steering plus `.tst/rules/*`
#: (TD-2802).
class InstructionFiles(DaemonEvent):
    """Reply to ``list_instructions`` / ``create_rule``. Connection-scoped."""

    type: Literal["instruction_files"] = "instruction_files"
    seq: int = 1
    workspace_path: str
    files: list[InstructionFileEntry] = Field(default_factory=list)
    #: Path just created by create_rule, when this is that reply.
    created: str | None = None


#: @always description, body
class CommandEntry(BaseModel):
    """One slash command the composer can insert (TD-4501)."""

    name: str
    description: str = ""
    source: Literal["workspace", "user", "claude_workspace", "claude_user"]
    body: str = ""
    too_large: bool = False


#: @always commands
#: @guide The workspace's slash commands: name, description, source, body (TD-4501).
class CommandList(DaemonEvent):
    """Reply to ``list_commands``. Connection-scoped."""

    type: Literal["command_list"] = "command_list"
    seq: int = 1
    workspace_path: str
    commands: list[CommandEntry] = Field(default_factory=list)


class MemoryStackEntry(BaseModel):
    """One memory file the inspector names (TD-2604)."""

    path: str
    tokens: int = Field(ge=0)
    reason: Literal["always-index", "heading", "embedding"]


#: @always description, loaded
class SkillStackEntry(BaseModel):
    """One discovered skill on the instruction stack (TD-4502)."""

    name: str
    description: str = ""
    source: Literal["workspace", "user", "claude_workspace", "claude_user"]
    loaded: bool = False
    tokens: int = Field(ge=0)
    #: Frontmatter keys the skill carried that TST Desk did not act on;
    #: the skill loaded anyway (TD-5107). Additive, defaults empty.
    ignored_keys: list[str] = Field(default_factory=list)
    #: `disable-model-invocation`: kept out of the model's catalog, and
    #: only the user's `/name` loads it (TD-5107).
    user_only: bool = False


#: @always sources
#: @guide The resolved steering stack: sources, tokens, imports, cache state, and skills
#: (TD-4502), each with the frontmatter keys it ignored and whether only `/name` loads
#: it (TD-5107).
class InstructionStack(DaemonEvent):
    """Response to ``get_instruction_stack``: the resolved stack with counts."""

    type: Literal["instruction_stack"] = "instruction_stack"
    session_id: str
    sources: list[InstructionStackEntry] = Field(default_factory=list)
    total_tokens: int = Field(ge=0)
    token_method: str
    #: Cached prompt tokens the provider reported on the most recent
    #: main-loop call (TD-1201's "is the block currently cached"). ``None``
    #: means no figure to report — either no turn has run yet, or the
    #: provider sent none. Never 0 on a missing field: an engine that says
    #: nothing about reuse has not reported a miss (TD-1811).
    last_cached_tokens: int | None = None
    #: All prompt tokens of that same call, which ``last_cached_tokens`` is a part of
    #: (TD-5582). ``None`` before the first call and from older daemons.
    last_prompt_tokens: int | None = None
    #: Whether a main-loop call has come back at all. Tells the two ``None``
    #: cases apart, so the viewer can say "no turn yet" and "this provider
    #: does not report cache reuse" instead of guessing between them
    #: (TD-1811). Additive with a safe default — no PROTOCOL_VERSION bump.
    cache_observed: bool = False
    #: Last brain-turn memory selection (TD-2604). Empty + placeholder
    #: means none loaded — the prompt still carries MEMORY_PLACEHOLDER.
    memory: list[MemoryStackEntry] = Field(default_factory=list)
    memory_dropped: list[MemoryStackEntry] = Field(default_factory=list)
    memory_placeholder: bool = False
    #: Discovered skills, separate from steering sources (TD-4502).
    skills: list[SkillStackEntry] = Field(default_factory=list)


WorktreeSetup = Literal["none", "running", "ok", "failed", "skipped"]


#: @always main_dirty, setup, setup_note
class SessionWorktreeInfo(BaseModel):
    """The git worktree a session works in (TD-5126).

    ``main_dirty`` counts the main checkout's uncommitted paths when the
    worktree was made: the worktree does not have them. ``setup`` is the
    state of the workspace's ``worktree.setup`` command; ``setup_note``
    carries its output's tail or why it was skipped.
    """

    branch: str
    #: Where the agent works: the worktree's copy of the folder.
    path: str
    #: Uncommitted paths the main checkout had when the worktree was made.
    main_dirty: int = Field(default=0, ge=0)
    setup: WorktreeSetup = "none"
    setup_note: str = ""


SessionAttention = Literal["waiting", "failed", "cut_off", "needs_you"]
SessionEnding = Literal["failed", "cut_off", "needs_you", "stopped"]


#: @always archived, starred
class SessionSummary(BaseModel):
    """One entry in a ``session_list`` response."""

    session_id: str
    workspace_path: str
    state: Literal[
        "idle",
        "running",
        "awaiting_approval",
        "paused",
        "complete",
        "failed",
        "cancelled",
        "interrupted",
    ]
    created_at: str
    updated_at: str
    event_count: int = Field(ge=0)
    #: Filed away by the user (TD-1715). The list stays complete — one list
    #: keeps the rail, the recents menu, and the chat pane's auto-bind
    #: reading the same event — and this flag is what "hidden from the
    #: default list" is rendered from. Additive with a default, so a client
    #: that ignores it behaves exactly as it did.
    archived: bool = False
    #: Pinned to the top of the rail (TD-3003). Machine-wide; not the
    #: workspace. Additive with a default, so a client that ignores it
    #: still sorts newest-first.
    starred: bool = False
    #: The paired computer this row lives on (TD-5015), as its ``mch_`` id; None is the
    #: answering daemon's own. Set by the hub, never trusted from upstream. Only viewers
    #: ever see a non-None value. Its ``id`` is then bridged: ``<raw>:<machine>``.
    machine: str | None = None
    #: Auto-title from the first non-empty user message (TD-3001). None
    #: until then — the rail says "New chat". Additive.
    title: str | None = None
    #: Catalog preset this session opened with, or last switched to
    #: (TD-1721). Empty on a store written before the field. Additive.
    preset: str = ""
    #: A turn is in flight (TD-1720), or an unattended run is between two of
    #: its turns (TD-5603). Distinct from ``state: running``,
    #: which is loop liveness and spans the session's whole life
    #: (TD-1714). Additive with a default — a client that ignores it
    #: still reads the list it always did.
    busy: bool = False
    #: The git worktree this session works in (TD-5126); ``workspace_path``
    #: stays the folder it was opened on. Additive: None in that folder.
    worktree: SessionWorktreeInfo | None = None
    #: Why the chat belongs on top of the list (TD-5523). ``waiting``: it
    #: cannot go on without the person (an approval, a question, a plan, a
    #: pause). ``failed`` / ``cut_off`` / ``needs_you`` (the turn's own
    #: ending, TD-5521): how its last turn ended, until the chat is opened or
    #: runs again. Additive: None is nothing to tell.
    attention: SessionAttention | None = None
    #: How its last turn ended when that was not well, also once the chat was
    #: opened (TD-5522), until it runs again. Additive: None is no such ending.
    ended: SessionEnding | None = None
    #: The title of the card its last turn ended with (TD-5607), until it runs again: the
    #: row's word, in place of what ``attention`` and ``ended`` say of ``needs_you``. Null
    #: when it had none, and absent from an older engine.
    card: CardState | None = None
    #: Its turn waits for the model server and goes on by itself when that
    #: answers (``provider_retry.waiting``): ``busy``, with nothing for the person
    #: to do. Additive: False in an older engine's list.
    waiting_for_server: bool = False

    @field_validator("card", mode="before")
    @classmethod
    def _unknown_card_is_none(cls, value: Any) -> Any:
        """An unknown word is read as null, as the two below are."""
        return value if value in get_args(CardState) else None

    @field_validator("ended", mode="before")
    @classmethod
    def _unknown_ending_is_none(cls, value: Any) -> Any:
        """An unknown word is read as null: a newer build's word costs the word, not the row."""
        return value if value in get_args(SessionEnding) else None

    @field_validator("attention", mode="before")
    @classmethod
    def _unknown_attention_is_none(cls, value: Any) -> Any:
        """An unknown word is read as null: a newer build's reason costs the word, not the row."""
        return value if value in get_args(SessionAttention) else None


#: @always sessions
#: @guide The current session list. Each row carries the catalog `preset` (TD-1721).
#: `busy` is a turn in flight, or an unattended run between two of its turns, while it
#: checks its goal (TD-5603); `state: running` is loop liveness (TD-1714, TD-1720).
#: Each row carries `machine`: null for this computer, else the `mch_` id of the paired
#: computer it lives on, whose rows use bridged ids. Only viewers get other computers'
#: rows (TD-5015). `worktree` is the git worktree the session works in (`branch`,
#: `path`, `main_dirty`, `setup`, `setup_note`), null in the folder itself;
#: `workspace_path` stays the folder it was opened on, so the rail groups the row with
#: its project (TD-5126). `attention` is why the chat stands on top of the list
#: (TD-5523): `waiting` while it is parked on an approval, a question, a plan or a
#: pause, `failed`, `cut_off` or `needs_you` (that `outcome`, TD-5521) for how its last
#: turn ended, null for nothing. Those three are kept in `sessions.json` until the chat
#: is opened (an `attach` from the first event) or runs again, and after a restart a
#: turn that never ended and does not go on (TD-5587) reads as `cut_off` from the tail of
#: its log, before any chat is opened. `ended` is the same for a chat that was opened,
#: and `stopped` for a turn the person stopped, until it runs again (TD-5522): the mark
#: is gone, and the row's word stays true. `card` is the title of the card that turn
#: ended with (TD-5607), and the word to show for a job. `waiting_for_server` is true while the turn
#: waits for its model server
#: and goes on by itself: the row says "Waiting for the model server", and it is no
#: `attention`. When a mark or that wait comes or goes the windows get the list without
#: asking.
class SessionList(DaemonEvent):
    """Response to ``list_sessions``: the current session list.

    Connection-scoped, so its seq is fixed at 1 rather than riding the
    session log.
    """

    type: Literal["session_list"] = "session_list"
    seq: int = 1
    sessions: list[SessionSummary] = Field(default_factory=list)


class SessionSearchHit(BaseModel):
    """The best message of one session for a ``search_sessions`` query (TD-5129)."""

    session_id: str
    #: 1-based user turn the message belongs to.
    turn: int = Field(ge=0)
    role: Literal["user", "assistant"]
    #: A few words around the match, from the redacted session text.
    snippet: str


#: @always hits, available
#: @guide Reply to `search_sessions` (TD-5129): at most one hit per session, best first,
#: each with `session_id`, `turn` (the 1-based user turn), `role` (`user` or
#: `assistant`) and a `snippet` around the match. `query` echoes the request so a window
#: that typed on drops a stale reply. `available` is false when the index could not be
#: opened; the rail then filters on titles alone.
class SessionSearchResults(DaemonEvent):
    """Reply to ``search_sessions`` (TD-5129): one hit per session, best first.

    ``query`` echoes the request so a window that typed on can drop a stale
    reply. ``available`` is false when the index could not be opened; the
    rail then filters on titles alone.
    """

    type: Literal["session_search_results"] = "session_search_results"
    seq: int = 1
    query: str
    hits: list[SessionSearchHit] = Field(default_factory=list)
    available: bool = True


#: @always rules
#: @guide The workspace's saved policy rules. An `auto` rule with no wildcard carries
#: `exact`, the one text its `args` matches (`app/[[]id]/page.tsx` →
#: `app/[id]/page.tsx`; for `shell`, the command segment once wrappers such as `timeout
#: 60` are stripped). `exact` is null for a glob, and for every `ask` and `never` rule,
#: which also match in another case (TD-5149, TD-5158).
class PolicyRules(DaemonEvent):
    """Response to ``list_policy_rules`` / ``revoke_policy_rule`` (TD-803).

    Carries the workspace's saved policy rules so the settings surface can
    list and revoke them individually.
    """

    type: Literal["policy_rules"] = "policy_rules"
    seq: int = 1
    rules: list[PolicyRuleSummary] = Field(default_factory=list)


class TierCard(BaseModel):
    """A tier's stored prices and limits, and its last card refresh (TD-5185).

    The numbers are what ``config.yaml`` holds now, read for display only:
    the window never computes a price. ``card`` is the outcome of the last
    refresh in this daemon's run, None when there was none. ``detail`` says
    why a refresh left the values alone or, after a background refresh
    (TD-5197), what it changed.

    Prices are dollars per million tokens.
    """

    input_price: float
    output_price: float
    cache_read_price: float
    context_window: int
    max_output_tokens: int
    #: TD-5185: the outcome of the last model-card refresh (None: none this run).
    #: @name CardStatus
    card: (
        Literal["ok", "not_listed", "no_pricing", "fetch_failed", "no_slug", "write_failed"] | None
    ) = None
    detail: str | None = None
    #: SETMODEL-02: the other entries this role shares through a YAML anchor
    #: ("preset.role", or "preset" for a whole model). Additive.
    shared_with: list[str] = Field(default_factory=list)
    #: TD-5435: whether this role takes images now, and what decided it, so
    #: Settings can say what an unset ``vision`` comes to. Additive.
    vision: bool = False
    vision_source: VisionSource = "none"
    #: TD-5526: what storing a cached token costs. None: the same as input. Additive.
    cache_write_price: float | None = None
    #: TD-5526: whether this role's chats ask the server to keep them, for a model that
    #: caches only when asked to. None: nothing to switch. Additive.
    prompt_cache: bool | None = None


class CredentialSummary(BaseModel):
    """One named API key as the UI may see it (TD-1717). Never the secret.

    ``base_url`` is the host this key talks to (TD-1718). Additive; an
    older client ignores it. ``None`` means the tier URL stays in charge.
    """

    id: str
    name: str
    stored: bool
    #: Host this key talks to (TD-1718). Null keeps the tier URL.
    base_url: str | None = None


class McpExcludedToolSummary(BaseModel):
    """An advertised tool the client left out, and why (TD-5104)."""

    name: str
    reason: str


#: @always entry, stored
class McpValueSummary(BaseModel):
    """One env var or header of a listed MCP server (TD-5110). Never its value.

    ``source`` is ``keychain`` for a ``keychain:<entry>`` reference, with
    ``stored`` a presence probe of that item, or ``literal`` for a value
    written in ``config.yaml`` (not shown here; ``stored`` is false).
    """

    name: str
    source: Literal["literal", "keychain"]
    entry: str = ""
    stored: bool = False


#: @always command, url, enabled
class McpServerSummary(BaseModel):
    """One listed MCP server as shown in settings (TD-4403). Never a secret."""

    id: str
    transport: Literal["stdio", "http"]
    command: list[str] = Field(default_factory=list)
    url: str = ""
    enabled: bool = True
    #: Tools left out at the last load, with reasons (TD-5104). Empty until the server
    #: loads.
    excluded_tools: list[McpExcludedToolSummary] = Field(default_factory=list)
    #: TD-5110: env vars (stdio) and headers (http), names only. Additive; an older
    #: client ignores them.
    env: list[McpValueSummary] = Field(default_factory=list)
    headers: list[McpValueSummary] = Field(default_factory=list)
    #: The phone this server was last added or changed from, and when
    #: (TD-5279). Empty for one only the computer has touched.
    origin_device: str = ""
    origin_at: str = ""


#: @always last_seen, connected
class RemoteDeviceSummary(BaseModel):
    """One paired device as the UI may see it (TD-5014). Never a key or hash.

    Times are ``YYYY-MM-DDTHH:MM:SSZ``. ``last_seen`` is None until the
    device first connects, and is written at most once a minute.
    """

    id: str
    name: str
    paired_at: str
    last_seen: str | None = None
    connected: bool = False
    #: TD-5015: "machine" is another computer's hub. A file entry written before the
    #: field reads as a phone. Missing means a phone.
    kind: Literal["phone", "machine"] = "phone"
    #: MCP servers this device added or changed that are still listed
    #: (TD-5279): what removing it would leave behind.
    mcp_servers_added: list[str] = Field(default_factory=list)
    #: Whether the computer gave this device full trust (TD-5441), and when.
    full_trust: bool = False
    full_trust_since: str | None = None


#: @always enabled
class PhonePermissionState(BaseModel):
    """One phone permission as ``setup_state`` shows it (TD-5279).

    ``enabled`` is whether a phone may use it right now: a grant whose
    ``expires_at`` has passed reads as off.
    """

    enabled: bool = False
    expires_at: str | None = None


#: Where an alert can go (TD-5507).
AlertChannel = Literal["slack", "ntfy", "discord", "telegram", "email"]


class EmailNotifyState(BaseModel):
    """Email settings on ``setup_state``. Never a password or a token.

    ``password_stored`` only says that there is one.
    """

    enabled: bool = False
    method: Literal["smtp", "microsoft", "google"] = "smtp"
    host: str = ""
    port: int = 587
    security: Literal["starttls", "tls"] = "starttls"
    username: str = ""
    from_address: str = ""
    password_stored: bool = False


GithubPhase = Literal["off", "idle", "pending", "connected", "expired", "denied", "error"]


class GithubConnectorState(BaseModel):
    """GitHub sign-in as Settings may show it. Never a token or device code."""

    enabled: bool = False
    connected: bool = False
    phase: GithubPhase = "off"
    user_code: str = ""
    verification_uri: str = ""
    login: str | None = None
    message: str = ""


MicrosoftPhase = Literal["off", "idle", "pending", "connected", "denied", "error", "expired"]


class MicrosoftConnectorState(BaseModel):
    """Microsoft sign-in as Settings may show it. Never a token or auth code."""

    enabled: bool = False
    connected: bool = False
    phase: MicrosoftPhase = "off"
    account: str | None = None
    message: str = ""


GooglePhase = Literal["off", "idle", "pending", "connected", "denied", "error", "expired"]


class GoogleConnectorState(BaseModel):
    """Google sign-in as Settings may show it. Never a token, secret, or auth code.

    ``client_secret_stored`` is a presence probe for the desktop client secret.
    """

    enabled: bool = False
    connected: bool = False
    phase: GooglePhase = "off"
    account: str | None = None
    message: str = ""
    #: Presence probe for the desktop client secret.
    client_secret_stored: bool = False


class ManagedAllow(BaseModel):
    """A managed policy's allow-lists (TD-5419). None: not restricted."""

    mcp_servers: list[str] | None = None
    model_hosts: list[str] | None = None
    workspace_roots: list[str] | None = None


class ManagedState(BaseModel):
    """The machine policy file as the daemon read it (TD-5419, SETREST-36).

    ``state``: ``active`` (read and applied), ``ignored`` (this user could
    change it, or root does not own it: ``reason`` says which), ``broken``
    (it could not be read: ``reason`` and ``line``; TD Desk runs at its most
    restrictive and ``closed`` says what that does). ``locked_keys`` are the
    pinned config keys (``policy.skip_all`` included), ``overridden`` the
    ones whose value in config.yaml the policy replaced. ``automatic_updates``
    and ``channel_pin`` are its ``updates:`` section as the updater reads it.
    """

    path: str
    state: Literal["active", "ignored", "broken"]
    reason: str = ""
    line: int | None = None
    locked_keys: list[str] = Field(default_factory=list)
    overridden: list[str] = Field(default_factory=list)
    allow: ManagedAllow = Field(default_factory=ManagedAllow)
    automatic_updates: bool | None = None
    channel_pin: str | None = None
    closed: list[str] = Field(default_factory=list)
    #: Remote attach cannot be turned on: pinned off, or the file is broken.
    #: A pin to an address leaves the switch to the person.
    remote_attach_off: bool = False
    #: MCP servers in config.yaml the allow-list refuses (they never start).
    blocked_mcp_servers: list[str] = Field(default_factory=list)
    #: Services model_hosts turned off at load (embeddings, TypeSafe), a sentence each.
    refused: list[str] = Field(default_factory=list)
    #: The model the policy pins as the default, if any.
    active_preset: str | None = None


#: @always status
class ReadAloudInfo(BaseModel):
    """Whether this computer can read a reply aloud (TD-5509).

    ``absent`` offers the download; ``detail`` then says why the last one
    failed, if it did. ``unavailable`` says why there is nothing to offer.
    """

    #: absent: the download can be offered. unavailable: detail says why not.
    status: Literal["absent", "downloading", "ready", "unavailable"] = "unavailable"
    total_bytes: int = 0
    received_bytes: int = 0
    detail: str = ""


#: @always key_required, presets
#: @local remote_devices, remote_bind, remote_port
#: @own this_device_full_trust
#: @guide Onboarding state, and the ack for `set_api_key` / `set_preset` / `set_engine`
#: / `set_tier_slug` / `refresh_model_cards` / `set_skip_all_approvals` /
#: `set_load_global_memory` / `set_coworker` / `set_awake_on_battery` /
#: `set_closed_space` / `set_voice` /
#: `set_cu_indicators` /
#: `set_workspace_pin` / `set_remote_attach` / `rotate_remote_token` / `cancel_pairing`
#: / `remove_remote_device` / `set_mcp_server` / `delete_mcp_server` / `set_mcp_secret`
#: / `delete_mcp_secret` / `set_phone_permission` / `set_judgments` /
#: `set_email_notify`. `in_reply_to` names the Settings form it answers and is null when
#: it was pushed because something else changed: a key that replaces a stored one looks
#: stored either way (TD-5537). `remote_bind` is the bound Tailscale address, never a
#: token. `remote_devices` lists paired devices (id, name, paired_at, last_seen,
#: connected), never a key or its hash (TD-5014), and whether each holds full trust and
#: since when (`full_trust`, `full_trust_since`, TD-5441); `device_trust_newer` says
#: device-trust.yaml is a newer version's. `this_device_full_trust` is set in a paired
#: device's own reply (and in the `setup_state` pushed to it when its trust changes) to
#: whether it holds full trust; a frame sent to every phone at once leaves it out, and
#: the window reads `false`. `tier_cards` is the active preset's stored prices and
#: limits per tier with the last card refresh's outcome (TD-5185). Carries `engine`,
#: `grok_available`, `grok_binary`, `voice_enabled`, and `voice_has_endpoint`.
#: `mcp_servers` is the listed MCP servers (id, transport, command, url, enabled, and
#: `env` / `headers` as name, source, entry and stored presence, TD-5110) — never a
#: secret or a literal value. `speech_enabled` / `speech_ready` are hold-to-talk flags
#: (TD-4701); the speech URL never appears. `judgments_*` echoes the judgment-seam
#: toggles (TD-708 dev). A remote peer (a phone or another computer) gets it without
#: `remote_devices`, `remote_bind` and `remote_port` (TD-5015). `phone_permissions`
#: lists every phone permission as `{enabled, expires_at}`, with an expired grant
#: reading as off; a phone gets it too, so its pages can say why a control is
#: unavailable (TD-5279). `email` is the mail form (enabled, method, host, port,
#: security, username, from_address, password_stored) for TD-3820, TD-4853, and TD-4854;
#: the password never appears. `github` is the connector snapshot (enabled, connected,
#: phase, user code, verification URL, login, message) for TD-4852; tokens and the
#: device code never appear. `microsoft` is the sign-in snapshot (enabled, connected,
#: phase, account, message) for TD-4853; tokens and the authorization code never appear.
#: `google` is the sign-in snapshot (enabled, connected, phase, account, message,
#: client_secret_stored) for TD-4854; the secret, the tokens, and the authorization code
#: never appear. `alert_channels` names the channels an alert would leave on now
#: (`slack`, `ntfy`, `discord`, `telegram`, `email`); empty means none, and an engine
#: that leaves the field out has not said (TD-5507).
class SetupState(DaemonEvent):
    """Response to ``get_setup_state``; also the ack for ``set_api_key`` and
    ``set_preset`` (TD-1101).

    Connection-scoped (like ``session_list``), so its seq is fixed at 1.
    ``has_api_key`` is the first-run signal: no key stored means the wizard
    shows — unless ``key_required`` is False, which says the active preset
    runs entirely on loopback endpoints and will never send a key (TD-1801).
    Defaulting to True keeps a client that ignores the field behaving as it
    did before, so this is an additive field and not a version bump.

    The key is probed in the keychain, never on disk.
    """

    type: Literal["setup_state"] = "setup_state"
    seq: int = 1
    #: The Settings form this answers, as on ``error``, or null: the same event is
    #: pushed when something else changed (TD-5537). An engine from before TD-5537
    #: leaves it out.
    in_reply_to: str | None = None
    has_api_key: bool
    #: The key store is locked, so whether it holds a key cannot be known: ``has_api_key``
    #: is False then, and the key may well be there (TD-5582). Additive, default False.
    key_store_locked: bool = False
    key_required: bool = True
    presets: list[str] = Field(default_factory=list)
    active_preset: str
    #: The active preset's slug per tier, for the settings screen's model section
    #: (TD-1703). ``None`` where a loopback tier leaves its model to discovery (TD-1805)
    #: — the UI shows that as discovered, not as blank. Additive with a default, like
    #: ``key_required``: an older client that ignores it behaves exactly as it did. A
    #: save then cannot pin a model the user left floating.
    tier_slugs: dict[str, str | None] = Field(default_factory=dict)
    #: Model picker: the display name per preset that sets a ``label``, and
    #: the presets that sit under "More models". Additive; an older client
    #: shows every preset by key on the main list.
    preset_labels: dict[str, str] = Field(default_factory=dict)
    more_presets: list[str] = Field(default_factory=list)
    #: TD-5172: the one-line subtitle per preset that sets a ``description``,
    #: the presets listed under "Teams" (tiers on different models), and
    #: whether any model is set up. ``has_model`` False is a first run: the
    #: wizard opens on "Add a model". Additive; an older client ignores them.
    preset_descriptions: dict[str, str] = Field(default_factory=dict)
    team_presets: list[str] = Field(default_factory=list)
    #: TD-5239: the engine of each preset that names one. A preset left out
    #: runs on ``engine``. Additive; an older client shows no mark.
    preset_engines: dict[str, Literal["native", "grok"]] = Field(default_factory=dict)
    #: TD-5236: the picker section of every preset (its own ``group``, else
    #: Grok, Local or API as the daemon reads the entry), the order the
    #: built-in sections come in, and each preset's quick-switch slot, 1 to
    #: 9, for those that have one. Additive; an older client shows one list.
    preset_groups: dict[str, str] = Field(default_factory=dict)
    picker_groups: list[str] = Field(default_factory=list)
    preset_slots: dict[str, int] = Field(default_factory=dict)
    has_model: bool = True
    #: TD-804: skip-all approvals. Additive, default off — an older client
    #: that ignores the field keeps asking, which is the safe read.
    skip_all_approvals: bool = False
    #: TD-5586: this daemon takes ``set_permissions``, so a window can show the choice
    #: beside the message box and on a scheduled job. Older daemons omit it.
    chat_permissions: bool = False
    #: TD-2603: load ``~/.tstdesk/memory/`` after workspace memory.
    #: Additive, default off — off means that directory is never read.
    load_global_memory: bool = False
    #: TD-2905: keep running when the window closes. Additive, default on —
    #: a missing file and an older client that ignores the field stay on.
    coworker_enabled: bool = True
    #: TD-5598: the computer stays awake on battery too while an agent works. Additive;
    #: null from an engine that never keeps it awake.
    awake_on_battery: bool | None = None
    #: TD-5592: commands run in a closed-off space. Additive; null from an engine without it.
    closed_space: bool | None = None
    #: The websites commands reach from there; before it was ever on, what they will be.
    closed_space_websites: list[str] = Field(default_factory=list)
    #: Why it can't be turned on here, as a sentence; empty when it can.
    closed_space_missing: str = ""
    #: TD-3402: Screen-pane glow / agent cursor. Additive, default on.
    cu_glow: bool = True
    cu_agent_cursor: bool = True
    #: TD-3402: sidecar glow on the real display. Additive, default on now
    #: that the ring exists. Hidden for the duration of every screenshot.
    cu_show_on_real_display: bool = True
    #: TD-2806: workspaces pinned on this machine. Not a workspace file.
    pinned_workspaces: list[str] = Field(default_factory=list)
    #: TD-3603: Settings "Allow remote attach". Additive, default off.
    #: ``remote_bind`` is the bound Tailscale address, never a token.
    remote_attach_enabled: bool = False
    remote_bind: str | None = None
    #: TD-5005: the listener port while remote attach is bound, else None.
    remote_port: int | None = None
    #: TD-5014: paired devices. Additive; kept while remote attach is off. Never a token
    #: or its hash.
    remote_devices: list[RemoteDeviceSummary] = Field(default_factory=list)
    #: TD-1717: named keys. Additive; an older client ignores them.
    #: ``stored`` is a keychain probe, never the secret. ``tier_credentials``
    #: is the configured binding (None = unbound). ``tier_loopback`` lets
    #: the model picker offer "no key" only on loopback tiers.
    #: ``credentials[].base_url`` is the key's host (TD-1718).
    credentials: list[CredentialSummary] = Field(default_factory=list)
    tier_credentials: dict[str, str | None] = Field(default_factory=dict)
    tier_loopback: dict[str, bool] = Field(default_factory=dict)
    #: TD-5185: the active preset's stored prices and limits per tier, and
    #: the last model-card refresh. Additive; an older client ignores it.
    tier_cards: dict[str, TierCard] = Field(default_factory=dict)
    #: JOURNEY1-10: the entry's "Brain opens every message" switch.
    brain_every_message: bool = False
    #: Agent engine for new sessions. Additive; older clients ignore it.
    #: grok_available is a PATH probe, never a credential.
    engine: Literal["native", "grok"] = "native"
    grok_available: bool = False
    grok_binary: str | None = None
    #: TD-4701: the dictation switch. Additive, default off. The same bit as
    #: ``speech_enabled`` below (TD-5538). voice_has_endpoint is whether
    #: config.yaml names a transcription URL, never the URL itself.
    voice_enabled: bool = False
    #: Whether config.yaml names a transcription URL, never the URL.
    voice_has_endpoint: bool = False
    #: TD-5509: the speaker button. Additive; None from an older daemon.
    read_aloud: ReadAloudInfo | None = None
    #: TD-4830: computer-use policy. Additive; older clients ignore them.
    cu_enabled: bool = True
    cu_mode: Literal["background", "full_control"] = "background"
    cu_unhide_on_finish: bool = True
    cu_denied_apps: list[str] = Field(default_factory=list)
    #: SECUX2-01: folders whose own instructions load, for Settings' Revoke.
    trusted_folders: list[TrustedFolder] = Field(default_factory=list)
    #: UPGRADE-02: config.yaml keys this version does not know, ignored at load
    #: (a newer version's setting, or a typo). Dotted paths.
    config_unknown_keys: list[str] = Field(default_factory=list)
    #: TD-5399: a newer version's unknown safety setting closed a section;
    #: one sentence each, naming the key and the effect.
    config_fail_closed: list[str] = Field(default_factory=list)
    #: UPGRADE-02: a newer version wrote this data folder (its version), so
    #: this one runs read-only and changes nothing in it. None: not so.
    data_written_by: str | None = None
    #: TD-5419: the machine policy file, when there is one. None: none.
    managed: ManagedState | None = None
    #: CU-20: why the policy file could not be trusted (it reads as Off), or None.
    cu_policy_damaged: str | None = None

    #: SETMODEL-04: config.yaml did not load at start. The loader's message,
    #: and what the daemon runs on instead ("last_good" or "defaults").
    config_error: str | None = None
    #: What the daemon runs on meanwhile.
    config_running_on: Literal["last_good", "defaults"] | None = None
    #: TD-5542: config.yaml was missing at start, and its last working copy was put back.
    config_put_back: bool = False
    #: TD-708/709/710/711 (dev): judgment-seam toggles. Additive; the
    #: defaults match the shipped config (everything off), so an older
    #: client that ignores them reads the product as unchanged.
    judgments_verification: bool = False
    judgments_semantic_breaker: bool = False
    judgments_candidate_selection: bool = False
    judgments_confidence_threshold: float = 0.6
    judgments_max_state_chars: int = 2000
    #: The configured connector, its keychain credential id, and whether
    #: that key is actually stored — a presence probe, never the secret.
    judgments_backend: Literal["worker", "typesafe"] = "worker"
    judgments_typesafe_credential: str = "typesafe"
    judgments_typesafe_key_stored: bool = False
    #: TD-4403: listed MCP servers. Additive, default empty. Never a secret;
    #: env and headers are names only (TD-5110). An older client ignores it.
    mcp_servers: list[McpServerSummary] = Field(default_factory=list)
    #: TD-5279: what a paired phone may change, by capability. Every known
    #: capability is listed, on or off. A phone reads it too, so its pages
    #: can say why a control is unavailable. Additive, default empty.
    phone_permissions: dict[str, PhonePermissionState] = Field(default_factory=dict)
    #: UPGRADE-02: phone-permissions.yaml was saved by a newer TST Desk, so
    #: every permission reads as off and none can be changed here.
    phone_permissions_newer: bool = False
    #: TD-5441: device-trust.yaml was saved by a newer TST Desk, so no device
    #: holds full trust here and none can be given it.
    device_trust_newer: bool = False
    #: TD-5441: whether the paired device reading this holds full trust, so its pages
    #: open what it may now change. Set for a remote peer's own reply only; the
    #: computer's window is no device and reads False. Absent from a frame sent to every
    #: phone at once.
    this_device_full_trust: bool = False
    #: TD-4701: hold-to-talk. Additive, default off. ``speech_ready`` is
    #: enabled plus a configured base_url — the URL itself never leaves
    #: the daemon. An older client ignores both fields.
    speech_enabled: bool = False
    speech_ready: bool = False
    #: TD-3820: SMTP settings. Additive. ``password_stored`` is a presence
    #: probe — the password itself never leaves the keychain.
    email: EmailNotifyState = Field(default_factory=EmailNotifyState)
    #: TD-4852: GitHub connector. Additive. No token, no device code.
    github: GithubConnectorState = Field(default_factory=GithubConnectorState)
    #: TD-4853: Microsoft sign-in for email. Additive. No token, no auth code.
    microsoft: MicrosoftConnectorState = Field(default_factory=MicrosoftConnectorState)
    #: TD-4854: Google sign-in for email. Additive. No token, no secret, no auth code.
    google: GoogleConnectorState = Field(default_factory=GoogleConnectorState)
    #: TD-5507: the channels an alert would leave on now. Additive: an engine
    #: that omits it said nothing, which is not the same as an empty list.
    alert_channels: list[AlertChannel] = Field(default_factory=list)


#: @guide Reply to `start_pairing`: the code (and `ABCD-2345` display form), host, port,
#: desktop name, the `tstdesk://pair` link, a QR of it as standalone SVG, and when it
#: expires (TD-5014).
class PairingCode(DaemonEvent):
    """Reply to ``start_pairing`` (TD-5014). Connection-scoped; loopback only.

    ``code`` is 8 Crockford base32 characters, ``display_code`` the same
    as ``ABCD-2345``. ``link`` is ``tstdesk://pair?h=&p=&c=&n=`` and
    ``qr_svg`` a standalone black-on-white ``<svg>`` of that link.
    ``expires_at`` is ``YYYY-MM-DDTHH:MM:SSZ``, 10 minutes after the start.

    Seq is fixed at 1. The code lives in the daemon's memory and the pairing
    dialog only, and ``qr_svg`` is shown as an image, never as markup.
    """

    type: Literal["pairing_code"] = "pairing_code"
    seq: int = 1
    code: str
    display_code: str
    host: str
    port: int
    desktop_name: str
    link: str
    qr_svg: str
    expires_at: str


class McpImportValue(BaseModel):
    """One env var or header in an import preview (TD-5253). Never its value."""

    name: str
    target: Literal["env", "header"]
    #: ``keychain``: stored as a secret. ``literal``: written to config.yaml
    #: (short, and not named like a secret). ``needs_input``: type it.
    disposition: Literal["keychain", "literal", "needs_input"]
    reason: str = ""


#: @always transport, command, url, off_box, exists, values, not_imported, notes,
#: refused
class McpImportServer(BaseModel):
    """One server an import preview found (TD-5253)."""

    source_name: str
    id: str
    transport: Literal["stdio", "http"] = "stdio"
    command: list[str] = Field(default_factory=list)
    url: str = ""
    #: On another machine: importing needs the person's explicit tick.
    off_box: bool = False
    #: An id already listed; give it another before importing.
    exists: bool = False
    values: list[McpImportValue] = Field(default_factory=list)
    #: Keys of the snippet that are left out, such as ``envFile`` or ``cwd``.
    not_imported: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    #: Why this server cannot be imported; empty when it can.
    refused: str = ""


#: @always servers, error
#: @guide Reply to `preview_mcp_import`: per server its proposed `id`, `transport`,
#: `command` or `url`, `off_box`, `exists`, `refused` (why it cannot be imported),
#: `not_imported` keys, `notes`, and per value its `name`, `target` and `disposition`
#: (`keychain`, `literal`, `needs_input`). Never a value. `error` is set when the text
#: could not be read, with a position and not the text (TD-5253).
class McpImportPreview(DaemonEvent):
    """Reply to ``preview_mcp_import`` (TD-5253). Connection-scoped, seq 1.

    ``error`` is set, and ``servers`` empty, when the text could not be
    read; it gives a position, never the text.
    """

    type: Literal["mcp_import_preview"] = "mcp_import_preview"
    seq: int = 1
    servers: list[McpImportServer] = Field(default_factory=list)
    error: str = ""


#: @guide A phone redeemed the code. Carries that device's summary (never its key). Sent
#: to the computer's own loopback windows only (TD-5014).
class PairingCompleted(DaemonEvent):
    """A phone redeemed the code (TD-5014). Broadcast to loopback clients only.

    Seq is fixed at 1.
    """

    type: Literal["pairing_completed"] = "pairing_completed"
    seq: int = 1
    device: RemoteDeviceSummary


#: @guide A paired phone used a phone permission: `device_name`, `capability` and a
#: one-sentence `summary` (for an MCP server the command or address; for a value its
#: name, never the value). Sent to the computer's own loopback windows only, each time
#: (TD-5279).
class PhoneChange(DaemonEvent):
    """A paired phone used a phone permission (TD-5279).

    Broadcast to loopback clients only, each time: the person at the
    computer is told what a phone changed and which phone. ``summary`` is
    one sentence without the device's name. Connection-scoped, seq 1.
    """

    type: Literal["phone_change"] = "phone_change"
    seq: int = 1
    device_name: str
    capability: str
    summary: str


#: @guide A timed phone permission ran out: `capability`, `label` (its Settings name)
#: and `expired_at`. Sent once per grant when the daemon's expiry timer fires, to the
#: computer's own windows only, never a phone or another computer; a grant switched off
#: by hand sends none. The policy already refuses at the expiry instant; this is how the
#: computer is told (TD-5302).
class PhonePermissionLapsed(DaemonEvent):
    """A timed phone permission ran out (TD-5302).

    Broadcast to loopback clients only, once per grant, when the daemon's
    expiry timer fires. The policy already refuses at the expiry instant;
    this tells the person at the computer that it happened. ``label`` is
    the permission's name as Settings shows it. Connection-scoped, seq 1.
    """

    type: Literal["phone_permission_lapsed"] = "phone_permission_lapsed"
    seq: int = 1
    capability: str
    label: str
    expired_at: str


#: A paired computer's link, as the hub reports it (TD-5015).
MachineStatus = Literal["connected", "connecting", "unreachable", "refused", "locked", "outdated"]


#: @always host, port, last_seen, same_computer, detail
class MachineSummary(BaseModel):
    """One paired computer as a viewer may see it (TD-5015). Never a key or a code.

    ``id`` is this hub's handle (``mch_`` + 12 hex), the suffix of every
    bridged session id. ``host`` and ``port`` are None for phones.
    ``same_computer`` is a self-pair (the other end has this daemon's
    own ``machine_id``). ``detail`` says why a computer is not connected.
    """

    id: str
    name: str
    host: str | None = None
    port: int | None = None
    status: MachineStatus
    last_seen: str | None = None
    paired_at: str
    #: The link reaches this daemon itself (machine_id equality): a self-pair.
    same_computer: bool = False
    detail: str | None = None


#: @always machines
#: @guide The paired computers: id, name, host, port, `status` (`connected`,
#: `connecting`, `unreachable`, `refused`, `locked`, `outdated`), last seen, paired at,
#: `same_computer` for a self-pair, and a `detail` line. Never a key. The reply to the
#: four machine verbs, and pushed to viewers when one changes; never sent to a machine
#: peer (TD-5015).
class MachineList(DaemonEvent):
    """The paired computers (TD-5015). Connection-scoped.

    The reply to the four machine verbs, and pushed to viewers when one
    changes. Never sent to a machine peer or a non-viewer remote peer.
    """

    type: Literal["machine_list"] = "machine_list"
    seq: int = 1
    machines: list[MachineSummary] = Field(default_factory=list)


#: The phone's alerts, by what happened: somebody has to answer or look, the work ended
#: in an error, it ended, or a first version can be looked at (once per job).
AlertKind = Literal["needs_you", "failed", "ended", "first_version"]


#: @always text, can_approve, can_deny
class AlertCard(BaseModel):
    """One alert as a phone shows it (TD-5599)."""

    #: A phone shows each one once, and names it in ``alert_seen``. Fresh for each alert but
    #: a question's: that keeps its own when the engine starts anew and asks it again.
    id: str
    kind: AlertKind
    title: str
    #: One sentence, or for an approval the call itself. Empty when the title says all.
    text: str = ""
    session_id: str
    #: What the chat is called, for the small line beside the app's name. None: it has no
    #: name yet.
    chat_name: str | None = None
    #: The parked call it waits for (an approval, a question or a plan). None: it waits
    #: for nobody, as an ending.
    tool_call_id: str | None = None
    #: Whether Approve may stand on the alert: only where its text shows the whole call,
    #: and never for a class C one.
    can_approve: bool = False
    can_deny: bool = False
    #: It tells of what still is so: a parked call, a pause, a wait for the model server.
    #: Each ``alerts`` names it, seen or not, so one that is missing there is over.
    open: bool = False


#: @window no
#: @guide Everything that is open for a paired phone, on its alert connection only
#: (TD-5599): the approvals, questions and plans that wait, the chats that are paused or
#: wait for their model server, and each chat's newest ending that this phone has not
#: named in `alert_seen`. Sent once, after `hello_ack` and any `alert_over` the phone may
#: have missed; when the engine has just started, as soon as it has looked which chats go
#: on. An alert with `open` that the phone shows and this list does not name is over. One
#: without it is news, and the list ends none.
class Alerts(DaemonEvent):
    """All open alerts, when a phone's alert connection begins (TD-5599)."""

    type: Literal["alerts"] = "alerts"
    seq: int = 1
    alerts: list[AlertCard]


#: @window no
#: @always text, can_approve, can_deny
#: @guide One new alert, on a paired phone's alert connection only (TD-5599): `kind`
#: (`needs_you`, `failed`, `ended`, `first_version`), the title and one sentence, the
#: chat and its name, the parked call it waits for, whether Approve and Deny may stand on
#: it, and whether it tells of something that still is so (`open`). The phone answers with
#: plain `approve` and `deny`, on the same connection.
class Alert(DaemonEvent):
    """One new alert for a phone (TD-5599). The fields are :class:`AlertCard`'s."""

    type: Literal["alert"] = "alert"
    seq: int = 1
    id: str
    kind: AlertKind
    title: str
    text: str = ""
    session_id: str
    chat_name: str | None = None
    tool_call_id: str | None = None
    can_approve: bool = False
    can_deny: bool = False
    open: bool = False


#: @window no
#: @guide An alert is over, on a paired phone's alert connection only (TD-5599): `how`
#: is `approved`, `denied`, or `over` for one that nobody answered (stopped, timed out,
#: the chat is gone) or that waits no longer. `text` says it in one sentence, for a
#: phone whose own press came too late.
class AlertOver(DaemonEvent):
    """An alert waits for nobody any more (TD-5599)."""

    type: Literal["alert_over"] = "alert_over"
    seq: int = 1
    id: str
    how: Literal["approved", "denied", "over"]
    text: str


#: @window no
#: @always running, paused, awaiting_approval, hold_until
#: @guide Reply to `drain`, to that connection only: `drained` (no turn open at all),
#: the session ids still `running`, `paused` for the person (a cap, TD-5155) or in
#: `awaiting_approval` (ids only), and `hold_until` (null once released) (TD-5023). Only
#: `running` turns can finish by themselves; `tst drain` exits 0 when none is left unless
#: `--strict`.
class DrainResult(DaemonEvent):
    """The answer to ``drain`` (TD-5023). Connection-scoped.

    ``drained`` is true when no turn on this computer is still open.
    ``running``, ``paused`` and ``awaiting_approval`` are session ids and
    nothing else. Only ``running`` turns are still working; a turn paused
    for the person (a cap, TD-5155) or parked on an
    approval is waiting on the user, so it is listed, not waited on.
    ``hold_until`` is when new turns are taken again (ISO 8601 UTC), or
    None when no hold is up.

    Seq is fixed at 1. Absent from the window's ``DaemonEventUnion``: only the
    connection that sent ``drain`` gets one, and the window never sends it.
    """

    type: Literal["drain_result"] = "drain_result"
    seq: int = 1
    drained: bool
    running: list[str] = Field(default_factory=list)
    #: Turns paused for the person (a cap): waiting on the user, not
    #: working (TD-5155).
    paused: list[str] = Field(default_factory=list)
    awaiting_approval: list[str] = Field(default_factory=list)
    hold_until: str | None = None


class GrokCommand(BaseModel):
    """One slash command advertised by the Grok ACP agent."""

    name: str
    description: str = ""


#: @always commands
#: @guide Slash commands the Grok ACP agent advertised.
class GrokCommands(DaemonEvent):
    """Slash commands the live Grok session advertised."""

    type: Literal["grok_commands"] = "grok_commands"
    session_id: str
    commands: list[GrokCommand] = Field(default_factory=list)


class GrokPlanEntry(BaseModel):
    content: str
    status: str = "pending"


#: @guide Plan-mode markdown and entries from ACP `plan` updates.
class GrokPlan(DaemonEvent):
    """Plan mode document / entries from ACP ``plan`` updates."""

    type: Literal["grok_plan"] = "grok_plan"
    session_id: str
    markdown: str = ""
    entries: list[GrokPlanEntry] = Field(default_factory=list)


#: @guide Current Grok ACP mode, the advertised set, and optional `model` the CLI is
#: using.
class GrokMode(DaemonEvent):
    """Current Grok ACP session mode and the advertised set."""

    type: Literal["grok_mode"] = "grok_mode"
    session_id: str
    mode: str
    modes: list[str] = Field(default_factory=list)
    #: Model the Grok CLI is using for this session. Additive; older clients ignore it.
    #: None until ACP or Grok's config names one — never a guessed slug. Older daemons
    #: omit it.
    model: str | None = None


#: @guide A workspace media file or loopback URL to show in Preview.
class GrokPreview(DaemonEvent):
    """A media file or loopback URL the Grok engine wants shown."""

    type: Literal["grok_preview"] = "grok_preview"
    session_id: str
    kind: Literal["image", "video", "html", "pdf", "url"]
    path: str | None = None
    url: str | None = None
    title: str = ""


class GrokSessionEntry(BaseModel):
    id: str
    title: str
    cwd: str = ""
    updated_at: str = ""


#: @always sessions
#: @guide TUI sessions under `~/.grok/sessions`.
class GrokSessionList(DaemonEvent):
    """TUI sessions on disk under ``~/.grok/sessions``."""

    type: Literal["grok_session_list"] = "grok_session_list"
    seq: int = 1
    sessions: list[GrokSessionEntry] = Field(default_factory=list)


class GrokExtension(BaseModel):
    kind: Literal["mcp", "skill", "plugin"]
    name: str
    detail: str = ""


#: @always items
#: @guide Read-only MCP / skills / plugins from `~/.grok`. Never secrets.
class GrokExtensions(DaemonEvent):
    """Read-only catalog of Grok CLI extensions. Never secrets."""

    type: Literal["grok_extensions"] = "grok_extensions"
    seq: int = 1
    items: list[GrokExtension] = Field(default_factory=list)


#: @guide The result of a key probe. `credential` echoes the request's, so Settings →
#: API keys shows the verdict on that key's row; null when the request named none
#: (TD-5200). Sent within 20 s (`KEY_TEST_LIMIT_S`): a server that has not answered by
#: then is reported as no answer. Replies come in request order, and the window ties
#: each verdict to its request by that order, which also places an older daemon's
#: unnamed verdict. Never carries the key.
class ApiKeyValidated(DaemonEvent):
    """Response to ``validate_api_key`` (TD-1101).

    ``detail`` carries the actionable failure text on failure (already
    redacted at the provider boundary); on success it says which keychain
    account was checked, never the key.

    ``credential`` echoes the request's ``credential`` (TD-5200), so
    Settings shows the verdict on the row of the key that was tested and
    never on another. None when the request named no key, as the first-run
    check of a typed key does.

    The check is a one-token live probe.
    """

    type: Literal["api_key_validated"] = "api_key_validated"
    seq: int = 1
    ok: bool
    detail: str
    #: TD-5200: the request's credential, echoed so Settings shows the verdict on that
    #: key's row. Null when the request named none (first-run check).
    credential: str | None = None


class EndpointModel(BaseModel):
    """One row of a server's ``/v1/models`` (TD-5172).

    ``context_window`` and the per-million prices are filled only when the
    server reports them (``context_length``/``max_model_len``, ``pricing``).
    ``cache_read_price`` and ``max_output_tokens`` likewise (TD-5185), from
    ``pricing.input_cache_read`` and ``top_provider.max_completion_tokens``.

    ``served_window`` is the window the server was started with, as opposed
    to the model's ceiling (TD-5189): vLLM's ``max_model_len``, llama.cpp's
    ``meta.n_ctx``, or a LiteLLM gateway's ``model_info.max_input_tokens``.
    When set, ``context_window`` equals it.

    ``vision`` is whether the server says the model reads images (TD-5435),
    ``None`` when it does not say. Additive.

    ``cache_write_price`` is from ``pricing.input_cache_write`` (TD-5526).
    Additive.
    """

    id: str
    context_window: int | None = None
    #: TD-5189: the window the server was started with, when it says so.
    served_window: int | None = None
    input_price: float | None = None
    output_price: float | None = None
    #: TD-5185: pricing.input_cache_read and top_provider.max_completion_tokens.
    cache_read_price: float | None = None
    #: TD-5526: pricing.input_cache_write.
    cache_write_price: float | None = None
    max_output_tokens: int | None = None
    #: TD-5435: whether the server says the model reads images; null when it does not
    #: say.
    vision: bool | None = None


#: @always models
#: @guide A server's model list for "Add a model", or why it could not be read. Never
#: carries the key.
class EndpointModels(DaemonEvent):
    """Reply to ``list_endpoint_models`` (TD-5172).

    ``error`` is set on failure, in plain text for the user. The key never appears.
    """

    type: Literal["endpoint_models"] = "endpoint_models"
    seq: int = 1
    base_url: str
    models: list[EndpointModel] = Field(default_factory=list)
    error: str | None = None


class LocalServer(BaseModel):
    """A server on this computer that answered with a model list (TD-5180)."""

    name: str
    base_url: str
    models: list[EndpointModel]


#: @always servers, checked
#: @guide The servers on this computer that answered `scan_local_servers` with models,
#: in config order, and every URL asked.
class LocalServers(DaemonEvent):
    """Reply to ``scan_local_servers`` (TD-5180).

    ``servers`` holds the ones that answered with at least one model, in
    config order; ``checked`` is every URL asked, so "nothing found" can say
    where it looked. An empty ``checked`` means the config lists none.
    """

    type: Literal["local_servers"] = "local_servers"
    seq: int = 1
    servers: list[LocalServer] = Field(default_factory=list)
    checked: list[str] = Field(default_factory=list)


#: @always command
class WindowFix(BaseModel):
    """One step that gives the model a larger window (TD-5518)."""

    text: str
    command: str = ""


#: @always note, warning, fixes
class TestedWindow(BaseModel):
    """What Ollama says the tested model holds (TD-5518).

    ``tokens`` is the window a chat gets. ``note`` says what the app changed
    to get there. ``warning`` is empty when the window is large enough;
    otherwise it says so, and ``fixes`` holds what the person can do.
    """

    __test__ = False  # a message, not a pytest class

    tokens: int
    note: str = ""
    warning: str = ""
    fixes: list[WindowFix] = Field(default_factory=list)


#: @always reply, detail
#: @guide The result of `test_model`: the reply, or what went wrong. `left_out` lists
#: the settings the model's server refused, which are no longer sent to it. `window` is
#: what Ollama says the model holds, what TST Desk changed to raise it, and, when it is
#: too small, a warning with the steps that fix it; null for a server that does not say.
class ModelTested(DaemonEvent):
    """Reply to ``test_model`` (TD-5172): the model's answer, or why it failed."""

    type: Literal["model_tested"] = "model_tested"
    seq: int = 1
    preset: str
    ok: bool
    reply: str = ""
    detail: str = ""
    #: TD-5516: settings the model's server refused, so requests go without them.
    left_out: list[str] = Field(default_factory=list)
    #: TD-5518: null when the server does not say what it holds.
    window: TestedWindow | None = None


#: @guide Reply to `get_preset_roles` (TD-5241): for preset `preset`, the four maps
#: `setup_state` carries for the active one: `tier_slugs`, `tier_credentials`,
#: `tier_loopback` and `tier_cards`. All empty for a preset with no tiers (TD-5239).
#: Never a key's value.
class PresetRoles(DaemonEvent):
    """Reply to ``get_preset_roles`` (TD-5241): one entry's roles.

    The same four maps ``setup_state`` carries for the active entry, for
    entry ``preset``: each role's model, its bound key, whether it is
    served on this computer, and its stored numbers. All empty for an
    entry with no roles (the Grok engine, TD-5239). Never a key's value.
    """

    type: Literal["preset_roles"] = "preset_roles"
    seq: int = 1
    preset: str
    tier_slugs: dict[str, str | None] = Field(default_factory=dict)
    tier_credentials: dict[str, str | None] = Field(default_factory=dict)
    tier_loopback: dict[str, bool] = Field(default_factory=dict)
    tier_cards: dict[str, TierCard] = Field(default_factory=dict)
    #: JOURNEY1-10: the entry's "Brain opens every message" switch.
    brain_every_message: bool = False


class PresetReady(BaseModel):
    """Whether one catalog entry can run right now (TD-5240)."""

    preset: str
    #: ``no_grok``: on the Grok engine and the CLI is not found. ``no_key``:
    #: a role's key is not in the keychain. ``server_down``: a role is served
    #: on this computer and nothing answers there.
    status: Literal["ready", "no_key", "server_down", "no_grok"]
    #: One sentence for the picker's row. Empty when ready. Never a key, and
    #: of a URL only the host and port.
    detail: str = ""


#: @always rows
#: @guide Reply to `check_presets` (TD-5240): one row per catalog preset with `status`
#: (`ready`, `no_key`, `server_down` or `no_grok`) and one sentence of `detail` for the
#: picker's row. The detail names a key by its display name and a server by host and
#: port only.
class PresetReadiness(DaemonEvent):
    """Reply to ``check_presets`` (TD-5240): one row per catalog entry."""

    type: Literal["preset_readiness"] = "preset_readiness"
    seq: int = 1
    rows: list[PresetReady] = Field(default_factory=list)


#: @always defs, values, set_paths, locked_paths, defaults, version, file, edit
#: @guide Reply to `get_config_editor` and `restore_last_good_config`, and the ack of
#: each config edit (TD-5203). `defs` (every config model and its fields: kind, bounds,
#: choices, default, description, unit) and `defaults` (reset values by JSON-encoded
#: path) come on those two replies only; an edit's ack leaves both empty.
#: `loaded_changes`: changes made to the file outside the app were loaded for this
#: answer (TD-5536). `values` is the effective config with each `secrets` map's values
#: replaced by where they live (`keychain` or `config`), never the value, and a password
#: in a URL masked. `set_paths` lists every key path the file sets, and `locked_paths`
#: each one it writes through a YAML anchor, alias or merge (those, and the keys under
#: them, are edited in the file by hand); `version` identifies its bytes; `edit` names
#: the edit acknowledged.
class ConfigEditor(DaemonEvent):
    """Settings → Configuration's view of config.yaml (TD-5203).

    ``defs`` describes every config model; ``root`` is the top one.
    ``values`` is the effective config as the daemon would load the file
    now, with every ``secrets`` map's values replaced by where each lives
    (``keychain`` or ``config``), never the value. ``set_paths`` lists every
    key path the file itself sets, and ``locked_paths`` every one it writes
    through a YAML anchor, alias or merge: those, and every key under them,
    are edited in the file by hand. ``defaults`` holds the reset value of
    each key at a fixed place, by JSON-encoded path. ``version`` identifies
    the file's bytes; ``edit`` names the edit this event acknowledges.
    ``loaded_changes``: the file had been changed outside the app, and the
    daemon runs on those changes since this event (TD-5536).

    ``defs`` and ``defaults`` come on the reply to ``get_config_editor`` only:
    an edit's ack leaves both empty, and the window keeps what it has.
    """

    type: Literal["config_editor"] = "config_editor"
    seq: int = 1
    root: str
    defs: dict[str, ConfigModelDef] = Field(default_factory=dict)
    values: dict[str, JsonValue] = Field(default_factory=dict)
    #: Every key path the file itself sets.
    set_paths: list[list[str | int]] = Field(default_factory=list)
    #: Paths written through a YAML anchor, alias or merge. They, and every key under
    #: them, are edited in the file by hand.
    locked_paths: list[list[str | int]] = Field(default_factory=list)
    #: TD-5419: keys the machine policy pins (each with everything under it),
    #: shown disabled with ``managed_note``; an edit of one is refused.
    managed_paths: list[list[str | int]] = Field(default_factory=list)
    managed_note: str = ""
    #: Reset value of each key at a fixed place, by JSON.stringify(path).
    defaults: dict[str, JsonValue] = Field(default_factory=dict)
    version: str = ""
    file: str = ""
    edit: ConfigEdit | None = None
    #: The file had been changed outside the app; those changes are in use since this
    #: event (TD-5536).
    loaded_changes: bool = False


ConfigRejectCode = Literal[
    "invalid", "not_editable", "secret", "stale", "not_found", "write_failed", "managed"
]


#: @always path
#: @guide A config edit that was not written: `code` (`invalid`, `not_editable`,
#: `secret`, `stale`, `not_found`, `write_failed`) and a message for the field at
#: `path`, never echoing the value. The file is untouched (TD-5203).
class ConfigValueRejected(DaemonEvent):
    """A Settings → Configuration edit that was not written (TD-5203).

    The file is untouched. ``message`` says why in words for the field it
    names; it never echoes the value that was sent.
    """

    type: Literal["config_value_rejected"] = "config_value_rejected"
    seq: int = 1
    action: Literal["set", "reset"]
    path: list[str | int] = Field(default_factory=list)
    code: ConfigRejectCode
    message: str


class DiagnosticCheck(BaseModel):
    """One doctor check (TD-1104).

    ``skip`` means the check did not apply (no key to validate, no
    workspace open) — it is not a failure and should not alarm.  ``fix``
    is the concrete remedy; present exactly when status is ``fail``.
    ``warn`` (TD-5279) is a setting that works as chosen and is worth
    knowing about, such as a phone permission left on.
    """

    name: str
    status: Literal["ok", "fail", "skip", "warn"]
    detail: str
    fix: str | None = None


#: @always checks
#: @guide Doctor results: one row per check, with a fix when it failed. The `skills` row
#: names each skill's ignored frontmatter keys (TD-5107). The `closed_space` row is the
#: closed-off space's backend and level, probed afresh: `ok` full, `warn` partial with its gaps,
#: `skip` when it cannot run here (TD-5294). The `audit` row is the audit log's chain
#: check (TD-5420): `ok` intact with the key in the OS keychain, `warn` when the key is
#: the data folder's `audit.key` ("integrity key not in the OS keychain") or writes are
#: waiting to be retried, `fail` naming the first bad table and row, when rows are
#: unsigned or could not be checked (their key is not here, or `audit.db` could not be
#: read for the check, as when another program holds it locked: they cannot be vouched
#: for), when writes were lost, or when an `audit.db` was set aside because its
#: structure changed or SQLite could not read it (naming each kept file, until
#: `audit.tampered.json` is deleted).
class DiagnosticsReport(DaemonEvent):
    """Doctor results (TD-1104), answering ``run_diagnostics``.

    Connection-scoped like ``setup_state``: the report describes the
    machine, not a session.
    """

    type: Literal["diagnostics_report"] = "diagnostics_report"
    seq: int = 1
    checks: list[DiagnosticCheck] = Field(default_factory=list)


#: @always classifier_cost
class UsageRollup(BaseModel):
    """One bucket's spend on one tier (TD-1706).

    ``key`` is a session id, an ISO day, or the ISO day the week opened
    on, depending on ``bucket``.  Classifier spend (TD-703) stays on its
    own field here exactly as it does in the store — folding it into
    ``cost`` would make the view disagree with the title-bar meter.
    """

    bucket: Literal["session", "day", "week"]
    key: str
    tier: str
    prompt_tokens: int = Field(ge=0)
    cached_prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    cost: float = Field(ge=0)
    classifier_cost: float = Field(default=0.0, ge=0)


#: @always files
#: @guide The folder trust card's own text, for this computer's window only (TD-5401):
#: each file's raw text, unmasked (audit of 0.5.12), and `marks` where it has a value
#: the log redactor would mask. Trust (`decide_folder_trust`) is accepted only from a
#: window that asked for it with the `local_card` hello feature. Written straight to a
#: loopback window's connection after the card's `boundary_update`; never logged, saved,
#: or sent to a phone, another computer or a model.
class FolderTrustLocal(DaemonEvent):
    """The folder trust card's own text, for this computer's window only (TD-5401).

    Sent straight to a loopback window's connection, never logged, saved, or
    sent to a phone or another computer. The card's ``boundary_update`` copy
    carries the log redactor's text everywhere else.

    The window keeps it in memory only.
    """

    type: Literal["folder_trust_local"] = "folder_trust_local"
    seq: int = 1
    session_id: str
    files: list[FolderTrustLocalFile] = Field(default_factory=list)


#: @guide A stretch of an attach's replay in one message (TD-5578), to a hello with
#: `"replay_events"`: `events` in the log's order, each as the log has it, except that
#: pieces of one text that follow each other (an answer's, its thinking's, a command's
#: output) are one event with the whole text, the first piece's `ts` and the last one's
#: `seq`. So an event stands for every number after the one before it, and the message
#: for all from `first_seq` to `seq`. Any other client gets each event by itself.
class ReplayEvents(DaemonEvent):
    """A stretch of an attach's replay in one message (TD-5578).

    A chat's log holds thousands of events, nearly all of them pieces of
    answers. One frame for each took the engine half a second, in which every
    other chat waited. Sent straight to an attaching connection whose hello
    asked for ``"replay_events"``, never logged; anyone else gets the events
    one by one.

    ``first_seq`` is the first number the message stands for and ``seq`` the
    last. There is no hole in between: where the log has one, a new message
    begins, so the client sees it as it always did.
    """

    type: Literal["replay_events"] = "replay_events"
    session_id: str
    first_seq: int = Field(gt=0)
    #: Session events (any of them), in the order of the log.
    events: list[dict[str, Any]]


#: @guide An attach's replay is over and what follows is live (TD-5411); `seq` is the
#: last event replayed. Written straight to an attaching connection that asked for it
#: with the `replay_done` hello feature, never logged. The window announces "Reply
#: ready" to a screen reader only for a turn that ends after it. `message_ids: true`
#: says the daemon that owns the session knows message ids, which `hello_ack` can say
#: only for the hub (TD-5508).
class ReplayDone(DaemonEvent):
    """An attach's replay is over: what follows on this connection is live (TD-5411).

    Sent straight to the attaching connection after the replayed events,
    never logged. ``seq`` is the last one replayed. The window tells a
    screen reader that a reply is ready only for a turn that ends after it,
    so opening an old chat says nothing.

    ``message_ids`` (TD-5508): the daemon that runs this chat knows a
    message it already has by its ``message_id``, so a window may now send
    again what this replay did not confirm. On this event because the chat
    may be on another computer, whose version is its own. False (absent)
    from an older daemon, which would run a second copy as a new message.
    """

    type: Literal["replay_done"] = "replay_done"
    session_id: str
    #: TD-5508: the daemon that owns this chat knows message ids. It can be another
    #: computer's, older than the one this window talks to.
    message_ids: bool = False


#: @guide Where the backup would go, its size, the free space there, and which version
#: wrote the data (TD-5399).
class DataBackupPlan(DaemonEvent):
    """Where the backup would go, its size, and the free space there (TD-5399)."""

    type: Literal["data_backup_plan"] = "data_backup_plan"
    seq: int = 1
    target: str
    files: int
    size_bytes: int
    free_bytes: int
    enough_space: bool
    written_by: str


#: @guide The backup's result: `ok`, where it went, files and bytes copied, and why it
#: failed (TD-5399).
class DataBackupDone(DaemonEvent):
    """The backup's result; on success, restart to carry on (TD-5399)."""

    type: Literal["data_backup_done"] = "data_backup_done"
    seq: int = 1
    ok: bool
    target: str
    files: int
    size_bytes: int
    error: str = ""


#: @guide What undo takes on the disk for all projects together, and with `freed_bytes`
#: how much `free_up_undo` just gave back (TD-5585).
class UndoSize(DaemonEvent):
    """What undo takes on the disk, and what was just freed (TD-5585). This connection only."""

    type: Literal["undo_size"] = "undo_size"
    seq: int = 1
    size_bytes: int
    freed_bytes: int | None = None


#: @guide The port that leads to the server `reach_server` asked for (TD-5592). `at` is null
#: when the chat has no server of that port in a closed-off space: then the port as it is.
class ServerReached(DaemonEvent):
    """The port of this computer for a server in the chat's space. This connection only."""

    type: Literal["server_reached"] = "server_reached"
    seq: int = 1
    session_id: str
    port: int
    at: int | None = None


#: @always rows
#: @guide The rollups `get_usage` asked for, bucketed and broken out by tier (TD-1706).
class UsageReport(DaemonEvent):
    """Response to ``get_usage`` (TD-1706): every bucket, split by tier.

    Connection-scoped like ``diagnostics_report``, so its seq is fixed at
    1 — the audit database is a fact about the machine, not about any one
    session's event log.  All three buckets ride one message because the
    view switches between them locally and a round trip per tab would
    show stale numbers next to fresh ones.
    """

    type: Literal["usage_report"] = "usage_report"
    seq: int = 1
    rows: list[UsageRollup] = Field(default_factory=list)


#: @guide Where `export_usage` wrote, and how many rows (TD-1706).
class UsageExported(DaemonEvent):
    """Response to ``export_usage`` (TD-1706): where the file landed.

    ``rows`` is the model-call record count written, so the client can
    say "42 calls" rather than claim success over an empty file.
    """

    type: Literal["usage_exported"] = "usage_exported"
    seq: int = 1
    format: Literal["jsonl", "csv"]
    path: str
    rows: int = Field(ge=0)


#: @always rows, next_cursor, cursor, chain, sources
#: @guide One page of `get_audit_rows`, newest first by (time, file, kind, id): `rows`,
#: `next_cursor` (none on the last page), the request's `cursor` echoed, the files read
#: (`sources`) and, on the first page only, `chain`: the hash chain check (`ok`,
#: `broken` with `first_bad`, `unsigned`, `unchecked`) in Doctor's words, with
#: `checked_sources` (audit.db) and `unchecked_sources` (every other file the rows came
#: from; with any, never `ok`) (TD-5421). Each row: `source`, `kind` (`tool_call`,
#: `approval`, `decision`, `judgment`, `hook_run`, `network_egress`, `model_call`),
#: `id`, `ts`, `session_id`, `tool`, `decision_class`, `decision` (the outcome),
#: `allowed_by` (the shell allow list entries that let a tool call run),
#: `approval_outcome`, `approver_kind`, `approver` and `approval_ts` (a tool call's
#: approval, the newest in its file written with that call and naming its row, or an
#: approval row's own), `tool_call_id`, `summary` and `detail` (the table's other
#: columns). Long text is cut at 2,000 characters, saying how much more there is; the
#: export holds it whole.
class AuditRows(DaemonEvent):
    """Response to ``get_audit_rows`` (TD-5421): one page, newest first.

    ``chain`` is the hash chain check, on the first page only (``cursor``
    None). ``next_cursor`` is None on the last page. ``sources`` names the
    files read: audit.db, any kept (set-aside) file, the kept writes.
    ``cursor`` echoes the request's, so a late page is not taken for a new
    first page. Connection-scoped: seq is fixed at 1.
    """

    type: Literal["audit_rows"] = "audit_rows"
    seq: int = 1
    rows: list[AuditRow] = Field(default_factory=list)
    next_cursor: str | None = None
    #: The request's cursor, echoed: null for a first page.
    cursor: str | None = None
    chain: AuditChainCheck | None = None
    sources: list[str] = Field(default_factory=list)


class BrowserLoginRow(BaseModel):
    """One saved login as the window lists it. Never a password (TD-5472)."""

    site: str
    url: str
    username: str


#: @always logins
#: @guide The saved logins (site, url, username; never a password), answering
#: `browser_logins_list`, `browser_logins_import` and `browser_login_remove` (TD-5472).
#: After an import, `imported`, `skipped` and `import_path`. Sent only to the connection
#: that asked.
class BrowserLogins(DaemonEvent):
    """The saved logins, answering the three login messages (TD-5472).

    After an import, ``imported`` and ``skipped`` count its rows and
    ``import_path`` names the file, so the window can offer to delete it.

    ``error`` says why an import or a removal failed.
    """

    type: Literal["browser_logins"] = "browser_logins"
    seq: int = 1
    logins: list[BrowserLoginRow] = Field(default_factory=list)
    imported: int | None = None
    skipped: int | None = None
    import_path: str | None = None
    error: str | None = None


#: @guide Answer to `browser_import_file_delete`: `path`, `ok`, and `error` when it
#: could not be deleted (TD-5472).
class BrowserImportFileDeleted(DaemonEvent):
    """Answer to ``browser_import_file_delete`` (TD-5472)."""

    type: Literal["browser_import_file_deleted"] = "browser_import_file_deleted"
    seq: int = 1
    path: str
    ok: bool
    error: str | None = None


#: @guide Where `export_audit` wrote, how many rows, and the chain check its header
#: carries (TD-5421).
class AuditExported(DaemonEvent):
    """Response to ``export_audit`` (TD-5421): where the file landed and its chain check."""

    type: Literal["audit_exported"] = "audit_exported"
    seq: int = 1
    format: Literal["jsonl", "csv"]
    path: str
    rows: int = Field(ge=0)
    chain: AuditChainCheck


class SupportBundleEntry(BaseModel):
    """One file of a support bundle: its name in the zip, what it is, and its size (TD-5425)."""

    name: str
    what: str
    size_bytes: int = Field(ge=0)


#: @always entries
#: @guide What `plan_support_bundle` built: `plan_id` and each entry's `name` in the
#: zip, `what` it is, and `size_bytes` (TD-5425).
class SupportBundlePlan(DaemonEvent):
    """Response to ``plan_support_bundle`` (TD-5425): what the zip will hold."""

    type: Literal["support_bundle_plan"] = "support_bundle_plan"
    seq: int = 1
    plan_id: str
    entries: list[SupportBundleEntry] = Field(default_factory=list)


#: @guide Where `save_support_bundle` wrote the zip, and its size (TD-5425).
class SupportBundleSaved(DaemonEvent):
    """Response to ``save_support_bundle`` (TD-5425): where the zip landed and its size."""

    type: Literal["support_bundle_saved"] = "support_bundle_saved"
    seq: int = 1
    path: str
    size_bytes: int = Field(ge=0)


#: @guide Attach asked for a seq the on-disk window dropped. Replay continues from
#: `earliest_seq` (TD-2901).
class LogTrimmed(DaemonEvent):
    """Attach asked for a seq the on-disk window has dropped (TD-2901).

    Connection-scoped: sent on the attach socket only, never written to
    the session log, so it does not consume a seq. ``seq`` is fixed at 1
    like ``usage_report``. The client jumps its cursor to
    ``earliest_seq - 1`` so replay from the kept window is not a false gap.
    """

    type: Literal["log_trimmed"] = "log_trimmed"
    seq: int = 1
    session_id: str
    requested_from_seq: int = Field(ge=1)
    earliest_seq: int = Field(ge=1)


#: @always arguments
class HistoryTool(BaseModel):
    """One tool call on a restored assistant message (TD-5201).

    The call only, never what it returned: a result can hold any text a
    tool read, and the exact-text secrets that scrubbed it when it was
    logged may be unknown to a later process. The replayed window still
    carries the results of its own calls.
    """

    tool_call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


#: @always text, tools, user_index, folded_turns
class HistoryMessage(BaseModel):
    """One message from before the replayed window, as the conversation keeps it (TD-5201).

    ``user`` and ``assistant`` are the chat's own messages. ``summary`` is
    a compaction summary standing for ``folded_turns`` earlier user turns,
    whose own messages are gone. ``user_index`` numbers a user message the
    way the window numbers user turns, from the start of the session, so
    Edit and Retry on it fork the right turn.
    """

    role: Literal["user", "assistant", "summary"]
    text: str = ""
    tools: list[HistoryTool] = Field(default_factory=list)
    user_index: int | None = None
    folded_turns: int = Field(default=0, ge=0)
    #: Additive (TD-5605): as on ``user_turn``, for a message of the person. None when
    #: nothing is hidden in it, or the daemon predates it.
    masked: bool | None = None
    #: Additive (TD-5607): this reply takes the place of the one above it, as ``corrects`` on
    #: ``assistant_model`` says of a streamed one.
    corrects: bool = False
    #: Additive (TD-5597): ``text`` is cut, and ``load_history`` with this gives all of it.
    #: None when it is whole, or the daemon predates it.
    whole: str | None = None
    #: Additive (TD-5602): as on ``user_turn``. The app began this turn, not the person.
    from_app: bool = False


#: @always messages, user_turns, truncated
#: @guide After `log_trimmed`, to a hello with `"history"`: the saved conversation's
#: messages from before the window (user, assistant with its tool calls but not their
#: results, compaction summaries), each string redacted and then capped, image bytes
#: never sent; `user_turns` numbers the window's turns from the session's start, `null`
#: with no messages when the two could not be lined up (TD-5201). When `truncated`,
#: additive `older` is what `load_history` gives the messages before these for, and a
#: message with a cut text has such a key in `whole` (TD-5597).
class ConversationHistory(DaemonEvent):
    """The conversation from before the replayed window (TD-5201).

    The log keeps its newest events only, and a long reply streams one
    event per chunk, so an older chat's window can hold none of its
    questions. Attach then sends this after ``log_trimmed``, to a client
    whose hello asked for ``"history"``: the messages of the session's
    saved conversation that come before the window's first event.
    Connection-scoped like ``log_trimmed``: never logged, ``seq`` fixed
    at 1.

    ``user_turns`` is how many user turns come before the window's first
    replayed one, so the window numbers its own from there. None, with no
    messages, when the two could not be lined up: the window then numbers
    no turn, and offers nothing that forks one by its number. ``truncated``
    says older messages were left out to keep the message small.
    """

    type: Literal["conversation_history"] = "conversation_history"
    seq: int = 1
    session_id: str
    messages: list[HistoryMessage] = Field(default_factory=list)
    user_turns: int | None = Field(default=None, ge=0)
    truncated: bool = False
    #: TD-5597: asks for what was left out. None when there is nothing to ask for (an older
    #: version threw it away), and from an older daemon.
    older: str | None = None


#: @always messages
#: @guide Answers `load_history` (TD-5597): the messages that come right before the ones
#: the window has, as in `conversation_history`, or the one whose text was cut, whole.
#: `part` is the key that was asked for. `older` asks for what comes before these, absent
#: when there is nothing more; `truncated` says that the chat had more, also when an older
#: version threw it away. Connection-scoped, never logged.
class HistoryPart(DaemonEvent):
    """More of the conversation from before the replayed window (TD-5597).

    A window that has a row for every message of ``conversation_history`` puts these
    in front of the first; for the key of a cut text it puts the one message in that
    row's place. ``seq`` is fixed at 1.
    """

    type: Literal["history_part"] = "history_part"
    seq: int = 1
    session_id: str
    part: str
    messages: list[HistoryMessage] = Field(default_factory=list)
    truncated: bool = False
    older: str | None = None


class ArtifactEntry(BaseModel):
    """One artifact on ``artifact_list`` (TD-3201). Path, not bytes.

    ``kind == "sent_file"`` (TD-5143) is a copy the agent sent with
    ``send_file``: it always carries ``name``, ``size``, ``sha256`` and
    ``tool_call_id``, and its ``path`` is the folder ``artifacts/<id>``,
    which clients never open. The bytes come from ``read_artifact_chunk``.

    A daemon from before TD-5143 omits ``kind``.
    """

    artifact_id: str = Field(min_length=1)
    title: str
    mime: str
    path: str
    kind: Literal["artifact", "sent_file"] = "artifact"
    name: str | None = None
    size: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    caption: str | None = None
    tool_call_id: str | None = None


#: @guide An artifact was recorded for this session (TD-3201; `kind: "sent_file"` with
#: name, size, sha256, caption and tool call id for a sent file, TD-5143).
class ArtifactReady(DaemonEvent):
    """An artifact was recorded for this session (TD-3201).

    Session-scoped: it rides the event log so attach can replay the
    notice.  ``list_artifacts`` is the source of truth after a trim.
    The optional fields are the ``sent_file`` ones on ``ArtifactEntry``.
    """

    type: Literal["artifact_ready"] = "artifact_ready"
    session_id: str
    artifact_id: str = Field(min_length=1)
    title: str
    mime: str
    path: str
    kind: Literal["artifact", "sent_file"] = "artifact"
    name: str | None = None
    size: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    caption: str | None = None
    tool_call_id: str | None = None


#: @always artifacts
#: @guide The artifacts `list_artifacts` asked for.
class ArtifactList(DaemonEvent):
    """Response to ``list_artifacts`` (TD-3201). Connection-scoped."""

    type: Literal["artifact_list"] = "artifact_list"
    seq: int = 1
    session_id: str
    artifacts: list[ArtifactEntry] = Field(default_factory=list)


#: @guide Metadata and path for `open_artifact`. Bytes stay on disk.
class Artifact(DaemonEvent):
    """Response to ``open_artifact`` (TD-3201): metadata and path.

    Connection-scoped.  Bytes stay on disk; the client opens the path.
    The optional fields are the ``sent_file`` ones on ``ArtifactEntry``.
    """

    type: Literal["artifact"] = "artifact"
    seq: int = 1
    session_id: str
    artifact_id: str = Field(min_length=1)
    title: str
    mime: str
    path: str
    kind: Literal["artifact", "sent_file"] = "artifact"
    name: str | None = None
    size: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    caption: str | None = None
    tool_call_id: str | None = None


#: @always size, sha256, data_b64, eof, error_code
#: @guide Bytes for `read_artifact_chunk` as base64, with the file's size and sha256, or
#: a per-request `error_code`. Never logged; exempt from the wire scrub.
class ArtifactChunk(DaemonEvent):
    """Bytes for ``read_artifact_chunk`` (TD-5143). Connection-scoped, never logged.

    ``data_b64`` is exempt from the wire scrub; ``error_code`` set means
    empty data. ``offset == size`` answers ``eof`` with no data.

    Seq is fixed at 1.
    """

    type: Literal["artifact_chunk"] = "artifact_chunk"
    seq: int = 1
    session_id: str
    artifact_id: str
    offset: int = Field(ge=0)
    size: int = Field(default=0, ge=0)
    sha256: str = ""
    data_b64: str = ""
    eof: bool = False
    error_code: str | None = None


#: @window no
#: @guide Application-level liveness. Belongs to no session; advances nothing.
class Ping(BaseModel):
    """Application-level liveness frame (TD-1716).  No session, no seq.

    Deliberately not a ``DaemonEvent``: ``seq`` is the per-session event
    log's contract and a ping belongs to no session's log — it is emitted
    on a timer, replays nothing, and must never advance a client's
    sequence bookkeeping.  It is nonetheless a daemon→client frame, so it
    parses through ``parse_daemon_event`` like every other one.

    Transport ping/pong cannot do this job: the OS network stack answers
    those while a suspended webview's JavaScript is frozen, so a pong
    proves the machine is alive, not the client.  Only a frame the
    client's own event loop must process proves that.

    Out-of-band like ``hello_ack``, and for the same reason: it is a fact about
    the connection. So it is absent from the window's ``DaemonEventUnion`` and
    never reaches a store. The transport consumes it.
    """

    type: Literal["ping"] = "ping"


#: @guide A typed error, usually in response to a bad message. One from another computer
#: without a session id carries `machine` and a message starting "On <name>: "
#: (TD-5015). A hub refusing a forwarded message sets `in_reply_to` to that message's
#: type, so a download claims only its own refusals (TD-5144). A refused
#: `steering_accept`, `steering_edit` or `steering_reject` also carries `proposal_id`,
#: so the refusal lands on the card it is about (TD-5158). A refused `user_message` that
#: carried a `message_id` gets it back (TD-5508). A refused form (a scheduled job or
#: template, an API key, an MCP server or its value, the email settings, a model's name
#: or window size, the budget) names itself in `in_reply_to` and, when a field is at
#: fault, carries `fields`: `{field: reason}` in plain words, never the value typed
#: (TD-5537). `session_not_found` and `no_pending_approval` carry the `session_id`, and
#: the `tool_call_id` when an answer to a call was refused, so a phone knows which of its
#: presses came too late (TD-5599). Sent straight to one client, as most are, it has no
#: `seq`: `ErrorReply` in `protocol.schema.json` (TD-5566).
class Error(DaemonEvent):
    """A typed error, usually in response to a bad message.

    This is the event of a session's log. Most errors go straight to one client
    instead, without a ``seq``: :class:`ErrorReply`.
    """

    type: Literal["error"] = "error"
    session_id: str | None = None
    code: str
    message: str
    #: TD-5015: the paired computer an error came from, or is about. A store that
    #: consumes unscoped errors ignores one that carries this. When another computer
    #: sent the error with no session id, ``message`` starts with "On <name>: ".
    machine: str | None = None
    #: TD-5144: the client message type this error answers, when the sender
    #: knows it (a hub refusing a forwarded verb). Lets a download claim only
    #: its own refusals. Absent from older daemons.
    in_reply_to: str | None = None
    #: TD-5599: the call that the refused answer was for, with ``no_pending_approval``
    #: and with ``session_not_found`` when that was an answer to a call. A phone tells by
    #: it that a press came too late. Absent from older daemons.
    tool_call_id: str | None = None
    #: TD-5158: the steering proposal a refused accept, edit or reject named,
    #: so the window shows the refusal on that card even after the user has
    #: acted on another one. Absent from older daemons.
    proposal_id: str | None = None
    #: TD-5132: the line comments a refused ``submit_line_comments`` carried,
    #: so the window hands back only those, not comments an earlier send
    #: already queued. Absent from older daemons.
    comment_ids: list[str] | None = None
    #: TD-5508: the ``message_id`` of the user_message this error refuses, so
    #: the window gives back that one and not the newest it sent. Absent when
    #: the message had no id, and from older daemons.
    message_id: str | None = None
    #: TD-5537: why each field of a refused form was refused, by the form's
    #: field name, so the window can say it beside the field. Absent when no
    #: field is to blame, and from older daemons.
    fields: dict[str, str] | None = None
    #: TD-5581: with ``worktree_has_changes``, the files that are in no commit,
    #: which Merge back would commit. TD-5601: on a refused ``open_result``, the
    #: result it asked for. Absent from older daemons.
    files: list[str] | None = None
    #: TD-5608: with ``worktree_failed``, whether the repository's own check
    #: refused the merge and seems to need something the worktree's copy does not
    #: have. The window then offers to merge without it. Absent otherwise.
    check_lacks: bool | None = None


#: @always mime
#: @guide A computer-use screenshot (browser or desktop) was written to the session dir
#: (TD-1710, TD-3401). Path, not bytes.
class ScreenFrame(DaemonEvent):
    """A computer-use screenshot written to the session dir (TD-1710, TD-3401).

    Path, not bytes. Browser and desktop share this event. The PNG lives
    under ``sessions/<id>/`` — the same wall as artifacts. A text
    data-URL sidecar lets the Screen pane preview through the existing
    host reader.
    """

    type: Literal["screen_frame"] = "screen_frame"
    session_id: str
    path: str
    mime: str = "image/png"
    width: int | None = None
    height: int | None = None
    tool_call_id: str | None = None


#: @guide Process-wide computer-use kill-switch. Seq is fixed at 1 and it is not written
#: to a session log (TD-3404). `killed=true` clears Screen-pane glow and cursor
#: (TD-3402).
class CuKillState(DaemonEvent):
    """Current computer-use kill-switch (TD-3404).

    Connection-scoped with ``seq`` fixed at 1: the flag is process-wide,
    not a fact in any session's event log. Replaying it from a session
    log would desync every other viewer. Capture stops too when
    ``killed`` is true (CU-07). ``killed=true`` also clears Screen-pane
    glow and cursor (TD-3402).
    """

    type: Literal["cu_kill_state"] = "cu_kill_state"
    seq: int = 1
    killed: bool
    #: CU-05: Stop held in TST Desk, but the machine-wide stop-file could not
    #: be written, so other agents on this computer may not have stopped. None
    #: when the file is in place (or the switch is off).
    file_error: str | None = None
    #: Why it is stopped, when the stop-file holds a known takeover line:
    #: "paused" (the person used the mouse or keyboard while an agent drove
    #: the screen) or "stopped" (they pressed Escape twice). None is a plain
    #: stop. Never the file's own text.
    reason: Literal["paused", "stopped"] | None = None


#: @guide Computer-use episode open/close (TD-3407). `active=true` on the first
#: `desktop_*` / `browser_*` tool of a turn; `false` on turn end, cancel, or
#: kill-switch. The real-display ring and Screen-pane glow follow this tag.
class CuSession(DaemonEvent):
    """Computer-use episode open/close (TD-3407).

    ``active=true`` on the first ``desktop_*`` / ``browser_*`` tool of a
    turn. ``active=false`` on turn end, cancel, or kill-switch. The
    real-display ring and Screen-pane glow follow this tag, not an
    actuation linger.
    """

    type: Literal["cu_session"] = "cu_session"
    session_id: str
    active: bool


#: @guide A `cu_session` closed and no other session still actuates — bring the local
#: window forward (TD-4832). Live-only: never written to a session log, so attach replay
#: cannot re-trigger it. The host shows, unminimizes, and focuses the window; a browser
#: viewer no-ops; activation failures never fail the turn. Sent to loopback connections
#: only (TD-5015).
class FocusWindow(DaemonEvent):
    """Bring the local window forward after a computer-use turn (TD-4832).

    Emitted live when a ``cu_session`` closes and no other session still
    has an open episode — never between tool calls, and never written to
    a session log, so attach replay cannot re-trigger it. Connection-scoped,
    with seq fixed at 1; a remote (browser) viewer receives it and no-ops,
    because only the Tauri host can raise the window. Window activation
    failures are swallowed client-side: they must not fail the turn.
    """

    type: Literal["focus_window"] = "focus_window"
    seq: int = 1
    reason: str = "cu_session_closed"


class DesignHitBox(BaseModel):
    """Computed box of a Design-mode hit, in frame CSS pixels."""

    x: float
    y: float
    width: float
    height: float


#: @always attributes, styles
#: @guide Reply to `design_hit_test`: xpath, role, attributes, box, styles (TD-3403 /
#: TD-3406). Not in the session log.
class DesignHit(DaemonEvent):
    """Reply to ``design_hit_test`` (TD-3403 / TD-3406). Connection-scoped.

    Not written to the session log — a pick is user inspection, not an
    agent turn. ``seq`` is fixed at 1 so it cannot rewind attach.
    """

    type: Literal["design_hit"] = "design_hit"
    seq: int = 1
    session_id: str
    x: float
    y: float
    xpath: str | None = None
    role: str | None = None
    attributes: dict[str, str] = Field(default_factory=dict)
    box: DesignHitBox | None = None
    styles: dict[str, str] = Field(default_factory=dict)


class AgentBrowser(BaseModel):
    """The person's own Chrome, Edge, Chromium or Brave, as the agent uses it (TD-5591)."""

    #: "Google Chrome", and "159.0.8154.112"; both empty when none was found.
    name: str = ""
    version: str = ""
    #: Why it can't be used, or "".
    why: str = ""


#: @guide The agent opened its first page in the person's own Chrome, Edge, Chromium or
#: Brave (TD-5591). The window says so in one line, once on this computer. Live-only, sent
#: to loopback connections.
class AgentBrowserFirstUse(DaemonEvent):
    """The agent's own browser was used on this computer for the first time (TD-5591).

    Connection-scoped, with seq fixed at 1, and never written to a session log: a chat
    that is shown again doesn't say it again.
    """

    type: Literal["agent_browser_first_use"] = "agent_browser_first_use"
    seq: int = 1
    #: "Google Chrome".
    name: str


#: @always first_run, platform, no_gate, uipi, secure_desktop, elevated, uipi_applies,
#: secure_desktop_applies, session_type, wayland, wayland_applies, xtest, xtest_applies,
#: no_display, no_display_applies
#: @guide macOS Screen Recording / Accessibility plus System Settings deep links
#: (TD-3302), Windows UIPI / secure-desktop integrity (TD-3303), or Linux X11 no-gate /
#: Wayland session limits (TD-2001).
class CuPermissions(DaemonEvent):
    """Computer-use OS permission / integrity report (TD-3302, TD-3303).

    Connection-scoped (seq is fixed at 1).  ``first_run`` is true when
    this is the first desktop CU attempt for this platform on this
    machine.

    macOS carries granted/denied for Screen Recording and Accessibility
    plus System Settings deep links.  Windows has no grant dialog — the
    same event names the two silent failure modes (UIPI, secure desktop)
    with empty settings URLs.  Linux X11 is the same kind of honesty
    (no TCC analog); Wayland and missing XTEST are named limits, not a
    grant dialog (TD-2001).
    """

    type: Literal["cu_permissions"] = "cu_permissions"
    seq: int = 1
    granted: bool
    screen_recording: bool
    accessibility: bool
    screen_recording_url: str
    accessibility_url: str
    first_run: bool = False
    platform: Literal["macos", "windows", "linux"] = "macos"
    no_gate: str = ""
    uipi: str = ""
    secure_desktop: str = ""
    elevated: bool = False
    uipi_applies: bool = False
    secure_desktop_applies: bool = False
    session_type: str = ""
    wayland: str = ""
    wayland_applies: bool = False
    xtest: str = ""
    xtest_applies: bool = False
    no_display: str = ""
    no_display_applies: bool = False
    #: TD-4823: the host's own diagnosis. Defaults keep Windows / Linux /
    #: mock payloads unchanged. ``stale_*`` means System Settings shows
    #: TST Desk ON but the row belongs to an older build; only a reset
    #: repairs it. ``fix_*`` is the host's per-service repair copy.
    actuation_path: Literal["host", "daemon", "mock", "none", ""] = ""
    signing: Literal["identity", "adhoc", "unsigned", ""] = ""
    bundle_path: str = ""
    stale_screen_recording: bool = False
    stale_accessibility: bool = False
    unbundled_dev_binary: bool = False
    fix_screen_recording: str = ""
    fix_accessibility: str = ""
    reset_supported: bool = False
    reset_error: str = ""
    #: TD-5591: the Chrome in which the agent looks at pages. Left out when
    #: another browser was chosen, or by an older engine.
    agent_browser: AgentBrowser | None = None


#: @always cadence, next_run, paused, last_run, last_status, last_summary,
#: last_session_id, running
class JobEntry(BaseModel):
    """One persisted job on ``job_list`` (TD-3805).

    The ``last_*`` fields are the run receipt (TD-3807). Without them the
    rail can say when a job will next fire but not whether it has ever
    worked, which is the question a user actually has.
    """

    id: str
    workspace: str
    instruction: str
    cadence: str | None = None
    next_run: str | None = None
    deliver_to: Literal["window", "slack", "ntfy", "email"]
    paused: bool = False
    #: IANA zone the cadence is evaluated in. Absent or null is legacy UTC.
    timezone: str | None = None
    #: Catalog preset name. None means the run uses the window's current preset and
    #: engine.
    preset: str | None = None
    #: Engine kind. Absent or null means use the window's current engine.
    engine: Literal["native", "grok"] | None = None
    #: Seconds a slot may be late and still run. None fires a missed slot
    #: once, however old it is (TD-3813). The phrase is not on this event.
    grace: int | None = None
    #: Extra tries after the first scheduled fire, and the gap in seconds
    #: (TD-3814). ``retry_delay`` is null when retries is 0. ``attempt`` is
    #: how many tries this slot has already used. Above 0 the row is waiting
    #: on a retry, and a window notification waits for the slot to finish.
    retries: int = 0
    #: Seconds between those tries. Absent or null when retries is 0.
    retry_delay: int | None = None
    #: Tries already used for the slot in progress. Above 0, a retry is waiting and the
    #: window does not notify until the slot finishes.
    attempt: int = 0
    #: Seconds this job's turn may run. None uses scheduler.max_run_seconds
    #: (TD-3819). The phrase is not on this event.
    max_run: int | None = None
    #: Another job's id, started once after this one ends ok (TD-3817).
    #: None means this job stands alone. The child's schedule is separate.
    then: str | None = None
    #: Local .ics that can block a regular slot, and the match list
    #: (TD-3818). None means the slot is not blocked by a calendar.
    skip_calendar: str | None = None
    #: Substrings joined by ``|``. Null or blank matches every event.
    skip_match: str | None = None
    #: The last fire's receipt (TD-3807). Null until the job has run once. ``missed`` is
    #: a slot skipped for lateness, not a failed turn (TD-3813). ``waiting`` is a run
    #: parked on an approval card (TD-3815). ``skipped`` is a regular slot blocked by a
    #: local calendar (TD-3818).
    last_run: str | None = None
    #: ``waiting`` is a run parked on an approval card (TD-3815). It is
    #: not a failure and it is not retried. The same receipt becomes
    #: ``ok`` or ``failed`` when that session finishes.
    #: ``skipped`` is a regular slot blocked by a local calendar (TD-3818).
    #: It is not ``missed`` (that one was late) and nothing is delivered.
    last_status: Literal["ok", "failed", "missed", "waiting", "skipped"] | None = None
    #: How the job of an ``ok`` run ended (TD-5521), as on ``turn_complete``.
    #: None when the turn was no job, and on every other status.
    last_outcome: TurnOutcome | None = None
    #: The title of the card that run ended with (TD-5607): what the row shows. Null
    #: without one, and absent from an older engine.
    last_card: CardState | None = None
    last_summary: str | None = None
    last_session_id: str | None = None
    #: One address when ``deliver_to`` is email (TD-3820).
    email_to: str | None = None
    #: Mail outcome of the last fire. Null unless that fire was email.
    #: Separate from ``last_status``.
    last_delivery: Literal["ok", "failed"] | None = None
    last_delivery_error: str | None = None
    #: TD-5263: ``agent`` is a job the person saved from the agent's
    #: proposal card. It ignores skip-all unless ``allow_skip_all``.
    origin: Literal["user", "agent"] = "user"
    #: TD-5263: such a job ignores skip-all unless this is set.
    allow_skip_all: bool = False
    #: TD-5586: whether this job's runs ask before they act. Older daemons omit it: ask.
    permissions: ChatPermissions = "ask"
    #: True while a turn for this job is in flight (TD-3809). Not persisted. It mirrors
    #: the daemon's in-flight set, so a restart cannot show a turn that is no longer
    #: happening.
    running: bool = False
    #: ``stop_job`` was asked for and the turn has not ended yet (TD-5533).
    stopping: bool = False


#: @always jobs
#: @guide The jobs `list_jobs` / `save_job` / `delete_job` / `run_job` asked for, and a
#: push when a run starts and when it finishes. Each job may name a pinned `preset` and
#: `engine`. `grace` is seconds or null. `retries` is extra tries, `retry_delay` is
#: seconds or null, and `attempt` is tries already used this slot (above 0, a window
#: notice waits). `last_status` may be `missed` or `waiting` (parked on an approval
#: card). `last_outcome` says how the job of an `ok` run ended, as `outcome` on
#: `turn_complete` does, and is null when its turn was no job (TD-5521). `last_card` is
#: the title of the card that run ended with (TD-5607), and the word to show. `running`
#: is true while a turn is in flight, and `stopping` is true from `stop_job` until that
#: turn has ended. `restorable` lists the ids of deleted jobs `restore_job` can bring
#: back (TD-5533). `saved` is the id of the job on the direct reply to its `save_job`,
#: and null on any other list (TD-5537). `then` is the follow-on job's id, or null.
#: `max_run` is seconds or null (null uses `scheduler.max_run_seconds`) (TD-3805,
#: TD-3809, TD-3812, TD-3813, TD-3814, TD-3815, TD-3817, TD-3819). These pushes go to
#: viewers only, never to a machine peer (TD-5015).
class JobList(DaemonEvent):
    """Response to every verb that lists or changes a scheduled job (TD-3805).

    Also pushed when a run starts and ends. Connection-scoped. Seq is
    fixed at 1 so it cannot rewind attach.
    """

    type: Literal["job_list"] = "job_list"
    seq: int = 1
    jobs: list[JobEntry] = Field(default_factory=list)
    #: ARTSCHED-32: rows of jobs.json this build cannot read. They are kept
    #: in the file as they are; the list says so instead of hiding them.
    unreadable: int = 0
    #: Ids of deleted jobs ``restore_job`` can still bring back (TD-5533).
    restorable: list[str] = Field(default_factory=list)
    #: The job whose ``save_job`` this list answers, or null. The same list is sent when
    #: a run starts or ends, and that says nothing of a save (TD-5537). An engine from
    #: before TD-5537 leaves it out.
    saved: str | None = None


#: @always scheduled_for, summary, session_id
class JobRunEntry(BaseModel):
    """One fire on ``job_runs`` (TD-3811).

    ``scheduled_for`` is the slot that fired, or null for Run now and for a
    chained fire.
    ``summary`` is already redacted and capped the same way as
    ``JobEntry.last_summary``. ``missed`` is a slot skipped for lateness,
    not a turn that failed (TD-3813). ``waiting`` is a run parked on an
    approval card; the same line is updated when that turn finishes
    (TD-3815). ``skipped`` is a regular slot blocked by a local calendar
    (TD-3818). Its summary is ``calendar``, not the event title.
    """

    started_at: str
    scheduled_for: str | None = None
    #: ``chained`` is a fire started because another job ended ok (TD-3817).
    #: ``scheduled_for`` is null, the same as Run now: this was not a slot.
    trigger: Literal["schedule", "manual", "chained"]
    #: ``missed`` is a slot skipped for lateness (TD-3813). ``waiting`` is a run parked
    #: on an approval card (TD-3815). ``skipped`` is a regular slot blocked by a local
    #: calendar (TD-3818). Its summary is ``calendar``, not the event title.
    status: Literal["ok", "failed", "missed", "waiting", "skipped"]
    #: As ``JobEntry.last_outcome`` (TD-5521).
    outcome: TurnOutcome | None = None
    #: As ``JobEntry.last_card`` (TD-5607).
    card: CardState | None = None
    summary: str | None = None
    session_id: str | None = None
    #: 1-based try and the budget (retries + 1) when the job retries
    #: (TD-3814). Null on a job that does not retry, and on Run now.
    attempt: int | None = None
    #: Budget for the slot, ``retries + 1``. Null alongside ``attempt``.
    attempts: int | None = None
    #: Names the job whose ok run started a chained fire (TD-3817). Null
    #: on a scheduled slot and on Run now.
    note: str | None = None
    #: Mail outcome for this fire (TD-3820). Null unless the channel is email.
    delivery: Literal["ok", "failed"] | None = None
    delivery_error: str | None = None


#: @always runs
#: @guide Reply to `list_job_runs`: that job's runs, newest first. `scheduled_for` is
#: null for Run now. `status` may be `missed` for a slot skipped for lateness, or
#: `waiting` for a run parked on an approval card (that line is updated in place when
#: the turn finishes). `outcome` is as `last_outcome` on a job (TD-5521), and `card` as
#: `last_card` (TD-5607). `attempt` and
#: `attempts` are set when the job retries. `trigger` may be `chained`, and `note` names
#: the parent job (TD-3811, TD-3813, TD-3814, TD-3815, TD-3817).
class JobRuns(DaemonEvent):
    """Response to ``list_job_runs`` (TD-3811).

    Connection-scoped. Seq is fixed at 1 so it cannot rewind attach.
    ``runs`` is newest first.
    """

    type: Literal["job_runs"] = "job_runs"
    seq: int = 1
    job_id: str
    runs: list[JobRunEntry] = Field(default_factory=list)


#: @always ok
#: @guide Reply to `parse_job`: draft fields or a typed refusal. Not saved (TD-3803).
class JobDraftReply(DaemonEvent):
    """Response to ``parse_job`` (TD-3803). Connection-scoped. Not saved."""

    type: Literal["job_draft"] = "job_draft"
    seq: int = 1
    ok: bool = True
    detail: str = ""
    workspace: str | None = None
    instruction: str | None = None
    cadence: str | None = None
    next_run: str | None = None
    deliver_to: Literal["window", "slack", "ntfy", "email"] | None = None
    email_to: str | None = None
    paused: bool = False


#: @always builtin, instruction, cadence, next_run, grace, retries, retry_delay, preset,
#: engine, workspace
class JobTemplateEntry(BaseModel):
    """One template on ``job_templates`` (TD-3816).

    ``cadence`` is the phrase, not cron. ``next_run`` is an ISO instant or
    the rule ``tomorrow at H:MM``. ``builtin`` rows are not in the file.
    """

    id: str
    name: str
    builtin: bool = False
    instruction: str = ""
    cadence: str | None = None
    next_run: str | None = None
    deliver_to: Literal["window", "slack", "ntfy", "email"]
    grace: int | None = None
    retries: int = 0
    retry_delay: int | None = None
    #: Seconds, or null to use scheduler.max_run_seconds (TD-3819).
    max_run: int | None = None
    preset: str | None = None
    engine: Literal["native", "grok"] | None = None
    workspace: str | None = None
    email_to: str | None = None


#: @always templates
#: @guide Reply to `list_job_templates`, `save_job_template`, and `delete_job_template`.
#: Built-ins first. `cadence` is the phrase, not cron. `next_run` may be an ISO instant
#: or `tomorrow at H:MM`. `max_run` is seconds or null. Seq is fixed at 1 (TD-3816,
#: TD-3819).
class JobTemplates(DaemonEvent):
    """Response to list / save / delete template (TD-3816).

    Connection-scoped. Seq is fixed at 1 so it cannot rewind attach.
    """

    type: Literal["job_templates"] = "job_templates"
    seq: int = 1
    templates: list[JobTemplateEntry] = Field(default_factory=list)
    #: UPGRADE-02: the user's templates were saved by a newer TST Desk. They
    #: are not listed and cannot be changed here; the pane says why.
    saved_by_newer: bool = False


#: @always preset, engine, instruction
#: @guide Reply to `get_session_job_source`: workspace, preset, engine, and instruction
#: for one chat. Seq is fixed at 1. Does not save a job (TD-3816).
class SessionJobSource(DaemonEvent):
    """Response to ``get_session_job_source`` (TD-3816).

    Connection-scoped. Seq is fixed at 1. ``instruction`` is the earliest
    remaining user message, and may be empty. This event does not save a job.
    """

    type: Literal["session_job_source"] = "session_job_source"
    seq: int = 1
    session_id: str
    workspace: str
    preset: str | None = None
    engine: Literal["native", "grok"] | None = None
    instruction: str = ""


#: @guide Reply to `transcribe`: `ok`, `text` on success, `error` copy or a short
#: `detail` code on failure. Never a URL (TD-4701).
class Transcript(DaemonEvent):
    """Reply to ``transcribe`` (TD-4701). Connection-scoped.

    ``detail`` is a short error code on failure (never a URL). ``text`` is
    the transcript on success. Seq is fixed at 1 so it cannot rewind attach.
    """

    type: Literal["transcript"] = "transcript"
    seq: int = 1
    ok: bool = True
    text: str = ""
    detail: str = ""
    error: str | None = None


#: @guide The read-aloud voice (TD-5509): `status` (`absent`, `downloading`, `ready`,
#: `unavailable`), `total_bytes`, `received_bytes`, and `detail` when the last download
#: failed or there is nothing to offer. `setup_state` carries the same object as
#: `read_aloud`. Seq is fixed at 1.
class ReadAloudState(DaemonEvent):
    """The read-aloud voice's download, as it goes (TD-5509). Seq is fixed at 1.

    Sent to every window and phone.
    """

    type: Literal["read_aloud_state"] = "read_aloud_state"
    seq: int = 1
    read_aloud: ReadAloudInfo


#: @guide Reply to `read_aloud`: the request's `id`, `ok`, `audio_b64` (a mono 16-bit
#: WAV, empty when the text had nothing to say), and `detail` on failure (TD-5509). Seq
#: is fixed at 1.
class ReadAloudAudio(DaemonEvent):
    """Reply to ``read_aloud`` (TD-5509). Connection-scoped.

    ``audio_b64`` is a mono 16-bit WAV, empty when the text had nothing to
    say. ``detail`` is for the person, on failure. Seq is fixed at 1.
    """

    type: Literal["read_aloud_audio"] = "read_aloud_audio"
    seq: int = 1
    id: str
    ok: bool = True
    audio_b64: str = ""
    detail: str = ""


#: @guide Reply to `test_email`: `ok`, and on failure `error_class` plus `message`. The
#: password and the message body are not included (TD-3820).
class EmailTestResult(DaemonEvent):
    """Reply to ``test_email`` (TD-3820). Connection-scoped.

    ``error_class`` is the SMTP exception name. ``message`` is the public
    text, already stripped of the password and the message body.
    """

    type: Literal["email_test_result"] = "email_test_result"
    seq: int = 1
    ok: bool = False
    error_class: str = ""
    message: str = ""


#: @guide GitHub connector snapshot (TD-4852). `phase` is `off`, `idle`, `pending`,
#: `connected`, `expired`, `denied`, or `error`. `user_code` and `verification_uri` are
#: shown in Settings while pending. Tokens and the device code are not included. Seq is
#: fixed at 1. The same public fields ride on `setup_state.github`.
class GithubStatus(DaemonEvent):
    """GitHub connector snapshot (TD-4852). Connection-scoped.

    Seq is fixed at 1 so it cannot rewind a session attach. The same
    shape rides on ``setup_state.github`` for a window that opens later.

    No token and no device code.
    """

    type: Literal["github_status"] = "github_status"
    seq: int = 1
    enabled: bool = False
    connected: bool = False
    phase: GithubPhase = "off"
    user_code: str = ""
    verification_uri: str = ""
    login: str | None = None
    message: str = ""


#: @guide Microsoft connector snapshot (TD-4853). `phase` is `off`, `idle`, `pending`,
#: `connected`, `denied`, `error`, or `expired`. `account` is the mailbox once signed
#: in. Tokens and the authorization code are not included. Seq is fixed at 1. The same
#: public fields ride on `setup_state.microsoft`.
class MicrosoftStatus(DaemonEvent):
    """Microsoft connector snapshot (TD-4853). Connection-scoped.

    Seq is fixed at 1 so it cannot rewind a session attach. The same
    shape rides on ``setup_state.microsoft``. ``account`` is the mailbox,
    not a token.

    No token and no authorization code.
    """

    type: Literal["microsoft_status"] = "microsoft_status"
    seq: int = 1
    enabled: bool = False
    connected: bool = False
    phase: MicrosoftPhase = "off"
    account: str | None = None
    message: str = ""


#: @guide Google connector snapshot (TD-4854). `phase` is `off`, `idle`, `pending`,
#: `connected`, `denied`, `error`, or `expired`. `account` is the mailbox once signed
#: in. `client_secret_stored` is a presence probe. The secret, the tokens, and the
#: authorization code are not included. Seq is fixed at 1. The same public fields ride
#: on `setup_state.google`.
class GoogleStatus(DaemonEvent):
    """Google connector snapshot (TD-4854). Connection-scoped.

    Seq is fixed at 1 so it cannot rewind a session attach. The same
    shape rides on ``setup_state.google``. ``account`` is the mailbox.
    ``client_secret_stored`` is a presence probe. The secret, the tokens,
    and the authorization code are not included.
    """

    type: Literal["google_status"] = "google_status"
    seq: int = 1
    enabled: bool = False
    connected: bool = False
    phase: GooglePhase = "off"
    account: str | None = None
    message: str = ""
    client_secret_stored: bool = False


CodeFeedState = Literal["running", "waiting", "blocked", "paused", "done"]
CodeFeedEventKind = Literal["milestone", "report", "needs_you", "window", "note"]


class CodeFeedCard(BaseModel):
    """One project card from ``cards/<id>.json`` in the feed folder (TD-5440).

    Text fields are what the writing tool put there; empty means it said
    nothing. ``updated`` is an ISO-8601 UTC instant ending in ``Z``.
    """

    id: str
    title: str
    order: int = 0
    state: CodeFeedState | None = None
    owner: str = ""
    where: str = ""
    now: str = ""
    next: str = ""
    needs_you: str = ""
    updated: str | None = None
    #: TD-5442: the feed version this card last changed at (the counter in its ``rev``).
    rev: int | None = None


class CodeFeedEntry(BaseModel):
    """One line of ``events.jsonl``: a milestone under a card (TD-5440)."""

    ts: str
    card: str
    kind: CodeFeedEventKind = "note"
    text: str
    source: str = ""


class CodeFeedProblem(BaseModel):
    """A feed file, or lines of one, that could not be read (TD-5440)."""

    file: str
    reason: str


#: @guide The Code feed: `cards` from `cards/*.json` and the newest 200 `events` from
#: `events.jsonl` (newest first) in `code_feed.folder`, plus `problems` for files that
#: could not be read. The reply to `get_code_feed`, and pushed to viewers within about 2
#: s of a change in the folder. On a hub, a paired computer's copy carries `machine` and
#: `machine_name`, refreshed every 30 s; `unsupported` says that computer's TST Desk has
#: no Code feed. Seq is fixed at 1 (TD-5440).
class CodeFeed(DaemonEvent):
    """The Code feed: project cards and recent events (TD-5440).

    Connection-scoped; seq is fixed at 1. The reply to ``get_code_feed``,
    and pushed to viewers when the folder changes. ``events`` are the
    newest ``CODE_FEED_EVENTS`` lines, newest first. ``problems`` lists
    what could not be read instead of hiding it. ``machine`` is null for
    this computer, else the ``mch_`` id of the paired computer the hub
    copied it from, named by ``machine_name``. ``unsupported`` says that
    computer's TST Desk has no Code feed. ``available`` is false when the
    folder does not exist yet.

    Versions (TD-5442): ``rev`` names this feed (``<epoch>.<n>``, a new epoch
    each time the daemon starts); ``events_rev`` and each card's ``rev`` are the
    counter at which the milestone list and that card last changed. With
    ``base`` set the frame is only what changed since the feed ``base``:
    ``cards`` holds the new and changed cards, ``card_ids`` every card's id in
    order (a card not named is gone), and ``events`` the new events, newest
    first, to put before the ones held, keeping the first ``events_total``;
    with ``events_total`` null, ``events`` is the whole list. The other fields
    are whole. Only a client that asked for these with the hello feature
    ``code_feed_delta`` gets one pushed; a client holding a different version
    than ``base`` asks ``get_code_feed`` again.
    """

    type: Literal["code_feed"] = "code_feed"
    seq: int = 1
    #: Where the feed's files are. Only this computer's own window is told: it is empty for a
    #: phone or another computer.
    folder: str = ""
    available: bool = False
    cards: list[CodeFeedCard] = Field(default_factory=list)
    events: list[CodeFeedEntry] = Field(default_factory=list)
    problems: list[CodeFeedProblem] = Field(default_factory=list)
    read_at: str | None = None
    machine: str | None = None
    machine_name: str | None = None
    unsupported: bool = False
    #: TD-5442: this feed's version (``<epoch>.<n>``).
    rev: str | None = None
    events_rev: int | None = None
    #: TD-5442: set on a delta: only what changed since the feed ``base``.
    base: str | None = None
    #: On a delta: every card's id in order; a card not named is gone.
    card_ids: list[str] | None = None
    #: On a delta: keep the first ``events_total`` of (new events + held events); null:
    #: ``events`` is whole.
    events_total: int | None = None


# ── Discriminated unions ───────────────────────────────────────────────

ClientMessageT = Annotated[
    Hello
    | BrowserLoginsList
    | BrowserLoginsImport
    | BrowserLoginRemove
    | BrowserImportFileDelete
    | Pair
    | OpenWorkspace
    | UserMessage
    | SendQueued
    | RemoveQueued
    | EditRule
    | RemoveRule
    | LoadHistory
    | SubmitLineComments
    | Approve
    | AlertSeen
    | Deny
    | AlwaysAllow
    | AlwaysAllowTool
    | AnswerQuestion
    | ReviewPlan
    | ListPolicyRules
    | RevokePolicyRule
    | ForkFrom
    | RetryTurn
    | EndWait
    | CompactContext
    | SetBranch
    | PreviewRestoreFiles
    | OpenResult
    | ShowTurnChanges
    | RestoreFiles
    | ExtractAttachment
    | SetSkipAllApprovals
    | SetLoadGlobalMemory
    | SetCoworker
    | SetAwakeOnBattery
    | SetClosedSpace
    | SetVoice
    | SetCuIndicators
    | SetCuPolicy
    | RestoreLastGoodConfig
    | DecideFolderTrust
    | RevokeFolderTrust
    | SetJudgments
    | SetWorkspacePin
    | Resume
    | Cancel
    | StopTurn
    | RunVerify
    | DenyVerify
    | Attach
    | Detach
    | SetTier
    | SetEffort
    | SetFast
    | SetUltracode
    | SetPlan
    | SetPermissions
    | AnswerHeldAsks
    | SetSessionPreset
    | SwitchPreset
    | CheckPresets
    | GetPresetRoles
    | GetInstructionStack
    | GetHooks
    | ListInstructions
    | ListCommands
    | ListMemory
    | SaveMemory
    | CreateRule
    | GetCharter
    | SaveCharter
    | StartAutonomy
    | ListPins
    | SearchSessions
    | AddPin
    | RemovePin
    | MemoryAccept
    | MemoryEdit
    | MemoryReject
    | SteeringAccept
    | SteeringEdit
    | SteeringReject
    | EndSession
    | Shutdown
    | Drain
    | ListSessions
    | NewSession
    | ArchiveSession
    | SetSessionStar
    | DeleteSession
    | MoveSession
    | RenameSession
    | CloseWorktree
    | GetSetupState
    | SetApiKey
    | ValidateApiKey
    | ListEndpointModels
    | ScanLocalServers
    | AddModel
    | TestModel
    | SetPreset
    | DuplicatePreset
    | AddGrokPreset
    | SetPresetLabel
    | DeletePreset
    | SetEngine
    | SetGrokMode
    | RunGrokCommand
    | ListGrokSessions
    | OpenInTerminal
    | ApproveGrokPlan
    | ListGrokExtensions
    | SetSpendCap
    | TrustWorkspaceConfig
    | SetTierSlug
    | SplitSharedRole
    | SetBrainEveryMessage
    | RefreshModelCards
    | SetTierContextWindow
    | SetPromptCache
    | SetCredential
    | DeleteCredential
    | SetTierCredential
    | SetMcpServer
    | DeleteMcpServer
    | SetMcpSecret
    | DeleteMcpSecret
    | RunDiagnostics
    | GetUsage
    | PlanDataBackup
    | ContinueWithBackup
    | GetUndoSize
    | ReachServer
    | FreeUpUndo
    | ExportUsage
    | GetAuditRows
    | ExportAudit
    | PlanSupportBundle
    | SaveSupportBundle
    | DeleteApiKey
    | ListArtifacts
    | OpenArtifact
    | ReadArtifactChunk
    | DesignHitTest
    | CheckCuPermissions
    | ResetCuPermissions
    | SetCuKill
    | SetRemoteAttach
    | RotateRemoteToken
    | StartPairing
    | CancelPairing
    | RemoveRemoteDevice
    | SetPhonePermission
    | SetDeviceTrust
    | PreviewMcpImport
    | ImportMcpServers
    | AddMachine
    | RemoveMachine
    | ListMachines
    | ReconnectMachine
    | ListJobs
    | GetCodeFeed
    | SaveJob
    | DeleteJob
    | ParseJob
    | RunJob
    | StopJob
    | RestoreJob
    | ListJobRuns
    | ListJobTemplates
    | SaveJobTemplate
    | DismissScheduleProposal
    | WorkerStop
    | DeleteJobTemplate
    | GetSessionJobSource
    | Transcribe
    | InstallReadAloud
    | ReadAloudRequest
    | StopReadAloud
    | SetEmailNotify
    | TestEmail
    | GetConfigEditor
    | SetConfigValue
    | ResetConfigValue
    | GithubConnect
    | GithubDisconnect
    | MicrosoftConnect
    | MicrosoftDisconnect
    | GoogleConnect
    | GoogleDisconnect,
    Field(discriminator="type"),
]

DaemonEventT = Annotated[
    BrowserLogins
    | BrowserImportFileDeleted
    | SessionState
    | ConversationReset
    | FilesRestorePreview
    | ResultFile
    | TurnChanges
    | FilesRestored
    | AttachmentExtracted
    | UserTurn
    | QueuedMessages
    | AssistantDelta
    | AssistantModel
    | AssistantReasoning
    | AssistantRetract
    | ToolCall
    | ToolResult
    | ShellOutput
    | ToolProgress
    | ApprovalRequest
    | QuestionRequest
    | ApprovalAnswered
    | QuestionAnswered
    | PlanReview
    | PlanReviewed
    | PlanPinned
    | DecisionLogged
    | CheckpointNotice
    | VerifyStarted
    | VerifyResult
    | CostUpdate
    | BoundaryUpdate
    | TurnComplete
    | TurnRetried
    | TurnResumed
    | ProviderRetry
    | TierState
    | ChatPermissionsChanged
    | AsksWaiting
    | ContextCompacted
    | ContextUsage
    | TaskList
    | TodoLoop
    | GoalCheck
    | ShellJobs
    | TurnWait
    | WorktreeState
    | StopCheck
    | HookRun
    | HooksState
    | SessionGoal
    | SteeringReloaded
    | RuleActivated
    | SteeringWritten
    | TierSwitched
    | ModelFallback
    | InstructionStack
    | InstructionFiles
    | CommandList
    | ContextPins
    | SessionSearchResults
    | MemoryFiles
    | CharterDocument
    | AutonomyStart
    | AutonomySummary
    | MemoryProposal
    | MemoryProposalDecision
    | SteeringProposal
    | ScheduleProposal
    | ScheduleProposalDecision
    | WorkerJobs
    | WorkerResult
    | WorkerRunStarted
    | SteeringDecision
    | SessionList
    | PolicyRules
    | SetupState
    | PairingCode
    | PairingCompleted
    | PhoneChange
    | StoreRecovered
    | EventUnreadable
    | ChatRecovered
    | PhonePermissionLapsed
    | McpImportPreview
    | MachineList
    | DrainResult
    | Alerts
    | Alert
    | AlertOver
    | ApiKeyValidated
    | EndpointModels
    | LocalServers
    | ModelTested
    | PresetReadiness
    | PresetRoles
    | ConfigEditor
    | ConfigValueRejected
    | DiagnosticsReport
    | UsageReport
    | FolderTrustLocal
    | ReplayEvents
    | ReplayDone
    | UserMessageAccepted
    | DataBackupPlan
    | DataBackupDone
    | UndoSize
    | ServerReached
    | UsageExported
    | AuditRows
    | AuditExported
    | SupportBundlePlan
    | SupportBundleSaved
    | LogTrimmed
    | ConversationHistory
    | HistoryPart
    | ArtifactReady
    | ArtifactList
    | Artifact
    | ArtifactChunk
    | Ping
    | Error
    | ScreenFrame
    | CuKillState
    | CuSession
    | FocusWindow
    | AgentBrowserFirstUse
    | DesignHit
    | CuPermissions
    | JobList
    | CodeFeed
    | JobRuns
    | JobDraftReply
    | JobTemplates
    | SessionJobSource
    | ReadAloudState
    | ReadAloudAudio
    | EmailTestResult
    | GithubStatus
    | MicrosoftStatus
    | GoogleStatus
    | GrokCommands
    | GrokPlan
    | GrokMode
    | GrokPreview
    | GrokSessionList
    | GrokExtensions
    | Transcript,
    Field(discriminator="type"),
]


_MessageT = TypeVar("_MessageT")


def _name_in_union(model: type[BaseModel]) -> str:
    """What pydantic calls *model* when it lists the members of a union."""
    name = model.__name__
    for check in model.__pydantic_decorators__.model_validators.values():
        if check.info.mode != "before":
            name = f"function-{check.info.mode}[{check.func.__name__}(), {name}]"
    return name


class _MessageReader(Generic[_MessageT]):
    """Reads one of a union's messages with the one model its type names.

    A model is built when the first message of its type comes (TD-5572), so
    the union as a whole is never built. A refusal is worded as the union's
    own: it begins with the names of all its models, and every place in it
    begins with the message's type.
    """

    def __init__(self, union: Any) -> None:
        self._union = union
        self._models: dict[str, type[BaseModel]] = {
            name: model
            for model in get_args(get_args(union)[0])
            for name in get_args(model.model_fields["type"].annotation)
        }

    def read(self, data: dict[str, Any]) -> _MessageT:
        """*data* as a message, or pydantic's ``ValidationError``."""
        model = self._models.get(data["type"])
        if model is None:
            whole: TypeAdapter[_MessageT] = TypeAdapter(self._union)
            return whole.validate_python(data)
        try:
            return cast("_MessageT", model.model_validate(data))
        except ValidationError:
            return cast("_MessageT", self._refuse(model, data))

    def _refuse(self, model: type[BaseModel], data: dict[str, Any]) -> Any:
        """Read *data* once more as the union of this one model."""
        names = ",".join(map(_name_in_union, get_args(get_args(self._union)[0])))
        schema = core_schema.tagged_union_schema(
            {data["type"]: model.__pydantic_core_schema__}, discriminator="type"
        )
        title = core_schema.CoreConfig(title=f"tagged-union[{names}]")
        return SchemaValidator(schema, title).validate_python(data)


_client_messages: _MessageReader[ClientMessageT] = _MessageReader(ClientMessageT)
_daemon_events: _MessageReader[DaemonEventT] = _MessageReader(DaemonEventT)

# Known message types for explicit unknown-type detection
_KNOWN_CLIENT_TYPES = frozenset(
    {
        "hello",
        "browser_logins_list",
        "browser_logins_import",
        "browser_login_remove",
        "browser_import_file_delete",
        "pair",
        "open_workspace",
        "user_message",
        "send_queued",
        "remove_queued",
        "edit_rule",
        "remove_rule",
        "load_history",
        "submit_line_comments",
        "approve",
        "alert_seen",
        "deny",
        "always_allow",
        "always_allow_tool",
        "answer_question",
        "review_plan",
        "list_policy_rules",
        "revoke_policy_rule",
        "fork_from",
        "retry_turn",
        "end_wait",
        "compact_context",
        "set_branch",
        "preview_restore_files",
        "open_result",
        "show_turn_changes",
        "extract_attachment",
        "restore_files",
        "set_skip_all_approvals",
        "set_load_global_memory",
        "set_judgments",
        "set_coworker",
        "set_awake_on_battery",
        "set_closed_space",
        "set_voice",
        "set_cu_indicators",
        "set_cu_policy",
        "restore_last_good_config",
        "decide_folder_trust",
        "revoke_folder_trust",
        "set_workspace_pin",
        "resume",
        "cancel",
        "stop_turn",
        "run_verify",
        "deny_verify",
        "attach",
        "detach",
        "set_tier",
        "set_effort",
        "set_fast",
        "set_ultracode",
        "set_plan",
        "set_permissions",
        "answer_held_asks",
        "set_session_preset",
        "switch_preset",
        "check_presets",
        "get_preset_roles",
        "get_instruction_stack",
        "get_hooks",
        "list_instructions",
        "list_commands",
        "list_memory",
        "save_memory",
        "create_rule",
        "get_charter",
        "save_charter",
        "start_autonomy",
        "list_pins",
        "search_sessions",
        "add_pin",
        "remove_pin",
        "memory_accept",
        "memory_edit",
        "memory_reject",
        "steering_accept",
        "steering_edit",
        "steering_reject",
        "end_session",
        "shutdown",
        "drain",
        "list_sessions",
        "new_session",
        "archive_session",
        "set_session_star",
        "delete_session",
        "move_session",
        "rename_session",
        "close_worktree",
        "get_setup_state",
        "set_api_key",
        "validate_api_key",
        "list_endpoint_models",
        "scan_local_servers",
        "add_model",
        "test_model",
        "delete_api_key",
        "set_preset",
        "duplicate_preset",
        "add_grok_preset",
        "set_preset_label",
        "delete_preset",
        "set_engine",
        "set_grok_mode",
        "run_grok_command",
        "list_grok_sessions",
        "open_in_terminal",
        "approve_grok_plan",
        "list_grok_extensions",
        "set_spend_cap",
        "trust_workspace_config",
        "set_tier_slug",
        "split_shared_role",
        "set_brain_every_message",
        "refresh_model_cards",
        "set_tier_context_window",
        "set_prompt_cache",
        "set_credential",
        "delete_credential",
        "set_tier_credential",
        "set_mcp_server",
        "delete_mcp_server",
        "set_mcp_secret",
        "delete_mcp_secret",
        "run_diagnostics",
        "get_usage",
        "plan_data_backup",
        "continue_with_backup",
        "get_undo_size",
        "reach_server",
        "free_up_undo",
        "export_usage",
        "get_audit_rows",
        "export_audit",
        "plan_support_bundle",
        "save_support_bundle",
        "list_artifacts",
        "open_artifact",
        "read_artifact_chunk",
        "design_hit_test",
        "check_cu_permissions",
        "reset_cu_permissions",
        "set_cu_kill",
        "set_remote_attach",
        "rotate_remote_token",
        "start_pairing",
        "cancel_pairing",
        "remove_remote_device",
        "set_phone_permission",
        "set_device_trust",
        "preview_mcp_import",
        "import_mcp_servers",
        "add_machine",
        "remove_machine",
        "list_machines",
        "reconnect_machine",
        "list_jobs",
        "get_code_feed",
        "save_job",
        "delete_job",
        "restore_job",
        "parse_job",
        "run_job",
        "stop_job",
        "list_job_runs",
        "list_job_templates",
        "save_job_template",
        "dismiss_schedule_proposal",
        "worker_stop",
        "delete_job_template",
        "get_session_job_source",
        "transcribe",
        "install_read_aloud",
        "read_aloud",
        "stop_read_aloud",
        "set_email_notify",
        "test_email",
        "get_config_editor",
        "set_config_value",
        "reset_config_value",
        "github_connect",
        "github_disconnect",
        "microsoft_connect",
        "microsoft_disconnect",
        "google_connect",
        "google_disconnect",
    }
)
_KNOWN_EVENT_TYPES = frozenset(
    {
        "chat_recovered",
        "browser_logins",
        "browser_import_file_deleted",
        "session_state",
        "conversation_reset",
        "files_restore_preview",
        "result_file",
        "turn_changes",
        "attachment_extracted",
        "files_restored",
        "user_turn",
        "queued_messages",
        "assistant_delta",
        "assistant_model",
        "assistant_reasoning",
        "assistant_retract",
        "tool_call",
        "tool_result",
        "shell_output",
        "tool_progress",
        "approval_request",
        "approval_answered",
        "question_request",
        "question_answered",
        "plan_review",
        "plan_reviewed",
        "plan_pinned",
        "decision_logged",
        "checkpoint_notice",
        "verify_started",
        "verify_result",
        "cost_update",
        "boundary_update",
        "turn_complete",
        "turn_resumed",
        "turn_retried",
        "provider_retry",
        "tier_state",
        "chat_permissions",
        "asks_waiting",
        "context_compacted",
        "context_usage",
        "task_list",
        "todo_loop",
        "goal_check",
        "shell_jobs",
        "turn_wait",
        "worktree_state",
        "stop_check",
        "hook_run",
        "hooks_state",
        "session_goal",
        "steering_reloaded",
        "rule_activated",
        "steering_written",
        "tier_switched",
        "model_fallback",
        "instruction_stack",
        "instruction_files",
        "command_list",
        "context_pins",
        "session_search_results",
        "memory_files",
        "charter",
        "autonomy_start",
        "autonomy_summary",
        "memory_proposal",
        "memory_proposal_decision",
        "steering_proposal",
        "schedule_proposal",
        "schedule_proposal_decision",
        "worker_jobs",
        "worker_result",
        "worker_run_started",
        "steering_decision",
        "session_list",
        "policy_rules",
        "setup_state",
        "pairing_code",
        "pairing_completed",
        "phone_change",
        "store_recovered",
        "event_unreadable",
        "phone_permission_lapsed",
        "mcp_import_preview",
        "machine_list",
        "drain_result",
        "alerts",
        "alert",
        "alert_over",
        "api_key_validated",
        "endpoint_models",
        "local_servers",
        "model_tested",
        "preset_readiness",
        "preset_roles",
        "config_editor",
        "config_value_rejected",
        "diagnostics_report",
        "folder_trust_local",
        "replay_events",
        "replay_done",
        "user_message_accepted",
        "data_backup_plan",
        "data_backup_done",
        "undo_size",
        "server_reached",
        "usage_report",
        "usage_exported",
        "audit_rows",
        "audit_exported",
        "support_bundle_plan",
        "support_bundle_saved",
        "log_trimmed",
        "conversation_history",
        "history_part",
        "artifact_ready",
        "artifact_list",
        "artifact",
        "artifact_chunk",
        "ping",
        "error",
        "screen_frame",
        "cu_kill_state",
        "cu_session",
        "focus_window",
        "agent_browser_first_use",
        "design_hit",
        "cu_permissions",
        "job_list",
        "code_feed",
        "job_runs",
        "job_draft",
        "job_templates",
        "session_job_source",
        "grok_commands",
        "grok_plan",
        "grok_mode",
        "grok_preview",
        "grok_session_list",
        "grok_extensions",
        "transcript",
        "read_aloud_state",
        "read_aloud_audio",
        "email_test_result",
        "github_status",
        "microsoft_status",
        "google_status",
    }
)


class UnknownMessageTypeError(HandshakeError):
    """Raised when a message has an unrecognized `type`."""

    def __init__(self, message_type: str) -> None:
        super().__init__(
            "unknown_message",
            f"Unknown message type {message_type!r}. Check the protocol version and message name.",
        )


def _check_known_type(data: dict[str, Any], known_types: frozenset[str]) -> None:
    """Raise UnknownMessageTypeError if the type field is not in known_types."""
    msg_type = data.get("type")
    if isinstance(msg_type, str) and msg_type not in known_types:
        raise UnknownMessageTypeError(msg_type)


#: Messages whose input may hold an MCP server's token (TD-5110), or a value
#: typed into Settings → Configuration (TD-5203): their parse errors give
#: the reasons and never the input.
_MCP_VALUE_VERBS = frozenset(
    {
        "set_mcp_server",
        "delete_mcp_server",
        "set_mcp_secret",
        "delete_mcp_secret",
        "preview_mcp_import",
        "import_mcp_servers",
        "set_config_value",
        "reset_config_value",
    }
)


def parse_client_message(raw: str, *, loads: Callable[[str], Any] = valid_json) -> ClientMessageT:
    """Parse a raw JSON string into a typed client message.

    A connection's first message comes with ``json.loads``: half a character
    in its token or code makes it malformed, not another token (TD-5569).

    Raises:
        HandshakeError: If the message is malformed or has an unknown type.
    """
    try:
        data = loads(raw)
    except json.JSONDecodeError as e:
        raise HandshakeError("bad_request", f"Invalid JSON: {e}") from e
    except RecursionError:  # json nests deeper than Python's stack (TD-5574)
        raise HandshakeError("bad_request", "Invalid JSON: nested too deeply") from None
    if not isinstance(data, dict):
        raise HandshakeError("bad_request", "Message must be a JSON object")
    if "type" not in data or not isinstance(data["type"], str):
        raise HandshakeError("bad_request", "Message missing string 'type' field")

    _check_known_type(data, _KNOWN_CLIENT_TYPES)

    try:
        return _client_messages.read(data)
    except ValueError as e:
        if data["type"] == "add_machine":
            # A validation message quotes its input, so it would echo a code.
            raise HandshakeError(
                "bad_request", "Malformed add_machine: give a link, or host, port and code."
            ) from None
        if data["type"] == "set_email_notify":
            # Same reason: the input may be the SMTP password (TD-3820).
            raise HandshakeError(
                "bad_request",
                "Malformed set_email_notify: check the email settings fields.",
                _refused_fields(e),
            ) from None
        if data["type"] in _MCP_VALUE_VERBS and isinstance(e, ValidationError):
            # The reasons without the input, which may be a token (TD-5110).
            reasons = "; ".join(
                f"{'.'.join(str(part) for part in err['loc'][1:]) or 'message'}: {err['msg']}"
                for err in e.errors(include_url=False, include_input=False, include_context=False)
            )
            raise HandshakeError(
                "bad_request", f"Malformed {data['type']}: {reasons}", _refused_fields(e)
            ) from None
        raise HandshakeError("bad_request", str(e), _refused_fields(e)) from e


def _refused_fields(error: ValueError) -> dict[str, str] | None:
    """The reasons by field, without the input (the first part is the message type)."""
    return (field_reasons(error, under=1) or None) if isinstance(error, ValidationError) else None


#: How the log writes an event: its type first.
_TYPE_FIRST = '{"type":"'
_EVENT_MODELS: dict[str, type[DaemonEvent]] = {
    name: model
    for model in get_args(get_args(DaemonEventT)[0])
    for name in get_args(model.model_fields["type"].annotation)
}


def parse_daemon_event(raw: str) -> DaemonEventT:
    """Parse a raw JSON string into a typed daemon event.

    Raises:
        HandshakeError: If the event is malformed or has an unknown type.
    """
    # Straight from the text, in two thirds of the time: a chat's log is thousands of
    # these (TD-5578). What it does not take is read again below, which says why
    # or takes it after all (half of a character pair, a deeply nested value).
    if raw.startswith(_TYPE_FIRST):
        model = _EVENT_MODELS.get(raw[len(_TYPE_FIRST) : raw.find('"', len(_TYPE_FIRST))])
        if model is not None:
            with contextlib.suppress(ValueError):
                return cast("DaemonEventT", model.model_validate_json(raw))
    try:
        data = valid_json(raw)
    except json.JSONDecodeError as e:
        raise HandshakeError("bad_request", f"Invalid JSON: {e}") from e
    if not isinstance(data, dict):
        raise HandshakeError("bad_request", "Event must be a JSON object")
    if "type" not in data or not isinstance(data["type"], str):
        raise HandshakeError("bad_request", "Event missing string 'type' field")

    _check_known_type(data, _KNOWN_EVENT_TYPES)

    try:
        return _daemon_events.read(data)
    except ValueError as e:
        raise HandshakeError("bad_request", str(e)) from e


_MALFORMED_HELLO = "Malformed hello message"


def parse_hello(raw: str) -> Hello:
    """Parse a raw JSON string into a Hello message (for the handshake).

    The error is fixed text: a validation message echoes its input, and
    the handshake rejection is logged and sent back, so it would carry
    the token. An unknown ``type`` stays ``unknown_message``.
    """
    try:
        msg = parse_client_message(raw, loads=json.loads)
    except UnknownMessageTypeError:
        raise
    except HandshakeError:
        raise HandshakeError("bad_request", _MALFORMED_HELLO) from None
    if not isinstance(msg, Hello):
        raise HandshakeError("bad_request", _MALFORMED_HELLO)
    return msg


def build_hello_ack(
    machine_id: str | None = None,
    desktop_name: str | None = None,
    *,
    alerts: bool = True,
    engine_version: str | None = None,
) -> str:
    """Build the server's handshake acknowledgement.

    ``machine_id`` and ``desktop_name`` (TD-5015) say which computer this
    is, so a hub can tell "same computer at a new address" and "this is
    me". Sent only after the token checked out. ``message_ids`` (TD-5508):
    this daemon takes a ``user_message``'s ``message_id``, and passes it on
    for a chat on another computer; one that does not would drop it there.
    ``retry_turn`` (TD-5530): it can run a failed turn again. ``alerts``
    (TD-5599): it sends a paired phone its alerts; False tells a client
    that asked for them and is no paired phone that none will come.
    ``engine_version`` (TD-5603): this daemon's own.
    """
    payload: dict[str, Any] = {
        "type": "hello_ack",
        "version": PROTOCOL_VERSION,
        "message_ids": True,
        "retry_turn": True,
        "alerts": alerts,
    }
    if machine_id is not None:
        payload["machine_id"] = machine_id
    if desktop_name is not None:
        payload["desktop_name"] = desktop_name
    if engine_version is not None:
        payload["engine_version"] = engine_version
    return json.dumps(payload)


def handshake_type(raw: str) -> str | None:
    """The ``type`` of a first frame, or None when it has none.

    Only picks the path (``pair`` or ``hello``); each path parses and
    rejects the frame itself.
    """
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("type")
    return kind if isinstance(kind, str) else None


def parse_pair(raw: str) -> Pair:
    """Parse a first-frame ``pair`` (TD-5014). Anything else is bad_request.

    The error never quotes the frame: a validation message echoes its
    input, and the handshake rejection is logged, so it would log the code.
    """
    try:
        msg = parse_client_message(raw, loads=json.loads)
    except HandshakeError:
        raise HandshakeError(
            "bad_request", "Malformed pair message: it needs code, device_name and version."
        ) from None
    if not isinstance(msg, Pair):
        raise HandshakeError("bad_request", "Expected a pair message")
    return msg


def build_pair_ok(
    device_id: str,
    device_name: str,
    token: str,
    desktop_name: str,
    machine_id: str | None = None,
) -> str:
    """The redeem reply (TD-5014). Out-of-band like ``hello_ack``: no seq.

    Carries the device's key, so it goes straight to the socket — never
    through a log or the event funnel. ``machine_id`` (TD-5015) is this
    computer's identity, for a hub pairing it.
    """
    payload: dict[str, Any] = {
        "type": "pair_ok",
        "version": PROTOCOL_VERSION,
        "device_id": device_id,
        "device_name": device_name,
        "token": token,
        "desktop_name": desktop_name,
    }
    if machine_id is not None:
        payload["machine_id"] = machine_id
    return json.dumps(payload)


def build_ping() -> str:
    """Build the application-level liveness frame (TD-1716)."""
    return Ping().model_dump_json()


def build_error(
    code: str,
    message: str,
    session_id: str | None = None,
    machine: str | None = None,
    in_reply_to: str | None = None,
    tool_call_id: str | None = None,
    proposal_id: str | None = None,
    comment_ids: list[str] | None = None,
    fields: dict[str, str] | None = None,
    files: list[str] | None = None,
    check_lacks: bool | None = None,
) -> str:
    """Build a typed error message.

    The message passes through the shared redaction chokepoint (TD-1405):
    this envelope bypasses the event log — it is written straight to the
    socket — so it must scrub here rather than rely on ``event_log.add``.
    ``session_id`` (optional, TD-1711) lets the UI attribute the error to
    the session whose message was refused. ``machine`` (TD-5015) marks an
    error that came from, or is about, a paired computer. ``in_reply_to``
    (TD-5144) names the client message type the error answers,
    ``tool_call_id`` (TD-5599) the call that a refused answer was for,
    ``proposal_id`` (TD-5158) the steering proposal it was about, and
    ``comment_ids`` (TD-5132) the line comments a refused send carried.
    ``fields`` (TD-5537) gives the reason for each field of a refused form,
    and ``files`` (TD-5581) the uncommitted files of a worktree, or the result
    that a refused ``open_result`` asked for (TD-5601).
    ``check_lacks`` (TD-5608) says that a merge may go without the check.
    """
    payload: dict[str, str | bool | list[str] | dict[str, str]] = {
        "type": "error",
        "code": code,
        "message": redact_secrets(message),
    }
    if session_id is not None:
        payload["session_id"] = session_id
    if machine is not None:
        payload["machine"] = machine
    if in_reply_to is not None:
        payload["in_reply_to"] = in_reply_to
    if tool_call_id is not None:
        payload["tool_call_id"] = tool_call_id
    if proposal_id is not None:
        payload["proposal_id"] = proposal_id
    if comment_ids is not None:
        payload["comment_ids"] = comment_ids
    if fields:
        payload["fields"] = {name: redact_secrets(why) for name, why in fields.items()}
    if files is not None:
        payload["files"] = [redact_secrets(name) for name in files]
    if check_lacks is not None:
        payload["check_lacks"] = check_lacks
    return json.dumps(payload)


# Fields that carry file bytes as base64, by message type (TD-5143). The rest of
# the frame is still scrubbed; a value that is not pure base64 is scrubbed as usual.
_WIRE_SCRUB_EXEMPT: dict[str, str] = {"artifact_chunk": "data_b64"}
_BASE64_LETTERS = string.ascii_letters + string.digits + "+/"


def _is_base64(text: str) -> bool:
    """Whether *text* is base64 letters, then at most two ``=``."""
    letters = text.rstrip("=")
    return len(text) - len(letters) <= 2 and not letters.strip(_BASE64_LETTERS)


def scrub_wire_json(payload: str) -> str:
    """Redact secret-shaped strings in a serialized daemon→client frame.

    The daemon's reply funnel runs every direct reply through here
    (TD-4802): connection-scoped replies (``session_list``,
    ``memory_files``, ``setup_state``, …) bypass the session event log,
    where redaction normally happens at insertion, and their payloads can
    be user text — a session title is the first user message.  Idempotent:
    a frame already scrubbed at insertion passes through unchanged.

    One targeted exemption (TD-5143): ``artifact_chunk.data_b64`` is file
    bytes. Base64 can spell ``AKIA…`` by chance, and scrubbing it would
    corrupt the chunk on every retry, so the file could never verify. The
    field is held out only while it is pure base64.
    """
    obj = json.loads(payload)
    held: tuple[str, str] | None = None
    if isinstance(obj, dict):
        field = _WIRE_SCRUB_EXEMPT.get(str(obj.get("type")))
        value = obj.get(field) if field else None
        if field and isinstance(value, str) and _is_base64(value):
            held = (field, obj.pop(field))
    out = redact_structure(obj)
    if held is not None and isinstance(out, dict):
        out[held[0]] = held[1]
    return json.dumps(out, ensure_ascii=False)


def validate_hello(hello: Hello) -> None:
    """Validate the version and token of a parsed hello message."""
    validate_version(hello.version)
