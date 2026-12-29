"""JSON durability for the session registry.

The registry list (session id, workspace path, state, timestamps) lives
here. The transcript and model conversation live in ``session_persist``.
Together they are what a restart uses: a row without a conversation
snapshot is still a tombstone; a row with one is revived.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .data_version import read_only
from .logging import get_logger, redact_secrets
from .store_recovery import (
    Recovery,
    apply_meta,
    folder_rows,
    keep_backup,
    meta_of,
    read_backup,
    set_aside,
    write_meta,
)

# How long a liveness change waits for company before it is written.
_SOON_SECONDS = 0.25

log = get_logger("tstd.session_store")

_STORE_FILE = "sessions.json"

# First-line auto-title cap (TD-3001). Not a model call — deterministic
# so a clone and a restart agree. Documented in DECISIONS.md.
SESSION_TITLE_MAX_LEN = 60


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def title_from_user_message(content: str) -> str | None:
    """One-line title from a user message, or None if there is no text.

    First line only, whitespace collapsed, length-capped, and keys hidden.
    Empty, whitespace-only, and attachment-only (no text) stay untitled so
    the rail keeps "New chat".
    """
    first = content.splitlines()[0] if content else ""
    collapsed = " ".join(first.split())
    if not collapsed:
        return None
    title = redact_secrets(collapsed[:SESSION_TITLE_MAX_LEN])
    # What the cut leaves of a key may have no known shape any more, and the
    # title goes to the disk as it is (TD-5568): hide first, then cut.
    whole = redact_secrets(collapsed)
    return title if whole.startswith(title) else whole[:SESSION_TITLE_MAX_LEN]


@dataclass
class SessionRecord:
    """A minimal, durable description of a session."""

    session_id: str
    workspace_path: str
    state: str
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    # Filed away rather than deleted (TD-1715). Durable, so the rail's
    # default list stays hidden across a restart. Defaulted so a store
    # written before this field loads unchanged instead of being dropped
    # as malformed.
    archived: bool = False
    # Display title (TD-3001 / TD-3002). A user rename, or a copy of
    # auto_title until then. Null → the rail says "New chat".
    title: str | None = None
    # First-message title, set once by maybe_set_title. Rename writes
    # `title` only; empty rename restores this (TD-3002). Defaulted so a
    # store written before this field loads unchanged.
    auto_title: str | None = None
    # Loop this session started with (`native` | `grok`). None on a store
    # written before the field existed — revive then follows current
    # config.engine.kind, which is what those sessions already did.
    engine: str | None = None
    # Catalog preset name this session opened with (TD-1721). The name
    # only — not a forked config tree. Defaulted so a store written
    # before this field loads unchanged instead of being dropped.
    preset: str = ""
    # The session's git worktree (TD-5126), as ``SessionWorktree.to_record``;
    # None in the folder itself. ``workspace_path`` stays the folder the
    # user opened, so the rail groups a worktree session with its project.
    worktree: dict[str, Any] | None = None
    # Read-only plan mode (TD-5123). Plan mode is a safety boundary, so a
    # restart must not end it: revive reads it back from here. None on a
    # row written before the field; revive then takes the newest
    # ``tier_state`` in the log.
    plan_mode: bool | None = None
    # JOURNEY1-10: model calls this chat has made, kept while it still
    # decides brain or worker, so a restart routes the same way. None on a
    # row written before the field (revive then counts from zero, as before).
    model_calls: int | None = None
    # Reasoning effort the picker chose, with "+ultracode" when the Ultracode
    # switch is on ("high+ultracode", TD-5195; effort.effort_record). The
    # switch has no key of its own because _load drops a whole row with a key
    # it does not know, so an older build would lose every session; it reads
    # this string as an unknown level instead and keeps the row. A legacy
    # "ultracode" means Max with the switch on. None on a row written before
    # the field (revive then uses the configured defaults).
    effort: str | None = None
    # Whether the chat asks before it acts (TD-5586): "ask", "free", or a word
    # of a newer build, kept as it is and read as "ask"
    # (chat_permissions.read_permissions). None on a row from before the field.
    permissions: str | None = None
    # How the last turn ended when nobody has opened the chat since
    # (TD-5523): "failed", "cut_off" or "needs_you", the marks a restart has to keep.
    # None: nothing to tell.
    attention: str | None = None
    # The same, kept after the chat was opened, until it runs again (TD-5522):
    # "failed", "cut_off", "needs_you" or "stopped". None: it ended well.
    ended: str | None = None
    # The title of the card it ended with (TD-5607), as ``ended`` until it runs again.
    card: str | None = None
    # The turn waits for its model server (ServerWait.kept), so a restart
    # goes on with it. None: it does not.
    server_wait: dict[str, Any] | None = None
    # The finished steps that fell short (TurnGoalSteps.kept), so a restart
    # does not forget them. None: there are none.
    goal_steps: dict[str, Any] | None = None
    # The real folders the chat has worked in, for its undo (TD-5585): a row of
    # undo_calls.Folder each. None on a row from before the field.
    undo_folders: list[Any] | None = None
    # Keys this build does not know, from a newer build (UPGRADE-01): kept
    # and written back as they were, so running an older build once never
    # drops a row or the field. Not a field of the stored row itself.
    unknown: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    def to_row(self) -> dict[str, Any]:
        """The stored row: this build's fields over the ones it carried through."""
        row = asdict(self)
        row.pop("unknown")
        return {**self.unknown, **row}

    @classmethod
    def from_row(cls, entry: dict[str, Any]) -> SessionRecord:
        """Raises ``TypeError`` only when a field every row has is missing."""
        known = {f.name for f in fields(cls)} - {"unknown"}
        kept = {k: v for k, v in entry.items() if k in known}
        record = cls(**kept)
        record.unknown = {k: v for k, v in entry.items() if k not in known}
        return record


class SessionStore:
    """Durable registry snapshot with atomic writes and 0o600 perms.

    Usage:
        store = SessionStore(data_dir)
        await store.upsert(session_id, workspace_path, "idle")
        await store.update_state(session_id, "running")
        records = store.records()
    """

    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / _STORE_FILE
        self._records: dict[str, SessionRecord] = {}
        self._loaded = False
        # One write at a time (TD-5016). Overlapping writers used to share
        # one temp name, and the second rename found it already moved.
        self._write_lock = asyncio.Lock()
        # In-flight writes. The loop holds tasks weakly, and one whose
        # caller was cancelled has no other owner until it lands.
        self._writes: set[asyncio.Task[None]] = set()
        # A write that has not taken its snapshot yet; a change may join it.
        self._queued: asyncio.Task[None] | None = None
        # PERF-02: a liveness write waiting to be made with others.
        self._soon: asyncio.Task[None] | None = None
        #: Set when the store file could not be read at start (ERR2B-04).
        self.recovery: Recovery | None = None
        #: The meta.json last written per session this run (ERR2B-04).
        self._meta: dict[str, dict[str, Any]] = {}
        self._load()

    async def upsert(
        self,
        session_id: str,
        workspace_path: str,
        state: str,
        created_at: str | None = None,
        engine: str | None = None,
        preset: str | None = None,
        worktree: dict[str, Any] | None = None,
    ) -> None:
        """Insert or refresh a session record and persist the store.

        ``created_at`` is only set on first insert, so later state refreshes
        preserve the original creation timestamp. ``engine`` is the loop
        this session started with; omitted on a refresh keeps the stored
        value so a later ``set_engine`` cannot rewrite history. ``preset``
        is the same: omitted keeps whatever the row already had (TD-1721).
        """
        existing = self._records.get(session_id)
        if preset is not None:
            chosen_preset = preset
        elif existing is not None:
            chosen_preset = existing.preset
        else:
            chosen_preset = ""
        chosen_engine: str | None
        if engine is not None:
            chosen_engine = engine
        elif existing is not None:
            chosen_engine = existing.engine
        else:
            chosen_engine = None
        record = SessionRecord(
            session_id=session_id,
            workspace_path=workspace_path,
            state=state,
            created_at=existing.created_at if existing else (created_at or _now_iso()),
            archived=existing.archived if existing else False,
            title=existing.title if existing else None,
            auto_title=existing.auto_title if existing else None,
            engine=chosen_engine,
            preset=chosen_preset,
            worktree=worktree if worktree is not None or existing is None else existing.worktree,
            plan_mode=existing.plan_mode if existing else False,
            model_calls=existing.model_calls if existing else None,
            effort=existing.effort if existing else None,
            permissions=existing.permissions if existing else None,
            attention=existing.attention if existing else None,
            ended=existing.ended if existing else None,
            card=existing.card if existing else None,
            server_wait=existing.server_wait if existing else None,
            goal_steps=existing.goal_steps if existing else None,
        )
        self._records[session_id] = record
        await self._persist()
        await self._keep_meta(record)

    async def update_state(self, session_id: str, state: str, *, touch: bool = True) -> None:
        """Refresh a session's state, keeping created_at unchanged.

        ``touch`` also marks it used now. The daemon's own lifecycle (the
        loop it starts on a revive, the stop at shutdown) is no use, and
        stamping it re-sorted every chat by restart order (TD-5201).
        """
        record = self._records.get(session_id)
        if record is None:
            return
        record.state = state
        if state == "running" and not touch:
            # PERF-02: a loop starting is liveness, not use, and a revive is
            # every chat's loop starting at once: one write each was 300
            # fsyncs (3.7 s) for 300 chats. It rides the next write instead,
            # made at most _SOON_SECONDS from now; revive works it out again
            # after a crash, and a stop is always written at once.
            self._persist_soon()
            return
        if touch:
            record.updated_at = _now_iso()
        await self._persist()
        if touch:
            # Use, not the daemon's own lifecycle: a shutdown changes every
            # chat's state at once and must not write a meta for each.
            await self._keep_meta(record)

    async def touch(self, session_id: str) -> None:
        """Mark a session used now: a turn started in it (TD-5111)."""
        record = self._records.get(session_id)
        if record is None:
            return
        record.updated_at = _now_iso()
        await self._persist()
        await self._keep_meta(record)

    async def set_archived(self, session_id: str, archived: bool) -> bool:
        """File a session away, or restore it (TD-1715).

        Returns False when the id is unknown, so the caller can answer with
        a typed error rather than pretending the write landed.
        """
        record = self._records.get(session_id)
        if record is None:
            return False
        record.archived = archived
        record.updated_at = _now_iso()
        await self._persist()
        await self._keep_meta(record)
        return True

    async def maybe_set_title(self, session_id: str, content: str) -> bool:
        """Title from the first non-empty user message. Never overwrites.

        Sets ``auto_title`` once. Also fills ``title`` when the display
        title is still empty, so a rename that landed first is kept.
        Returns True when ``auto_title`` was written. False when the id
        is unknown, ``auto_title`` is already set, or ``content`` is
        empty after trim (attachment-only / whitespace).
        """
        record = self._records.get(session_id)
        if record is None or record.auto_title is not None:
            return False
        title = title_from_user_message(content)
        if title is None:
            return False
        record.auto_title = title
        if record.title is None:
            record.title = title
        record.updated_at = _now_iso()
        await self._persist()
        await self._keep_meta(record)
        return True

    async def set_title(self, session_id: str, title: str | None) -> bool:
        """Set the display title, or restore auto_title when empty (TD-3002).

        A non-empty value is trimmed, first-lined, and capped the same way
        as the first-message title. Empty, whitespace-only, or ``None``
        restores ``auto_title`` (itself ``None`` when there was never a
        first-message title — the rail then says "New chat").
        Does not touch ``auto_title``. Returns False when the id is unknown.
        """
        record = self._records.get(session_id)
        if record is None:
            return False
        normalized = title_from_user_message(title) if title is not None else None
        record.title = normalized if normalized is not None else record.auto_title
        record.updated_at = _now_iso()
        await self._persist()
        await self._keep_meta(record)
        return True

    async def set_preset(self, session_id: str, preset: str, *, touch: bool = True) -> bool:
        """Record the catalog preset this session is using (TD-1721).

        Name only — the catalog in Settings is unchanged. Returns False
        when the id is unknown. ``touch`` as for :meth:`update_state`: a
        restart moving a row off a preset that is gone is no use.
        """
        record = self._records.get(session_id)
        if record is None:
            return False
        record.preset = preset
        if touch:
            record.updated_at = _now_iso()
        await self._persist()
        await self._keep_meta(record)
        return True

    async def set_model_calls(self, session_id: str, count: int) -> None:
        """Record the router's model-call count (JOURNEY1-10). Not use."""
        record = self._records.get(session_id)
        if record is None or record.model_calls == count:
            return
        record.model_calls = count
        await self._persist()

    async def set_plan_mode(self, session_id: str, on: bool) -> bool:
        """Record whether this session is in read-only plan mode (TD-5123).

        Writes only on a change: every ``tier_state`` comes through here.
        Returns False when the id is unknown.
        """
        record = self._records.get(session_id)
        if record is None:
            return False
        if record.plan_mode is on:
            return True
        record.plan_mode = on
        await self._persist()
        return True

    async def set_permissions(self, session_id: str, permissions: str) -> bool:
        """Record whether this chat asks before it acts (TD-5586).

        Returns False when the id is unknown.
        """
        record = self._records.get(session_id)
        if record is None:
            return False
        if record.permissions != permissions:
            record.permissions = permissions
            await self._persist()
        return True

    async def set_attention(self, session_id: str, attention: str | None) -> bool:
        """Set or clear the mark on a failed or cut-off chat (TD-5523).

        Returns True when it changed. Not use: opening a chat clears its
        mark and must not move it to the top of the newest-first list.
        """
        record = self._records.get(session_id)
        if record is None or record.attention == attention:
            return False
        record.attention = attention
        await self._persist()
        return True

    async def set_ended(self, session_id: str, ended: str | None, card: str | None = None) -> bool:
        """Record how the last turn ended (TD-5522), and the title of its card (TD-5607);
        True when it changed."""
        record = self._records.get(session_id)
        if record is None or (record.ended, record.card) == (ended, card):
            return False
        record.ended, record.card = ended, card
        await self._persist()
        return True

    async def set_server_wait(self, session_id: str, wait: dict[str, Any] | None) -> bool:
        """Record that the turn waits for its model server; True when it changed."""
        record = self._records.get(session_id)
        if record is None or record.server_wait == wait:
            return False
        record.server_wait = wait
        await self._persist()
        return True

    async def set_goal_steps(self, session_id: str, steps: dict[str, Any] | None) -> bool:
        """Record which finished steps fell short; True when it changed."""
        record = self._records.get(session_id)
        if record is None or record.goal_steps == steps:
            return False
        record.goal_steps = steps
        await self._persist()
        return True

    async def set_undo_folders(self, session_id: str, folders: list[Any]) -> bool:
        """Keep where the chat works, so that its undo finds the folder again (TD-5585)."""
        record = self._records.get(session_id)
        if record is None or record.undo_folders == folders:
            return False
        record.undo_folders = folders
        await self._persist()
        return True

    async def set_effort(self, session_id: str, effort: str) -> bool:
        """Record the session's reasoning effort so a restart keeps it.

        Writes only on a change: every ``tier_state`` comes through here.
        Returns False when the id is unknown.
        """
        record = self._records.get(session_id)
        if record is None:
            return False
        if record.effort == effort:
            return True
        record.effort = effort
        await self._persist()
        return True

    async def set_workspace(self, session_id: str, workspace_path: str) -> bool:
        """Reassign a session to another workspace (TD-1715 move to project).

        Durable half of the move: the record keeps its id, creation time,
        and archived flag, so nothing about the session's history is
        rewritten — only where it now lives.
        """
        record = self._records.get(session_id)
        if record is None:
            return False
        record.workspace_path = workspace_path
        record.updated_at = _now_iso()
        await self._persist()
        await self._keep_meta(record)
        return True

    async def set_worktree(self, session_id: str, worktree: dict[str, Any] | None) -> bool:
        """Record the session's worktree, or None once it is closed (TD-5126)."""
        record = self._records.get(session_id)
        if record is None:
            return False
        record.worktree = worktree
        record.updated_at = _now_iso()
        await self._persist()
        await self._keep_meta(record)
        return True

    @property
    def data_dir(self) -> Path:
        return self._path.parent

    async def save(self) -> None:
        """Write the list as it is; the ``.bak`` is then the one before."""
        await self._persist()

    async def remove(self, session_id: str) -> None:
        """Drop a session from the store and persist."""
        self._meta.pop(session_id, None)
        if session_id in self._records:
            del self._records[session_id]
            await self._persist()
            # Once more: the .bak is one save behind, and would keep the
            # deleted chat's name, the first words said in it (TD-5568).
            await self._persist()

    async def _keep_meta(self, record: SessionRecord) -> None:
        """ERR2B-04: the session folder keeps what a rebuild would lose.

        Workspace, title, archive state and preset live only in this list;
        a rebuild from the folders used to drop them. Written when one of
        them changes, never on a turn, so it costs nothing per message.
        """
        meta = meta_of(record.to_row())
        if self._meta.get(record.session_id) == meta:
            return
        sessions = self._path.parent / "sessions"

        async def write() -> None:
            # Cached only once it landed: a chat is created before its folder,
            # so the next touch or state change writes it (review of TD-5387).
            if await asyncio.to_thread(write_meta, sessions, record.session_id, meta):
                self._meta[record.session_id] = meta

        # Tracked like a store write, so flush() waits out one whose caller
        # was cancelled while its thread was writing.
        task = asyncio.create_task(write())
        self._writes.add(task)
        task.add_done_callback(self._writes.discard)
        await asyncio.shield(task)

    def records(self) -> list[SessionRecord]:
        """Return the current in-memory records (read-mostly cheap)."""
        return list(self._records.values())

    def get(self, session_id: str) -> SessionRecord | None:
        return self._records.get(session_id)

    def _load(self) -> None:
        """Load existing records from disk (called once at construction).

        A missing or corrupt store is non-fatal: the daemon starts with what
        the backup and the chats' folders still say (TD-5568: a missing one
        too), and a new data folder with an empty list.
        """
        self._drop_unfinished()
        if not self._path.exists():
            self._recover("the file is missing")
            return
        error = ""
        try:
            raw = json.loads(self._path.read_text())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            error = str(e)
            raw = None
        if not isinstance(raw, list):
            self._recover(error or "the file is not a list of sessions")
            return
        self._load_rows(raw)

    def _drop_unfinished(self) -> None:
        """Delete the temp file of a save that a hard stop cut short (TD-5568).

        One daemon at a time holds the data folder, so none here is being
        written. The save it was for never landed; the list is the one before.
        """
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return
        for left in self._path.parent.glob(f".{_STORE_FILE}.*.tmp"):
            with contextlib.suppress(OSError):
                left.unlink()

    def _recover(self, error: str) -> None:
        """ERR2B-04: keep the unreadable file, then load the backup and the folders."""
        missing = not self._path.exists()
        kept = None if missing else set_aside(self._path)
        backup = read_backup(self._path)
        from_backup = 0
        if isinstance(backup, list):
            # .bak is one save behind; each folder's meta.json is newer.
            sessions = self._path.parent / "sessions"
            self._load_rows(
                [
                    apply_meta(row, sessions / str(row.get("session_id")))
                    if isinstance(row, dict)
                    else row
                    for row in backup
                ]
            )
            from_backup = len(self._records)
        rebuilt = folder_rows(self._path.parent / "sessions", set(self._records))
        for row in rebuilt:
            record = SessionRecord.from_row(row)
            self._records[record.session_id] = record
        if missing and not self._records:
            return  # a new data folder: nothing was lost, so nothing is said
        # Written back at once (review of TD-5387): kept only in memory, a
        # stop before the next save left no list at all, and the start after
        # that found nothing to recover from.
        if self._records and read_only() is None:
            self._persist_sync([r.to_row() for r in self._records.values()])
        self.recovery = Recovery(
            store="sessions",
            kept_as="" if missing else (kept.name if kept is not None else self._path.name),
            from_backup=from_backup,
            rebuilt=len(rebuilt),
            error=error,
        )
        log.warning(
            "session store unreadable; recovered",
            extra={
                "extra_fields": {
                    "kept_as": self.recovery.kept_as,
                    "from_backup": from_backup,
                    "rebuilt": len(rebuilt),
                    "error": error,
                }
            },
        )

    def _load_rows(self, raw: list[Any]) -> None:
        dropped = 0
        for entry in raw:
            try:
                if not isinstance(entry, dict):
                    raise TypeError("not an object")
                record = SessionRecord.from_row(entry)
            except TypeError:
                dropped += 1
                log.warning(
                    "dropping malformed session record",
                    extra={"extra_fields": {"entry": entry}},
                )
                continue
            # Stores written before auto_title treated title as the
            # first-message title. Copy it so empty-rename still restores.
            if isinstance(entry, dict) and "auto_title" not in entry and record.title is not None:
                record.auto_title = record.title
            self._records[record.session_id] = record
        if dropped:
            self._keep_aside()
        log.info(
            "session store loaded",
            extra={"extra_fields": {"count": len(self._records)}},
        )

    def _keep_aside(self) -> None:
        """A dated copy of a store with rows this build could not read.

        The next save writes only the rows that loaded; the copy is what
        lets the rest be found again. Read-only mode writes nothing, a copy
        included (the audit of UPGRADE-02): the folder is a newer version's.
        """
        if read_only() is not None:
            return
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        copy = self._path.with_name(f"{self._path.name}.unread-{stamp}")
        try:
            shutil.copy2(self._path, copy)
            os.chmod(copy, 0o600)
        except OSError as e:
            log.warning(
                "could not keep a copy of the session store",
                extra={"extra_fields": {"path": str(copy), "error": str(e)}},
            )
            return
        log.warning(
            "session store had rows this build could not read; kept a copy",
            extra={"extra_fields": {"path": str(copy)}},
        )

    def _persist_soon(self) -> None:
        if self._soon is None or self._soon.done():
            self._soon = asyncio.get_running_loop().create_task(self._write_soon())

    async def _write_soon(self) -> None:
        await asyncio.sleep(_SOON_SECONDS)
        await self._persist()

    async def flush(self) -> None:
        """Make a change still waiting to be written, and wait out every write.

        The daemon's stop ends with this. A loop start waits up to
        ``_SOON_SECONDS`` for its write (PERF-02), and a write whose caller
        was cancelled has no one waiting on it: either could otherwise land
        after the daemon stopped, in a data folder that may be gone by then,
        or be lost when the process exits first.
        """
        soon = self._soon
        if soon is not None and not soon.done():
            soon.cancel()
            # wait() never raises the cancel just sent to *soon*; a cancel of
            # the caller still reaches it.
            await asyncio.wait({soon})
            # Cancelled in its wait or in its write; either way a write that
            # takes its snapshot now carries the change.
            await self._persist()
        while pending := [write for write in self._writes if not write.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _persist(self) -> None:
        """Write records atomically off the event loop, one write at a time.

        The write runs as its own task and the caller only waits on it. A
        cancelled caller cannot stop the thread, so the lock must stay held
        until the thread is done; otherwise a later write could land first
        and then be overwritten by this older payload.
        """
        # PERF-02: join a write still waiting for the lock. It takes its
        # snapshot after this change, so the change is in it; every revived
        # chat's runner logging "running" at once shares a few writes.
        write = self._queued
        if write is None or write.done():
            write = asyncio.create_task(self._write_in_order())
            self._queued = write
            self._writes.add(write)
            write.add_done_callback(self._writes.discard)
            # A write cancelled while it waited must not be joined again.
            write.add_done_callback(self._forget_queued)
        await asyncio.shield(write)

    def _forget_queued(self, write: asyncio.Task[None]) -> None:
        if self._queued is write:
            self._queued = None

    async def _write_in_order(self) -> None:
        # The payload is built on the loop under the lock, so the thread
        # never reads ``_records`` while the loop changes it, and the last
        # write to land holds every change made before it took the lock.
        async with self._write_lock:
            # From here a change needs a write of its own.
            if self._queued is asyncio.current_task():
                self._queued = None
            payload = [r.to_row() for r in self._records.values()]
            await asyncio.to_thread(self._persist_sync, payload)

    def _persist_sync(self, payload: list[dict[str, object]]) -> None:
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return
        tmp: str | None = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # A unique temp name per write, created 0600 by mkstemp.
            fd, tmp = tempfile.mkstemp(
                dir=self._path.parent, prefix=f".{_STORE_FILE}.", suffix=".tmp"
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload, indent=2))
                f.flush()
                os.fsync(f.fileno())
            # Owner-only before the rename. POSIX mode bits only: on Windows
            # os.chmod can merely toggle the read-only flag, so this is a
            # silent no-op there — ACL-based restriction is a separate
            # hardening story (TD-1406).
            os.chmod(tmp, 0o600)
            keep_backup(self._path)  # ERR2B-04: the last good copy
            os.replace(tmp, self._path)
            tmp = None
        except OSError as e:
            log.warning(
                "failed to write session store",
                extra={"extra_fields": {"path": str(self._path), "error": str(e)}},
            )
        finally:
            # Set only while this write's own temp file is still there.
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
