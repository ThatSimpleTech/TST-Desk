"""On-disk session transcript and model conversation.

The registry (``sessions.json``) is only a list. Claude-like revive needs
the actual chat. This module writes what happened — events as they were
logged, conversation as the loop last had it — and refuses to invent
either on read. A session with no files here is an ``interrupted``
tombstone, not an empty thread pretending to be the old one.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass, fields
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

from .config import DEFAULT_LOG_MAX_EVENTS
from .conversation_rebuild import rebuilt
from .data_version import read_only
from .earlier_messages import Earlier, add_events
from .event_memory import share_repeated
from .logging import get_logger, redact_secrets
from .protocol import DaemonEvent, EventUnreadable, HandshakeError, parse_daemon_event
from .provider import ChatMessage, FunctionCall, MessageContent, ToolCall
from .reply_sides import has_been_asked, show_again, sort_log
from .store_recovery import keep_damaged, note_kept, set_aside
from .tools.typed_text import mask_typed_json
from .turn_card import with_cards
from .turn_seal import began_before, ends_by_cancel
from .valid_text import valid_json, valid_json_text
from .yes_seal import YesSeal

log = get_logger("tstd.session_persist")

_EVENTS = "events.jsonl"
# How much of a log's end the start-up check reads (PERF-02).
_TAIL_BYTES = 64 * 1024
_CONVERSATION = "conversation.json"
# The messages from the part of the log that was let go (TD-5574).
_EARLIER = "earlier.json"
# Messages the daemon accepted that no turn has started yet (TD-5155).
_QUEUED = "queued.json"
# One of them with its pictures: written once, so that the list stays small (TD-5587).
_QUEUED_PARTS = "queued-*.json"
# The ids of the messages the daemon accepted, one a line (TD-5508).
_ACCEPTED = "accepted_ids.txt"
# TD-5587: where the open turn stands (turn_place.py). Gone once it has ended.
_TURN = "turn.json"
_ASKS = "asks.json"
# TD-5587: how far an unattended run is (autonomy/kept.py). Gone once it is over.
_RUN = "run.json"
# TD-5602: the processes of its background commands, for a start after a crash
# (left_processes.py). Gone once none runs.
_JOBS = "jobs.json"
# MCP tools ``tool_search`` loaded (TD-5127). The conversation alone loses
# them: compaction folds the calls that used them into a summary.
_MCP_TOOLS = "mcp_tools.json"
# Over the cap, the window is trimmed this fraction below it (TD-5193), so
# a long streamed reply rewrites the file once per that many events, not
# on every one. Caps under ten trim to exactly the cap.
_TRIM_SLACK_DIVISOR = 10


def _write_all(fd: int, text: str) -> None:
    """Write ``text`` fully to ``fd``, looping past partial ``os.write`` calls."""
    view = memoryview(text.encode("utf-8"))
    while view:
        view = view[os.write(fd, view) :]


def _parts_file(message_id: str) -> str:
    """The file with a queued message's pictures. The id is whatever its sender named it."""
    named = hashlib.sha256(message_id.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return _QUEUED_PARTS.replace("*", named)


def _replace_with(path: Path, text: str) -> None:
    """Swap ``text`` in for ``path`` through a temp file only this call uses.

    A shared temp name let one writer rename away another's file, so the
    second rename failed and that write was lost (TD-5016). ``mkstemp``
    creates the file 0600 in the same syscall: no world-readable instant.
    A failed write removes its own temp file before the error goes up.
    """
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        try:
            _write_all(fd, text)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@dataclass(frozen=True)
class AppendResult:
    """What the on-disk window looks like after one append."""

    earliest_seq: int
    trimmed: bool


@dataclass(frozen=True)
class _OnDisk:
    """What this writer last left in one session's events file (TD-5193).

    An append trusts these counts only while the file still has the
    ``stamp`` taken right after this writer's own last write; a file
    someone else changed, or one never seen, is read once to rebuild them.
    """

    stamp: tuple[int, int, int]
    count: int
    earliest_seq: int
    last_seq: int


def _stamp(st: os.stat_result) -> tuple[int, int, int]:
    """Which file, and how long: what an append or a rewrite by anyone changes.

    Not the modification time: some file systems settle it only when the
    handle closes, so it would look changed on every append there.
    """
    return (st.st_dev, st.st_ino, st.st_size)


def _stamp_of(path: Path) -> tuple[int, int, int]:
    """``_stamp`` through an open handle, as an append takes it (``fstat``, not ``stat``)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        return _stamp(os.fstat(fd))
    finally:
        os.close(fd)


def _ends_mid_line(path: Path) -> bool:
    """True when the file's last byte is not a newline (a write cut short)."""
    try:
        with path.open("rb") as f:
            if f.seek(0, os.SEEK_END) == 0:
                return False
            f.seek(-1, os.SEEK_END)
            return f.read(1) != b"\n"
    except OSError:
        return False


@dataclass(frozen=True)
class LoadedSession:
    """What disk actually had. ``conversation is None`` means no snapshot."""

    events: list[DaemonEvent]
    conversation: list[ChatMessage] | None
    #: The snapshot is there and could not be read just now (TD-5605): it may be as good
    #: as ever, so nothing is made in its place.
    unread: bool = False


class LogUnreadError(OSError):
    """A chat's log is there and could not be read just now (TD-5605)."""


@dataclass(frozen=True)
class RebuiltConversation:
    """A chat's messages made anew from its log, and what the damaged file is called now."""

    messages: list[ChatMessage]
    kept_as: str  # "" when there was no file
    gaps: bool = False  # messages from before an edit are missing (``Rebuilt``)


def chat_message_to_dict(message: ChatMessage) -> dict[str, Any]:
    """The OpenAI-shaped dict the provider already uses on the wire.

    Plus ``steer`` on a user message that joined a running turn (TD-5112),
    which the wire never carries, so a restored conversation still knows
    where its turns start, and ``check`` on a done-check's feedback
    (TD-5124), so it still knows which user messages the window numbers.
    ``shown`` and ``corrects`` on a reply (TD-5607): what of it the chat shows. And
    ``turn_id``, the id of the ``user_turn`` that shows a message (TD-5587).
    """
    from .provider import ChatCompletionRequest

    row = ChatCompletionRequest._message_to_dict(message)
    # CU-08: the saved conversation keeps the length of typed text, not the text.
    for call in row.get("tool_calls") or ():
        fn = call.get("function") if isinstance(call, dict) else None
        if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
            fn["arguments"] = mask_typed_json(str(fn.get("name", "")), fn["arguments"])
    if message.steer:
        row["steer"] = True
    if message.check:
        row["check"] = True
    if message.shown is not None:
        row["shown"] = message.shown
    if message.corrects:
        row["corrects"] = True
    if message.turn_id is not None:
        row["turn_id"] = message.turn_id
    for call, saved in zip(message.tool_calls or (), row.get("tool_calls") or (), strict=True):
        for name, value in (call.kept or {}).items():
            saved.setdefault(name, value)
    for name, value in (message.kept or {}).items():
        row.setdefault(name, value)
    return row


#: The fields of a saved message that this version reads or writes, and those of a call in it.
_MESSAGE_FIELDS = frozenset(field.name for field in fields(ChatMessage)) - {"kept"}
_CALL_FIELDS = frozenset(field.name for field in fields(ToolCall)) - {"kept"}


def _unknown(data: dict[str, Any], known: frozenset[str]) -> dict[str, Any] | None:
    """What *data* has beside the *known* fields: a newer version's, kept for it (TD-5605)."""
    return {name: value for name, value in data.items() if name not in known} or None


def _content_from_dict(content: object) -> MessageContent | None:
    """A string, or the text and image_url parts the save path writes.

    Attachments and screenshots are saved as a list of parts (TD-4705).
    Any other part type is still a load error, so nothing is guessed at.
    """
    if content is None or isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise ValueError("content must be a string or a list of parts")
    for part in content:
        if not isinstance(part, dict):
            raise ValueError("content part is not an object")
        kind = part.get("type")
        if kind == "text":
            if not isinstance(part.get("text"), str):
                raise ValueError("text content part needs a string text")
        elif kind == "image_url":
            image = part.get("image_url")
            if not isinstance(image, dict) or not isinstance(image.get("url"), str):
                raise ValueError("image_url content part needs a string url")
        else:
            raise ValueError(f"unknown content part type {kind!r}")
    return cast(list[dict[str, Any]], content)


def chat_message_from_dict(data: dict[str, Any]) -> ChatMessage:
    """Rebuild a conversation row. A missing key is a load error, an unknown one is kept."""
    if not isinstance(data, dict) or "role" not in data:
        raise ValueError("conversation row is not a chat message")
    raw_calls = data.get("tool_calls")
    tool_calls: list[ToolCall] | None = None
    if raw_calls:
        if not isinstance(raw_calls, list):
            raise ValueError("tool_calls must be a list")
        tool_calls = []
        for item in raw_calls:
            if not isinstance(item, dict):
                raise ValueError("tool_call is not an object")
            fn = item.get("function")
            if not isinstance(fn, dict):
                raise ValueError("tool_call function is missing")
            tool_calls.append(
                ToolCall(
                    id=str(item.get("id", "")),
                    function=FunctionCall(
                        name=str(fn.get("name", "")),
                        arguments=valid_json_text(str(fn.get("arguments", ""))),
                    ),
                    kept=_unknown(item, _CALL_FIELDS),
                )
            )
    role = data["role"]
    if role not in ("system", "user", "assistant", "tool"):
        raise ValueError(f"unknown chat role {role!r}")
    content = _content_from_dict(data.get("content"))
    tool_call_id = data.get("tool_call_id")
    if tool_call_id is not None and not isinstance(tool_call_id, str):
        raise ValueError("tool_call_id must be a string")
    raw_details = data.get("reasoning_details")
    reasoning_details: list[dict[str, Any]] | None = None
    if raw_details is not None:
        if not isinstance(raw_details, list) or any(
            not isinstance(item, dict) for item in raw_details
        ):
            raise ValueError("reasoning_details must be a list of objects")
        reasoning_details = raw_details
    steer = data.get("steer", False)
    if not isinstance(steer, bool):
        raise ValueError("steer must be a boolean")
    check = data.get("check", False)
    if not isinstance(check, bool):
        raise ValueError("check must be a boolean")
    shown = data.get("shown")
    if shown is not None and not isinstance(shown, str):
        raise ValueError("shown must be a string")
    corrects = data.get("corrects", False)
    if not isinstance(corrects, bool):
        raise ValueError("corrects must be a boolean")
    turn_id = data.get("turn_id")
    if turn_id is not None and not isinstance(turn_id, str):
        raise ValueError("turn_id must be a string")
    return ChatMessage(
        role=role,
        content=content,
        tool_calls=tool_calls,
        tool_call_id=tool_call_id,
        reasoning_details=reasoning_details,
        steer=steer,
        check=check,
        shown=shown,
        corrects=corrects,
        turn_id=turn_id,
        kept=_unknown(data, _MESSAGE_FIELDS),
    )


@dataclass(frozen=True)
class LogTail:
    """The end of a chat's log (PERF-02): (seq, kind) per line, oldest first."""

    events: tuple[tuple[int, str], ...]
    # The tail reaches the start of the log: nothing older is missing.
    whole: bool

    @property
    def last_seq(self) -> int:
        return self.events[-1][0] if self.events else 0


# The events that start and end a turn. A turn that was cancelled ends in a
# ``session_state``, whose kind is then "cancelled" (TD-5606).
_TURN_STARTS = frozenset({"user_turn", "turn_retried"})
_TURN_EDGES = _TURN_STARTS | {"turn_complete", "cancelled"}


def _kind(row: dict[str, Any]) -> Any:
    """The type of a log's line, or "cancelled" where that ended a turn."""
    kind = row.get("type")
    if kind == "session_state" and ends_by_cancel(row.get("state"), row.get("reason")):
        return "cancelled"
    return kind


def _turn_edge(raw: bytes) -> str | None:
    """The line's type when it starts or ends a turn. Other lines are not parsed."""
    if not any(edge.encode() in raw for edge in _TURN_EDGES):
        return None
    try:
        row = json.loads(raw)
    except ValueError:
        return None
    kind = _kind(row) if isinstance(row, dict) else None
    return kind if kind in _TURN_EDGES else None


def _seq_and_kind(raw: bytes) -> tuple[int, str] | None:
    """The line's seq and kind; None when it is no event."""
    try:
        row = json.loads(raw)
    except ValueError:
        return None
    seq, kind = (row.get("seq"), _kind(row)) if isinstance(row, dict) else (None, None)
    if isinstance(seq, int) and not isinstance(seq, bool) and isinstance(kind, str):
        return seq, kind
    return None


class SessionPersist:
    """One directory per session under ``data_dir/sessions/<id>/``."""

    def __init__(
        self,
        data_dir: Path,
        *,
        log_max_events: int | None = None,
    ) -> None:
        self._root = data_dir / "sessions"
        self._yes_seal = YesSeal(data_dir)
        # Zero/None is a missing cap, not "keep forever".
        if log_max_events is None or log_max_events < 1:
            log_max_events = DEFAULT_LOG_MAX_EVENTS
        self._log_max_events = log_max_events
        self._trim_to = log_max_events - log_max_events // _TRIM_SLACK_DIVISOR
        self._write_lock = threading.Lock()
        # Per session, what the last append left on disk (TD-5193). Guarded
        # by the write lock; rebuilt from the file when missing or stale.
        self._on_disk: dict[str, _OnDisk] = {}
        # The chats that were deleted (TD-5574): a last write that comes after the
        # deletion must not make the folder again, with one line in it.
        self._removed: set[str] = set()

    def dir_for(self, session_id: str) -> Path:
        return self._root / session_id

    def prepare(self, session_id: str) -> None:
        """Create the directory and an empty conversation snapshot.

        New sessions get a snapshot immediately so a crash before the first
        turn still has something honest to restore: no messages, not a
        fabricated history.
        """
        path = self.dir_for(session_id)
        with self._write_lock:
            self._removed.discard(session_id)
            path.mkdir(parents=True, exist_ok=True)
        convo = path / _CONVERSATION
        if not convo.exists():
            self._write_json(convo, [])

    def _folder(self, session_id: str) -> bool:
        """Make the chat's folder when it has none (the write lock held); False when the
        chat was deleted, and nothing is written for it any more."""
        if session_id in self._removed:
            return False
        self.dir_for(session_id).mkdir(parents=True, exist_ok=True)
        return True

    def append_event(self, session_id: str, event: DaemonEvent) -> AppendResult:
        """Append one already-redacted event and keep the file inside the cap.

        Sync: the caller is in ``to_thread``. The new line is written first
        so a seq that reached this call is on disk before rotation. Over
        cap, oldest lines drop and the file is rewritten atomically.

        An append in seq order under the cap is only a write (TD-5193): the
        counts kept from the last append say where the window stands. Every
        streamed delta is an event, so re-reading the whole file here held
        the GIL long enough to starve the loop reading the model's stream.
        The file is read and parsed only when this writer has not seen it
        as it is now (first append after a start, another writer), when an
        append lands out of seq order, or when the window must be trimmed;
        a trim goes a tenth below the cap so the next one is far off.
        """
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return AppendResult(earliest_seq=1, trimmed=False)
        path = self.dir_for(session_id)
        events_path = path / _EVENTS
        line = event.model_dump_json() + "\n"
        with self._write_lock:
            if not self._folder(session_id):
                return AppendResult(earliest_seq=1, trimmed=False)
            known = self._on_disk.pop(session_id, None)
            # Created 0600 in the same syscall: no world-readable instant.
            fd = os.open(events_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if known is not None and _stamp(os.fstat(fd)) != known.stamp:
                    known = None
                if known is None and _ends_mid_line(events_path):
                    # A write cut short (a crash) left half a line. It stays
                    # a line of its own, dropped as malformed on read, and
                    # does not swallow this event.
                    line = "\n" + line
                _write_all(fd, line)
                stamp = _stamp(os.fstat(fd))
            finally:
                os.close(fd)
            events_path.chmod(0o600)
            if (
                known is not None
                and event.seq > known.last_seq
                and known.count < self._log_max_events
            ):
                earliest = known.earliest_seq if known.count else event.seq
                self._on_disk[session_id] = _OnDisk(
                    stamp=stamp, count=known.count + 1, earliest_seq=earliest, last_seq=event.seq
                )
                return AppendResult(earliest_seq=earliest, trimmed=False)
            return self._settle_events(session_id, events_path, event.seq)

    def _settle_events(self, session_id: str, events_path: Path, appended: int) -> AppendResult:
        """Read the whole file, put it in seq order and inside the cap.

        The slow path of ``append_event``; the caller holds the write lock.
        The counts are kept for the next append only when the file is what
        was read and rewritten here: a failed rewrite leaves them unknown.
        """
        kept, trimmed = self._read_and_settle(session_id, events_path)
        earliest = kept[0].seq if kept else appended
        return AppendResult(earliest_seq=earliest, trimmed=trimmed)

    def _read_and_settle(
        self, session_id: str, path: Path, *, strict: bool = False
    ) -> tuple[list[DaemonEvent], bool]:
        """The events to keep of the file at *path*, and whether others were dropped.

        The caller holds the write lock.
        """
        read = self._read_events(path)
        if read is None and strict:
            raise LogUnreadError(f"the log of chat {session_id} could not be read")
        loaded = [] if read is None else read
        out_of_order = any(a.seq > b.seq for a, b in pairwise(loaded))
        if out_of_order:
            loaded.sort(key=lambda event: event.seq)
        kept = self._window(loaded)
        written = True
        if out_of_order or len(kept) < len(loaded):
            # What the person and the replies said is kept first (TD-5574): a log
            # that cannot be shortened now is the next append's work again.
            gone = sort_log(loaded)[: len(loaded) - len(kept)]
            written = self._keep_messages(session_id, gone) and self._rewrite_events(path, kept)
        with contextlib.suppress(OSError):
            # Half a line at the end (a crash): the next append sees to it.
            if written and read is not None and not _ends_mid_line(path):
                self._on_disk[session_id] = _OnDisk(
                    stamp=_stamp_of(path),
                    count=len(kept),
                    earliest_seq=kept[0].seq if kept else 0,
                    last_seq=kept[-1].seq if kept else 0,
                )
        return kept, len(kept) < len(loaded)

    def _keep_messages(self, session_id: str, gone: list[DaemonEvent]) -> bool:
        """Put the messages in *gone* into the chat's own file of them (TD-5574)."""
        if not gone or read_only() is not None:
            return True
        path = self.dir_for(session_id) / _EARLIER
        try:
            earlier = add_events(self._read_earlier(path), gone)
            _replace_with(path, earlier.model_dump_json(exclude_defaults=True))
        except OSError as e:
            log.warning(  # the log stays as long as it is, until the next try
                "failed to rotate session events",
                extra={
                    "extra_fields": {"session_id": session_id, "error": str(e), "file": _EARLIER}
                },
            )
            return False
        return True

    @staticmethod
    def _read_earlier(path: Path) -> Earlier | None:
        try:
            return Earlier.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return None
        except ValueError as e:
            log.warning(
                "a chat's earlier messages are unreadable",
                extra={"extra_fields": {"path": str(path), "error": str(e)}},
            )
            keep_damaged(path, "earlier", e)
            return None

    def load_earlier(self, session_id: str) -> Earlier | None:
        """What was said before the log begins, or None (TD-5574)."""
        try:
            with self._write_lock:
                return self._read_earlier(self.dir_for(session_id) / _EARLIER)
        except OSError as e:
            log.warning(
                "a chat's earlier messages could not be read",
                extra={"extra_fields": {"session_id": session_id, "error": str(e)}},
            )
            return None

    def save_conversation(self, session_id: str, messages: list[ChatMessage]) -> None:
        """Replace the snapshot. Under the write lock, like every other writer."""
        payload = [chat_message_to_dict(m) for m in messages]
        # The system prompt carries the project's trusted steering files as
        # they are, values that look like keys included (audit of 0.5.12):
        # the loop rebuilds it before every model call, so the saved copy is
        # redacted. Compaction summaries are system messages too, and are
        # redacted as the manager asked; they are not rebuilt, so a revived
        # chat's summaries read [REDACTED] where a value was.
        for row in payload:
            if row.get("role") == "system" and isinstance(row.get("content"), str):
                row["content"] = redact_secrets(row["content"])
        path = self.dir_for(session_id)
        with self._write_lock:
            if self._folder(session_id):
                self._write_json(path / _CONVERSATION, payload)

    def save_queue(self, session_id: str, entries: list[dict[str, Any]]) -> None:
        """Replace the queued-message file; an empty queue removes it (TD-5155).

        Under the write lock, through a temp file and a rename, 0600 like
        the conversation. The ``parts`` of an entry go in a file of their
        own, before the list names it, and go when the list no longer does.

        Raises:
            OSError: The file could not be written or removed. Unlike the
                other snapshots this is not only logged: the session decides,
                and a send it cannot save is refused (TD-5158).
        """
        path = self.dir_for(session_id)
        with self._write_lock:
            if not self._folder(session_id):
                if entries:
                    raise FileNotFoundError(f"chat {session_id} was deleted")
                return
            pictures: set[Path] = set()
            rows = []
            for entry in entries:
                if (parts := entry.get("parts")) is not None:
                    file = path / _parts_file(str(entry["id"]))
                    if not file.exists():
                        _replace_with(file, json.dumps(parts))
                    pictures.add(file)
                    entry = {name: value for name, value in entry.items() if name != "parts"}
                rows.append(entry)
            if rows:
                _replace_with(path / _QUEUED, json.dumps(rows))
            else:
                (path / _QUEUED).unlink(missing_ok=True)
            if read_only() is not None:  # UPGRADE-02: a newer version's folder
                return
            for file in set(path.glob(_QUEUED_PARTS)) - pictures:
                with contextlib.suppress(OSError):  # the message is out of the list
                    file.unlink()

    def load_queue(self, session_id: str) -> list[dict[str, Any]]:
        """The queued-message rows on disk, or [] when there are none (TD-5155).

        Rows that are not objects are skipped; the caller checks fields. A row
        whose pictures are there has them in ``parts``.
        """
        path = self.dir_for(session_id) / _QUEUED
        if not path.is_file():
            return []
        try:
            raw = valid_json(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            log.warning(
                "queued messages unreadable",
                extra={"extra_fields": {"session_id": session_id, "error": str(e)}},
            )
            keep_damaged(path, "queue", e)
            return []
        if not isinstance(raw, list):
            log.warning(
                "queued messages are not a list", extra={"extra_fields": {"session_id": session_id}}
            )
            keep_damaged(path, "queue")
            return []
        rows = [row for row in raw if isinstance(row, dict)]
        for row in rows:
            if row.get("images_dropped"):
                # Without them the message goes as text that says what is missing.
                with contextlib.suppress(OSError, ValueError):
                    file = path.with_name(_parts_file(str(row.get("id"))))
                    row["parts"] = json.loads(file.read_text(encoding="utf-8"))
        return rows

    def queued_rows(self, session_id: str) -> list[dict[str, Any]]:
        """The queued messages, without their pictures. Only a look: what is damaged is
        found, kept and told by :meth:`load_queue`."""
        try:
            raw = valid_json((self.dir_for(session_id) / _QUEUED).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []

    def save_turn(self, session_id: str, row: dict[str, Any] | None) -> None:
        """Replace the file that says where the open turn stands; None removes it (TD-5587).

        ``sum`` tells :meth:`load_turn` that the rest is what was written here.

        Raises:
            OSError: The file could not be written or removed.
        """
        self._save_row(session_id, _TURN, row)

    def save_run(self, session_id: str, row: dict[str, Any] | None) -> None:
        """Replace the file that says how far an unattended run is; None removes it (TD-5587).

        Sealed with the app's integrity key (W3A-14) so a same-user process cannot widen a
        resumed run's charter across a restart.

        Raises:
            OSError: The file could not be written or removed.
        """
        if row is not None:
            row = self._yes_seal.seal(session_id, row, kind="run")
        self._save_row(session_id, _RUN, row)

    def load_run(self, session_id: str) -> object:
        """What that file holds, or None when there is none, it cannot be read, or it is not
        signed as the app wrote it: then the run has ended with TST Desk."""
        row = self._load_row(session_id, _RUN)
        return self._yes_seal.judged(session_id, row, kind="run") if isinstance(row, dict) else None

    def save_asks(self, session_id: str, row: dict[str, Any] | None) -> None:
        """Replace the file with what waits for the person at the end; None removes it
        (TD-5593).

        Raises:
            OSError: The file could not be written or removed.
        """
        if row is not None:
            row = self._yes_seal.seal(session_id, row)
        self._save_row(session_id, _ASKS, row)

    def save_jobs(self, session_id: str, row: dict[str, Any] | None) -> None:
        """Replace the file with the processes of the chat's background commands; None removes
        it (TD-5602).

        Raises:
            OSError: The file could not be written or removed.
        """
        self._save_row(session_id, _JOBS, row)

    def _save_row(self, session_id: str, name: str, row: dict[str, Any] | None) -> None:
        path = self.dir_for(session_id) / name
        with self._write_lock:
            if row is None:
                if read_only() is None:  # UPGRADE-02: a newer version's folder
                    path.unlink(missing_ok=True)
                return
            if self._folder(session_id):
                _replace_with(path, json.dumps({**row, "sum": _sum(row)}))

    def load_turn(self, session_id: str) -> object:
        """What that file holds, or None when there is none, it cannot be read, or it is not
        as it was written: a turn that took up a wrong place failed, and the chat with it.

        The turn that a damaged one was about is sealed, as before there was this file, and
        its end removes it: it held nothing of the person's.
        """
        return self._load_row(session_id, _TURN)

    def load_asks(self, session_id: str) -> object:
        """What waits for the person at the end; None when nothing does, the file cannot be
        read, or it is not as the app wrote it: the agent asks again when it needs it."""
        row = self._load_row(session_id, _ASKS)
        return self._yes_seal.judged(session_id, row) if isinstance(row, dict) else None

    def load_jobs(self, session_id: str) -> object:
        """Which processes a crash left; None when TST Desk ended them itself, or the file is
        not as it was written: then nothing is ended on its word."""
        return self._load_row(session_id, _JOBS)

    def _load_row(self, session_id: str, name: str) -> object:
        try:
            row = json.loads((self.dir_for(session_id) / name).read_text(encoding="utf-8"))
            if not isinstance(row, dict) or row.pop("sum", None) != _sum(row):
                raise ValueError("not as it was written")
            return row
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:  # ValueError: bad JSON or not UTF-8
            log.warning(
                "a chat's file is unreadable",
                extra={"extra_fields": {"session_id": session_id, "file": name, "error": str(e)}},
            )
            return None

    def append_accepted(self, session_id: str, message_id: str) -> None:
        """Add one accepted message's id to the session's file (TD-5508).

        The newline goes first, so a line a crash cut short stays a line of
        its own and spoils no other id.

        Raises:
            OSError: The file could not be written.
        """
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return
        path = self.dir_for(session_id)
        with self._write_lock:
            if not self._folder(session_id):
                return
            fd = os.open(path / _ACCEPTED, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                _write_all(fd, f"\n{message_id}")
            finally:
                os.close(fd)

    def load_accepted(self, session_id: str) -> list[str]:
        """The accepted messages' ids on disk, or [] when there are none (TD-5508)."""
        path = self.dir_for(session_id) / _ACCEPTED
        try:
            return path.read_text(encoding="utf-8", errors="replace").split()
        except FileNotFoundError:
            return []
        except OSError as e:
            log.warning(
                "accepted message ids unreadable",
                extra={"extra_fields": {"session_id": session_id, "error": str(e)}},
            )
            return []

    def save_loaded_tools(self, session_id: str, names: list[str]) -> None:
        """Replace the loaded-MCP-tool list; an empty list removes it (TD-5127)."""
        path = self.dir_for(session_id)
        with self._write_lock:
            if not self._folder(session_id):
                return
            if names:
                _replace_with(path / _MCP_TOOLS, json.dumps(names))
                return
            (path / _MCP_TOOLS).unlink(missing_ok=True)

    def load_loaded_tools(self, session_id: str) -> list[str]:
        """The loaded MCP tool names on disk, or [] (TD-5127).

        An unreadable file is logged and read as none: the model can
        search for the tools again.
        """
        path = self.dir_for(session_id) / _MCP_TOOLS
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:  # ValueError: bad JSON or not UTF-8
            log.warning(
                "loaded mcp tools unreadable",
                extra={"extra_fields": {"session_id": session_id, "error": str(e)}},
            )
            return []
        if not isinstance(raw, list):
            return []
        return [name for name in raw if isinstance(name, str)]

    def load(self, session_id: str) -> LoadedSession | None:
        """Read what is on disk. ``None`` if this session has no directory.

        An already-oversized file is windowed here, not only on the next
        append, so restore and attach see the same cap as a live write.

        Raises:
            LogUnreadError: The log is there and could not be read. Taken for an
                empty one, new events got numbers that the file already has.
        """
        path = self.dir_for(session_id)
        if not path.is_dir():
            return None
        events_path = path / _EVENTS
        with self._write_lock:
            self._on_disk.pop(session_id, None)
            events, _ = self._read_and_settle(session_id, events_path, strict=True)
        try:
            conversation = self._load_conversation(path / _CONVERSATION)
        except OSError as e:
            log.warning(
                "session conversation could not be read",
                extra={"extra_fields": {"path": str(path / _CONVERSATION), "error": str(e)}},
            )
            shown = with_cards(sort_log(events))
            return LoadedSession(events=shown, conversation=None, unread=True)
        # An older version's replies hold lines that are for the app, and its endings have no
        # card (TD-5607). The file stays.
        goal = has_been_asked(conversation or ())
        show_again(conversation or ())
        shown = with_cards(sort_log(events, goal=goal))
        return LoadedSession(events=shown, conversation=conversation)

    def rebuild_conversation(
        self, session_id: str, events: list[DaemonEvent]
    ) -> RebuiltConversation | None:
        """The messages of a chat whose saved ones are damaged or gone, from its log (TD-5574).

        They are saved in place of the file, which is kept beside it under another name.
        None, and nothing is touched, when the log has none of the person's messages, when
        the file cannot be kept, when the earlier messages cannot be read just now, or in a
        newer version's folder: the chat stays to be read.
        """
        if read_only() is not None:
            return None
        try:
            with self._write_lock:
                earlier = self._read_earlier(self.dir_for(session_id) / _EARLIER)
        except OSError as e:
            log.warning(
                "a chat's earlier messages could not be read",
                extra={"extra_fields": {"session_id": session_id, "error": str(e)}},
            )
            return None
        made = rebuilt(events, earlier)
        if not made.messages:
            return None
        path = self.dir_for(session_id) / _CONVERSATION
        kept_as = ""
        if path.exists():
            kept = set_aside(path)
            if kept is None:
                return None
            note_kept(kept, "conversation")
            kept_as = kept.name
        self.save_conversation(session_id, made.messages)
        return RebuiltConversation(made.messages, kept_as, made.gaps)

    def tail(self, session_id: str) -> LogTail | None:
        """The end of the chat's log: (seq, kind) of each line, read from its tail only.

        PERF-02: what start-up needs to know about a chat it does not revive
        (its last seq, whether a turn was cut off, whether search is behind)
        without reading the whole log. ``None`` when it cannot tell (no
        complete line in the tail, a line it cannot read): read the log.
        """
        path = self.dir_for(session_id) / _EVENTS
        try:
            with path.open("rb") as handle:
                size = handle.seek(0, os.SEEK_END)
                start = max(0, size - _TAIL_BYTES)
                handle.seek(start)
                data = handle.read()
        except FileNotFoundError:
            return LogTail(events=(), whole=True)
        except OSError:
            return None
        lines = data.split(b"\n")
        if start > 0:
            lines = lines[1:]  # the first may be cut
        events: list[tuple[int, str]] = []
        for raw in lines:
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                return None
            seq, kind = (row.get("seq"), _kind(row)) if isinstance(row, dict) else (None, None)
            if isinstance(seq, int) and not isinstance(seq, bool) and isinstance(kind, str):
                events.append((seq, kind))
        if not events and size > 0:
            return None
        return LogTail(events=tuple(sorted(events)), whole=start == 0)

    def turn_open(self, session_id: str, tail: LogTail | None) -> bool:
        """Whether the chat's last turn never ended (TD-5523; ``turn_seal.open_turn``).

        The newest line that starts or ends a turn says so, and *tail* mostly
        holds it. One long turn can fill the whole tail; only then is the log
        read further back, up to that line and no further. It can fill the
        whole log, too: then what the log begins with says it (TD-5569).
        """
        if tail is not None:
            for _seq, kind in reversed(tail.events):
                if kind in _TURN_EDGES:
                    return kind in _TURN_STARTS
            if tail.whole:
                return began_before(tail.events)
        path = self.dir_for(session_id) / _EVENTS
        try:
            with path.open("rb") as handle:
                end = handle.seek(0, os.SEEK_END)
                rest = b""  # the start of a line whose end was read before it
                lines: list[bytes] = []
                while end > 0:
                    start = max(0, end - _TAIL_BYTES)
                    handle.seek(start)
                    lines = (handle.read(end - start) + rest).split(b"\n")
                    rest = lines.pop(0) if start > 0 else b""
                    for raw in reversed(lines):
                        edge = _turn_edge(raw)
                        if edge is not None:
                            return edge in _TURN_STARTS
                    end = start
        except OSError:
            return False
        return began_before([row for row in map(_seq_and_kind, lines) if row is not None])

    def has_conversation(self, session_id: str) -> bool:
        """Whether the chat has a saved conversation (a revive would start its loop)."""
        return (self.dir_for(session_id) / _CONVERSATION).is_file()

    def remove(self, session_id: str) -> None:
        path = self.dir_for(session_id)
        with self._write_lock:
            self._on_disk.pop(session_id, None)
            self._removed.add(session_id)
        if path.is_dir():
            try:
                shutil.rmtree(path)
            except OSError:
                # What is left is still the chat's; it can be deleted again.
                with self._write_lock:
                    self._removed.discard(session_id)
                raise

    @staticmethod
    def _read_events(path: Path) -> list[DaemonEvent] | None:
        """The events in the file, none when it is not there; None if it cannot be read.

        Bytes that are not UTF-8 (a write cut short mid-character) spoil
        only their own line. A line that cannot be read, or names an event
        this build does not know, is replaced by an ``event_unreadable``
        at its seq, so a replay has no hole (ERR2B-05).
        """
        events: list[DaemonEvent] = []
        # (seq if known, kind, time if known) since the last event
        dropped: list[tuple[int | None, str, float | None]] = []
        try:
            # A line at a time (TD-5572): the whole text, and all of its lines
            # beside it, took three times the file's size at once.
            # Only "\n" ends a line here: JSON leaves U+2028, U+2029 and U+0085 as
            # they are inside a text, and splitlines() cut the event there (TD-5568).
            with path.open("rb") as file:
                for i, raw in enumerate(file, start=1):
                    line = raw.removesuffix(b"\n").decode("utf-8", errors="replace")
                    if not line.strip():
                        continue
                    try:
                        event = cast(DaemonEvent, parse_daemon_event(line))
                    except (HandshakeError, ValueError) as e:
                        log.warning(
                            "unreadable session event kept as a placeholder",
                            extra={"extra_fields": {"path": str(path), "line": i, "error": str(e)}},
                        )
                        dropped.append(_salvage(line))
                        continue
                    if dropped:
                        events.extend(_placeholders(events, dropped, event.seq, path))
                        dropped = []
                    share_repeated(event)
                    events.append(event)
        except FileNotFoundError:
            return []
        except OSError as e:
            log.warning(
                "session events unreadable",
                extra={"extra_fields": {"path": str(path), "error": str(e)}},
            )
            return None
        if dropped:
            events.extend(_placeholders(events, dropped, None, path))
        return events

    def _window(self, events: list[DaemonEvent]) -> list[DaemonEvent]:
        """The events to keep: all of them up to the cap, else the newest ``_trim_to``."""
        if len(events) <= self._log_max_events:
            return events
        return events[-self._trim_to :]

    def _load_conversation(self, path: Path) -> list[ChatMessage] | None:
        """The saved messages; None when the file is not there or damaged.

        Raises:
            OSError: The file is there and could not be read (TD-5605).
        """
        try:
            raw = valid_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            log.warning(
                "session conversation unreadable",
                extra={"extra_fields": {"path": str(path), "error": str(e)}},
            )
            return None
        if not isinstance(raw, list):
            log.warning("session conversation is not a list")
            return None
        try:
            return [chat_message_from_dict(row) for row in raw]
        except (TypeError, ValueError) as e:
            log.warning(
                "session conversation malformed",
                extra={"extra_fields": {"path": str(path), "error": str(e)}},
            )
            return None

    @staticmethod
    def _rewrite_events(path: Path, events: list[DaemonEvent]) -> bool:
        """Replace ``events.jsonl`` with ``events``. Unique temp + replace, 0o600.

        A line that a newer version wrote and this one cannot read stays the
        line it is, for that version to read again (TD-5581). Returns False,
        after a warning, when the file could not be replaced.
        """
        try:
            as_written = _unknown_lines(path, events)
            _replace_with(
                path,
                "".join(
                    as_written.get(event.seq) or event.model_dump_json() + "\n" for event in events
                ),
            )
            path.chmod(0o600)
        except OSError as e:
            log.warning(
                "failed to rotate session events",
                extra={"extra_fields": {"path": str(path), "error": str(e)}},
            )
            return False
        return True

    @staticmethod
    def _write_json(path: Path, payload: object) -> None:
        try:
            _replace_with(path, json.dumps(payload))
        except OSError as e:
            log.warning(
                "failed to write session snapshot",
                extra={"extra_fields": {"path": str(path), "error": str(e)}},
            )


def _sum(row: dict[str, Any]) -> str:
    """The same for *row* before it is written and after it is read."""
    return hashlib.sha256(json.dumps(row).encode()).hexdigest()


def _salvage(line: str) -> tuple[int | None, str, float | None]:
    """The seq, type and time an unreadable line still shows, if any."""
    try:
        raw = json.loads(line)
    except ValueError:
        return None, "", None
    if not isinstance(raw, dict):
        return None, "", None
    seq = raw.get("seq")
    kind = raw.get("type")
    at = raw.get("ts")
    return (
        seq if isinstance(seq, int) and not isinstance(seq, bool) and seq > 0 else None,
        kind if isinstance(kind, str) else "",
        float(at) if isinstance(at, int | float) and not isinstance(at, bool) else None,
    )


def _unknown_lines(path: Path, events: list[DaemonEvent]) -> dict[int, str]:
    """The whole lines in *path* that *events* only has a placeholder for, by seq."""
    wanted = {event.seq for event in events if isinstance(event, EventUnreadable)}
    found: dict[int, str] = {}
    if not wanted:
        return found
    with path.open("rb") as file:
        for raw in file:
            try:
                line = raw.removesuffix(b"\n").decode("utf-8")
            except UnicodeDecodeError:
                continue
            seq, kind, _ = _salvage(line)
            if seq in wanted and kind and kind != "event_unreadable":
                found[seq] = line + "\n"
    return found


def _placeholders(
    events: list[DaemonEvent],
    dropped: list[tuple[int | None, str, float | None]],
    next_seq: int | None,
    path: Path,
) -> list[DaemonEvent]:
    """One ``event_unreadable`` per seq the dropped lines held.

    Between the last good event and the next one, every missing seq gets a
    placeholder; a line that still shows its seq lends it its type and its
    time, else it has the time of the event before it (TD-5574). After
    the last good event, only lines whose seq can be read are filled.
    """
    last = events[-1].seq if events else 0
    session_id = next(
        (str(e.session_id) for e in reversed(events) if hasattr(e, "session_id")),
        path.parent.name,
    )
    kinds = {seq: kind for seq, kind, _ in dropped if seq is not None}
    times = {seq: at for seq, _, at in dropped if seq is not None and at is not None}
    before = events[-1].ts if events else None
    if next_seq is None:
        wanted = sorted(s for s in kinds if s > last)
    else:
        wanted = list(range(last + 1, next_seq))
    return [
        EventUnreadable(
            seq=seq, session_id=session_id, kind=kinds.get(seq, ""), ts=times.get(seq, before)
        )
        for seq in wanted
    ]
