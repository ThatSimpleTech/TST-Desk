"""What the end of a job shows below its card: the result, and which files changed (TD-5601).

The card says in a title and a sentence how a job ended (TD-5607). A person then wants to see
what was made, and asked for no list. So the card names one file, with Open, and how many
files changed; a click on that number shows each of them, before and after.

:func:`left_behind` works it out once, when the turn ends, and it goes into the log with the
ending: a chat that is opened a week later shows the same. What changed is read from the undo
store (TD-5585), so what commands and outside tools did counts too. A file that nobody but the
person or another chat changed meanwhile does not count, nor does one of which it isn't
certain; the list behind the number names those apart.

:func:`changed_later` is for a person who took the first version as it is, "Good enough, stop
here": the check may have changed it after they opened it, and then the card says so.

:func:`open_result` opens only what an ending or a first version of the chat named. A window
on another device gets a copy, as of a file that the agent sends (TD-5143).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .artifacts import ArtifactError, ArtifactRecord, ArtifactStore, to_entry
from .attachments import format_bytes
from .branch_log import branch_events
from .data_writes import write_off_loop
from .goal_end import says_go_on
from .job_checks import helpers_files
from .logging import get_logger, redact_secrets
from .named_secrets import without_named_secrets
from .protocol import (
    ChangedFile,
    DaemonEvent,
    OpenResult,
    ResultFile,
    ShowTurnChanges,
    TodoLoop,
    ToolCall,
    TurnChanges,
    TurnComplete,
    UserTurn,
    WorkGoal,
    build_error,
)
from .protocol import ToolResult as ToolResultEvent
from .restore_diff import DiffText, diff_of, is_name_only
from .result_files import by_person, place_in, result_files, said_in
from .sent_files import SendError, SentFiles, safe_file_name
from .turn_card import file_name
from .undo_steps import OWN
from .undo_store import Change, PointGone, UndoStore
from .work_checks import changed_files, took_effect
from .work_points import WorkPoints, ignored_by_git

if TYPE_CHECKING:
    from .config import SessionConfig
    from .session import Session

log = get_logger("tstd.turn_result")

#: So many files the ending names. It counts them all, and the list behind the number has all.
NAMED = 50

_PAGES = frozenset({".html", ".htm", ".xhtml"})
#: So much of a page is read to see whether it needs other files.
_PAGE_BYTES = 1_000_000
#: Something of a page that lies in a file beside it: no address, no part of the page itself.
_BESIDE = re.compile(
    rb"""\b(?:src|href|poster)\s*=\s*["']?(?!["'\s>#]|//|[a-z][a-z0-9+.-]*:)""", re.IGNORECASE
)


# ── At the end of the turn ───────────────────────────────────────────────


@dataclass(frozen=True)
class Left:
    """What a turn leaves, as its ``turn_complete`` has it."""

    result: list[str] = field(default_factory=list)
    changed: list[ChangedFile] = field(default_factory=list)
    changed_count: int | None = None
    turn_id: str | None = None
    undo_point: int | None = None

    def fields(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


class _Seen(NamedTuple):
    changes: list[Change]
    now: int


async def left_behind(session: Session) -> Left:
    """What the turn that ends now leaves. Nothing, when the undo or the disk fails: the turn
    ends all the same."""
    try:
        return await _left_behind(session)
    except Exception:
        log.exception("no result shown", extra={"extra_fields": {"session_id": session.id}})
        return Left()


async def _left_behind(session: Session) -> Left:
    events = session.event_log.all_events
    branch = branch_events(events)
    began = next((e for e in reversed(branch) if isinstance(e, UserTurn) and e.steer is None), None)
    if began is None or not session.workspace_path:
        return Left()
    asked = _asked(branch, began)
    since = [event for event in events if event.seq > asked.seq]
    if not any(
        isinstance(event, ToolCall)
        or (isinstance(event, TodoLoop) and event.kind == "review_started")
        for event in since
    ):
        return Left()  # it only answered
    root = Path(session.workspace_path)
    seen = await _changes(session, asked.seq)
    own = [change for change in seen.changes if _is_own(change)] if seen else []
    goal, steps = session.work_goal, list(session.task_list)
    known = _named_before(events, asked, goal)

    def look() -> tuple[list[str], list[Change]]:
        named = {place_in(Path(file), root) for file in _said(since, root)}
        there = [change.path for change in own if change.kind == "file" and change.how != "removed"]
        ignored = partial(ignored_by_git, folder=str(root))
        made, reply = [*there, *sorted(named | known)], said_in(since)
        result = result_files(made, root, goal, steps, ignored=ignored, reply=reply)
        apart = ignored([change.path for change in own]) - named - set(result) if own else set()
        return result, [change for change in own if change.path not in apart]

    result, counted = await asyncio.to_thread(look)
    if not result and not seen:
        return Left()
    return Left(
        result=result,
        changed=[ChangedFile(path=c.path, change=c.how) for c in counted[:NAMED]],
        changed_count=len(counted) if seen else None,
        turn_id=began.turn_id,
        undo_point=seen.now if seen else None,
    )


def _asked(branch: Sequence[DaemonEvent], began: UserTurn) -> UserTurn:
    """The person's message that the job of the turn *began* goes back to: that one, unless the
    app began it (:func:`by_person`). *branch* ends with that turn."""
    return next(filter(by_person, reversed(branch)), began)


def _named_before(
    events: Sequence[DaemonEvent], asked: UserTurn, goal: WorkGoal | None
) -> frozenset[str]:
    """What the log names already as the result of the job that ends: a first version, and when
    the message *asked* only says to go on, an ending of the same job before it."""
    found: set[str] = set()
    for event in reversed(events):
        if event.seq < asked.seq and not says_go_on(asked.content):
            break
        if isinstance(event, TodoLoop) and event.goal is not None and event.goal != goal:
            break
        if isinstance(event, TurnComplete | TodoLoop):
            found.update(event.result)
    return frozenset(found)


async def _changes(session: Session, seq: int) -> _Seen | None:
    """What changed in the project since the message *seq*, and the point now. None when nobody
    can tell: the undo is off or doesn't look through this folder, or the chat has moved."""
    points = WorkPoints(session)
    now = await points.take()
    anchor = await session.undo.anchor(seq) if session.undo is not None and now else None
    if anchor is None or now is None:
        return None
    number, _, folder = now.partition("@")
    if str(anchor.store.folder) != folder:
        return None
    changes = await points.changed(f"{anchor.point}@{folder}", now)
    return None if changes is None else _Seen(changes, int(number))


def _is_own(change: Change) -> bool:
    """Whether this chat's calls changed the file for certain, whoever else did as well."""
    return change.kind != "folder" and not OWN.isdisjoint(change.parts or (change.by,))


def _said(events: Sequence[DaemonEvent], root: Path) -> frozenset[str]:
    """The files that the calls in *events* name as written, helpers' calls too: also those
    outside the project, and where there is no undo. Of a command only what lies in the
    project: in its closed-off space another folder is not the computer's."""
    worked = {
        event.tool_call_id
        for event in events
        if isinstance(event, ToolResultEvent) and took_effect(event)
    }
    found: set[str] = set(helpers_files(events, root))
    for event in events:
        if isinstance(event, ToolCall) and event.worker_id is None and event.tool_call_id in worked:
            files = changed_files(event.name, event.arguments, root)
            if event.name == "shell":
                files = frozenset(file for file in files if Path(file).is_relative_to(root))
            found |= files
    return frozenset(found)


# ── After "Good enough, stop here" ───────────────────────────────────────

_HOW = {"added": "added", "changed": "changed", "removed": "deleted"}


async def changed_later(session: Session, left: Left) -> str | None:
    """The card's sentence when the person took the first version: what changed after they were
    shown it, for the check may have gone on with it. None when it lies there as it was."""
    try:
        files = await _later(session, left)
    except Exception:
        log.exception("not told", extra={"extra_fields": {"session_id": session.id}})
        return None
    if len(files) > 1:
        return f"{len(files)} files were changed after the first version."
    for path, how in files.items():
        return f"{without_named_secrets(file_name(path))} was {_HOW[how]} after the first version."
    return None


async def _later(session: Session, left: Left) -> dict[str, str]:
    """The files that this chat's calls changed after the first version, each with how. The
    undo says what differs since the first of those calls; without it, their own words count."""
    events = session.event_log.all_events
    first = next(
        (e for e in reversed(branch_events(events)) if isinstance(e, TodoLoop) and e.result), None
    )
    if first is None:
        return {}
    since, root = [event for event in events if event.seq > first.seq], Path(session.workspace_path)
    named = await asyncio.to_thread(_said, since, root)
    said = {place_in(Path(file), root): "changed" for file in sorted(named)}
    said = {path: how for path, how in said.items() if path.split("/")[0] != ".tst"}
    if session.undo is None or left.undo_point is None:
        return said
    outside = {path: how for path, how in said.items() if Path(path).is_absolute()}
    calls = {event.tool_call_id for event in since if isinstance(event, ToolCall)}
    anchor = await session.undo.before_calls(calls)
    if anchor is None:  # none of them can have changed a file of the project
        return outside
    folder = str(anchor.store.folder)
    changes = await WorkPoints(session).changed(
        f"{anchor.point}@{folder}", f"{left.undo_point}@{folder}"
    )
    if changes is None:
        return said
    own = {change.path: change.how for change in changes if _is_own(change)}
    ignored = await asyncio.to_thread(ignored_by_git, list(own), folder) if own else set[str]()
    apart = ignored - said.keys() - set(left.result)
    return {path: how for path, how in own.items() if path not in apart} | outside


# ── "4 files changed" ────────────────────────────────────────────────────


async def show_changes(session: Session, msg: ShowTurnChanges) -> str:
    """Answer with each file that the turn changed, before and after it. Writes nothing."""

    def refused(code: str, message: str) -> str:
        return build_error(code, message, session_id=msg.session_id, in_reply_to=msg.type)

    events = session.event_log.all_events
    end = next(
        (e for e in reversed(events) if isinstance(e, TurnComplete) and e.turn_id == msg.turn_id),
        None,
    )
    began = next((e for e in events if isinstance(e, UserTurn) and e.turn_id == msg.turn_id), None)
    if end is None or began is None:
        return refused("turn_not_found", "That job isn't in this chat's history any more.")
    try:
        until = branch_events([event for event in events if event.seq <= began.seq])
        answer = await _before_and_after(session, end, _asked(until, began).seq, msg.turn_id)
    except PointGone:
        answer = None
    except Exception:
        log.exception("changes not shown", extra={"extra_fields": {"session_id": session.id}})
        answer = None
    if answer is None:
        return refused(
            "restore_gone", "TST Desk no longer has a copy of how these files were before."
        )
    # A direct reply skips the event log's scrub (TD-1405), as the restore's preview does.
    answer.diff = redact_secrets(answer.diff)
    return answer.model_dump_json()


async def _before_and_after(
    session: Session, end: TurnComplete, seq: int, turn_id: str
) -> TurnChanges | None:
    undo, last = session.undo, end.undo_point
    if undo is None or last is None:
        return None
    folder = next(
        (f for f in reversed(undo.folders) if f.since is not None and f.since <= seq), None
    )
    if folder is None:
        return None
    # The ending's own names, so that the list is as long as the number says.
    count, named = end.changed_count or 0, {file.path for file in end.changed}

    def look() -> TurnChanges | None:
        store = undo.store_at(folder)
        first = store.turn_point(session.id, seq)
        if first is None:
            return None
        changes = [c for c in store.changed(first, last) if c.kind != "folder"]
        ignored = ignored_by_git([c.path for c in changes], folder.path) if changes else set()
        own = [
            change
            for change in changes
            if _is_own(change)
            and (change.path in named or (count > len(named) and change.path not in ignored))
        ]
        others = [c for c in changes if not _is_own(c) and c.path not in ignored]
        text = DiffText()
        files = [_shown(store, first, last, change, text) for change in own]
        files += [ChangedFile(path=c.path, change=c.how, by=c.by) for c in others]
        return TurnChanges(
            session_id=session.id,
            turn_id=turn_id,
            files=files,
            diff=text.text,
            diff_truncated=text.cut,
        )

    return await asyncio.to_thread(look)


def _shown(store: UndoStore, first: int, last: int, change: Change, text: DiffText) -> ChangedFile:
    """One file of the list. What can be shown of it goes into *text*."""
    file = ChangedFile(
        path=change.path,
        change=change.how,
        by="running" if change.by == "running" else "this",
        also=not OWN.issuperset(change.parts),
    )
    if is_name_only(change.path):
        file.unseen = "keys"
        return file
    sides: list[bytes | None] = []
    for point in (first, last):
        kept = store.look(point, change.path)
        if kept is None or kept.kind == "folder":
            sides.append(None)
            continue
        if kept.lost is not None:
            file.unseen = "gone"
        elif kept.kind != "file":
            file.unseen = "text"
        elif kept.size > DiffText.MAX_FILE_BYTES:
            file.unseen = "big"
        else:
            sides.append(store.read(point, change.path))
            continue
        return file
    before, after = sides
    if before == after or text.cut:
        return file  # only who may use it differs, or there is no room for more
    diff = diff_of(change.path, before, after, gone=change.how == "removed")
    if not diff:
        file.unseen = "text"
    text.add(diff)
    return file


# ── Open ─────────────────────────────────────────────────────────────────

_WHY_NOT = {
    "not_a_result": "{name} is not a result of this chat.",
    "file_missing": "{name} is not there any more.",
    "not_a_file": "{name} is not a file any more.",
    "boundary_refusal": "{name} lies outside the project, so it opens only on the computer.",
    "file_too_large": "{name} is too big to send here ({size}). Open it on the computer.",
    "session_quota": "This chat has sent too much to send {name} as well. Open it on the computer.",
    "disk_full": "The computer has no room for a copy of {name}. Open it there.",
    "file_changed": "{name} is being written right now. Try again in a moment.",
}
_NOT_COPIED = "{name} could not be sent here. Open it on the computer."


def _names(events: Iterable[DaemonEvent]) -> set[str]:
    """Every file that an ending or a first version in *events* named as the result."""
    return {
        path
        for event in events
        if isinstance(event, TurnComplete | TodoLoop)
        for path in event.result
    }


async def open_result(
    session: Session, msg: OpenResult, store: ArtifactStore, config: SessionConfig
) -> str:
    """Answer with where a result lies, or with a copy of it for a window elsewhere."""
    file = Path(session.workspace_path) / msg.path

    def refused(code: str) -> str:
        size = ""
        if code == "file_too_large":
            size = f"{format_bytes(file.stat().st_size)}, and the most is "
            size += format_bytes(config.send_file_max_bytes)
        why = _WHY_NOT.get(code, _NOT_COPIED).format(name=file_name(msg.path), size=size)
        return build_error(
            code, why, session_id=msg.session_id, in_reply_to=msg.type, files=[msg.path]
        )

    if msg.path not in _names(session.event_log.all_events):
        return refused("not_a_result")
    if not await asyncio.to_thread(file.exists):
        return refused("file_missing")
    if not msg.send:
        return ResultFile(
            session_id=session.id, path=msg.path, full_path=str(file)
        ).model_dump_json()
    try:
        record = await write_off_loop(partial(_copy, session, msg.path, file, store, config))
        whole = await asyncio.to_thread(_is_whole, file)
    except SendError as e:
        return refused(e.code)
    except (ArtifactError, OSError):
        return refused("copy_failed")
    entry = to_entry(record)
    return ResultFile(
        session_id=session.id, path=msg.path, file=entry, whole=whole
    ).model_dump_json()


def _copy(
    session: Session, path: str, file: Path, store: ArtifactStore, config: SessionConfig
) -> ArtifactRecord:
    """The copy of *file* that the chat has already, or a new one. Pressed twice, Open finds on
    the phone what it fetched the first time."""
    root = Path(session.workspace_path)
    before = _copied(session.id, root, file, store)
    return before or SentFiles(store, config).copy_all(session.id, [path], workspace=root)[0]


def _copied(session_id: str, root: Path, file: Path, store: ArtifactStore) -> ArtifactRecord | None:
    size, name = file.stat().st_size, safe_file_name(redact_secrets(file.name))
    alike = [
        record
        for record in store.list_records(session_id, root)
        if record.kind == "sent_file" and record.size == size and record.name == name
    ]
    if not alike or not file.is_file():
        return None
    with file.open("rb") as opened:
        holds = hashlib.file_digest(opened, "sha256").hexdigest()
    for record in reversed(alike):
        if record.sha256 == holds:
            try:
                return store.open_sent_file(session_id, record.id)[0]
            except ArtifactError:
                continue
    return None


def _is_whole(file: Path) -> bool:
    """Whether *file* shows all of itself without the files beside it."""
    if file.suffix.casefold() not in _PAGES:
        return True
    with file.open("rb") as page:
        return _BESIDE.search(page.read(_PAGE_BYTES)) is None


__all__ = [
    "NAMED",
    "Left",
    "changed_later",
    "left_behind",
    "open_result",
    "show_changes",
]
