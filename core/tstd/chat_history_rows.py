"""The saved conversation's messages as ``conversation_history`` rows (TD-5201).

``chat_history`` decides where the history stops; this shapes what comes
before it. One attach sends it in one frame, and a long session's
conversation can hold megabytes, so every part is capped, and the walk
starts at the newest message and stops once the rows fill the frame.

Every string is redacted before it is cut. The patterns match whole
secrets only, so a secret cut in half by a cap would get past them, while
the replay's copy of the same text was scrubbed whole when it was logged.
Tool results are not restored at all: they can hold any text a tool read,
and an exact-text secret that scrubbed one when it was logged (an MCP
server's token) is unknown to a later process that never read it.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections.abc import Sequence
from typing import Any

from .compaction import is_window_turn
from .hooks import HOOK_NOTE_HEADER
from .local_time import SENT_NOTE_PREFIX
from .logging import redact_secrets
from .plan_mode import PLAN_NOTE
from .protocol import HistoryMessage, HistoryTool
from .provider import ChatMessage, MessageContent, content_as_text, shown_text
from .tools.delegate_named import WORKER_NOTE_PREFIX
from .turn_wait import is_job_note, line_of

MAX_ROWS = 400
TEXT_CAP = 20_000
ARGUMENT_CAP = 2_000
TOTAL_CAP = 1_500_000


def newest_rows(
    messages: Sequence[ChatMessage], owners: Sequence[int], first: int
) -> tuple[list[HistoryMessage], bool]:
    """The chat's messages, in order, and whether older ones were left out.

    No system prompt, no done-check feedback, no helper's note, no tool results. *owners*
    holds the message of each user turn (a summary once per turn it
    stands for); *first* is the window's first turn.
    """
    rows, left_out, _ = rows_and_first(messages, owners, first)
    return rows, left_out


def rows_and_first(
    messages: Sequence[ChatMessage], owners: Sequence[int], first: int
) -> tuple[list[HistoryMessage], bool, int]:
    """:func:`newest_rows`, and where in *messages* the first of the rows is."""
    turn_of = {owner: turn for turn, owner in enumerate(owners)}
    rows: list[HistoryMessage] = []
    total = begins = 0
    for index in range(len(messages) - 1, -1, -1):
        row = _row(messages[index], index, turn_of, owners, first)
        if row is None:
            continue
        size = _size(row)
        if len(rows) == MAX_ROWS or total + size > TOTAL_CAP:
            rows.reverse()
            return rows, True, begins
        rows.append(row)
        total += size
        begins = index
    rows.reverse()
    return rows, False, begins


def _row(
    message: ChatMessage,
    index: int,
    turn_of: dict[int, int],
    owners: Sequence[int],
    first: int,
) -> HistoryMessage | None:
    if index == 0 and message.role == "system":
        return None
    if message.role == "user":
        if not is_window_turn(message):
            return None
        typed = _user_text(message.content)
        shown = redact_secrets(typed)
        # The mask is only on the screen: the model reads the value (TD-5581).
        return HistoryMessage(
            role="user",
            text=_cut(shown, TEXT_CAP),
            user_index=turn_of.get(index),
            masked=shown != typed or None,
            whole=whole_key(typed, shown),
            from_app=is_job_note(content_as_text(message.content)),
        )
    if message.role == "assistant":
        return _assistant_row(message)
    if message.role == "tool":
        return None
    # A summary, for the turns it stands for that the window does not show.
    folded = sum(1 for turn, owner in enumerate(owners) if owner == index and turn < first)
    if not folded:
        return None
    summary = content_as_text(message.content)
    shown = redact_secrets(summary)
    return HistoryMessage(
        role="summary",
        text=_cut(shown, TEXT_CAP),
        folded_turns=folded,
        whole=whole_key(summary, shown),
    )


def _assistant_row(message: ChatMessage) -> HistoryMessage | None:
    tools = [
        HistoryTool(
            tool_call_id=call.id,
            name=call.function.name,
            arguments=_arguments(call.function.arguments),
        )
        for call in message.tool_calls or []
        if call.function is not None
    ]
    said = shown_text(message).strip()
    shown = redact_secrets(said)
    if not said and not tools:
        return None
    return HistoryMessage(
        role="assistant",
        text=_cut(shown, TEXT_CAP),
        tools=tools,
        whole=whole_key(said, shown),
        corrects=message.corrects,
    )


def message_text(message: ChatMessage) -> str:
    """What the row of *message* shows, uncut and with what a mask hides."""
    if message.role == "user":
        return _user_text(message.content)
    if message.role == "assistant":
        return shown_text(message).strip()
    return content_as_text(message.content)


def whole_key(text: str, shown: str) -> str | None:
    """What a window asks for the whole *text* with, when its row shows it cut (TD-5597).
    *shown* is the text as a window may see it."""
    return f"w{digest(text)}" if len(shown) > TEXT_CAP else None


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


@functools.cache
def _note_prefixes() -> tuple[str, ...]:
    """How each note the daemon adds after a person's words begins.

    Only the opening sentence, so a note worded differently in an older
    version still matches. The plan-mode note is only in chats saved by
    versions that stored it with the message. Imported here: the workflow tool's module pulls
    in the session and the delegate machinery.
    """
    from .autonomy.runner import PRIVATE_NOTE_PREFIX
    from .held_asks import ANSWER_NOTE_PREFIX
    from .restored_note import RESTORED_NOTE_PREFIX
    from .tools.workflow import ULTRACODE_NOTE

    opening = (PLAN_NOTE, ULTRACODE_NOTE)
    return (
        *(note[: note.index(".") + 1] for note in opening),
        HOOK_NOTE_HEADER,
        WORKER_NOTE_PREFIX,
        SENT_NOTE_PREFIX,
        PRIVATE_NOTE_PREFIX,
        ANSWER_NOTE_PREFIX,
        RESTORED_NOTE_PREFIX,
    )


def _without_notes(text: str, prefixes: Sequence[str]) -> str:
    """The person's own words: *text* cut where the first added note begins."""
    if any(text.startswith(prefix) for prefix in prefixes):
        return ""
    cut = len(text)
    for prefix in prefixes:
        at = text.find("\n\n" + prefix)
        if at >= 0:
            cut = min(cut, at)
    return text[:cut]


def typed_text(content: MessageContent | None) -> str:
    """A user message's own words: its text without the notes the daemon added."""
    if content is None:
        return ""
    prefixes = _note_prefixes()
    if isinstance(content, str):
        return _without_notes(content, prefixes)
    texts = [
        _without_notes(part["text"], prefixes)
        for part in content
        if part.get("type") == "text" and isinstance(part.get("text"), str)
    ]
    return "\n\n".join(text for text in texts if text)


def has_images(content: MessageContent | None) -> bool:
    return _image_count(content) > 0


def _image_count(content: MessageContent | None) -> int:
    if content is None or isinstance(content, str):
        return 0
    return sum(1 for part in content if part.get("type") == "image_url")


def said_text(content: MessageContent | None) -> str:
    """The words the chat shows for a user message: as typed, or the app's sentence for a
    turn it began itself (TD-5602)."""
    note = content_as_text(content)
    return line_of(note) if is_job_note(note) else typed_text(content)


def _user_text(content: MessageContent | None) -> str:
    """A user message as the chat shows it. Images are counted; their bytes never go out."""
    text = said_text(content)
    images = _image_count(content)
    if not images:
        return text
    count = f"[{images} image{'' if images == 1 else 's'} attached]"
    return f"{text}\n\n{count}" if text else count


def plain(text: str) -> str:
    """*text* redacted with no whitespace, for telling whether two copies agree.

    The log keeps text as it streamed, in chunks and redacted chunk by
    chunk; the conversation keeps it whole and raw.
    """
    return "".join(redact_secrets(text).split())


def _arguments(raw: str) -> dict[str, Any]:
    """A call's arguments as the window shows them: parsed, long strings cut."""
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        return {"arguments": cap(raw, ARGUMENT_CAP)}
    if not isinstance(parsed, dict):
        return {"arguments": cap(raw, ARGUMENT_CAP)}
    capped = _cap_strings(parsed, depth=0)
    return capped if isinstance(capped, dict) else {}


def _cap_strings(value: object, depth: int) -> object:
    if isinstance(value, str):
        return cap(value, ARGUMENT_CAP)
    if depth >= 4:
        return value if isinstance(value, int | float | bool) or value is None else "…"
    if isinstance(value, dict):
        return {cap(str(k), ARGUMENT_CAP): _cap_strings(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_cap_strings(v, depth + 1) for v in value]
    return value


def cap(text: str, limit: int) -> str:
    """*text* redacted, then cut to *limit*: never the other way round."""
    return _cut(redact_secrets(text), limit)


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + " …"


def _size(row: HistoryMessage) -> int:
    return len(row.text) + sum(len(t.name) + len(json.dumps(t.arguments)) for t in row.tools)
