"""Writes the two message tables of ``docs/architecture.md`` (TD-5566)."""

from __future__ import annotations

from tstd.protocol import DaemonEvent

from .comments import paragraphs, plain, wire_words
from .source import Wire, WireModel


def write_guide(wire: Wire, now: str) -> str:
    """The guide with its message tables written anew; the rest is left alone."""
    for marker, head, members, scope in (
        ("client-messages", "| Message | Session | Purpose |", wire.client, _carries_session),
        ("daemon-events", "| Event | Seq | Purpose |", wire.daemon, _seq_scope),
    ):
        rows = [
            f"| `{entry.message_type}` | {scope(entry)} | {_purpose(entry)} |" for entry in members
        ]
        now = _replace_table(now, marker, [head, "|---|---|---|", *rows])
    return now


def _replace_table(text: str, marker: str, table: list[str]) -> str:
    """Put *table* in the place of the one under the ``verify:`` marker."""
    lines = text.split("\n")
    mark = f"<!-- verify: {marker} -->"
    if lines.count(mark) != 1:
        raise ValueError(f"docs/architecture.md has no single {mark}")
    start = lines.index(mark) + 1
    while not lines[start].startswith("|"):
        start += 1
    end = start
    while lines[end].startswith("|"):
        end += 1
    return "\n".join([*lines[:start], *table, *lines[end:]])


def _purpose(entry: WireModel) -> str:
    """The row's text: ``@guide``, or else the docstring."""
    said = plain(entry.tags.get("guide", "")) or " ".join(paragraphs(entry.doc))
    return wire_words(said).replace("|", "\\|")


def _carries_session(entry: WireModel) -> str:
    return "yes" if "session_id" in entry.cls.model_fields else "—"


def _seq_scope(entry: WireModel) -> str:
    """Where the event's seq comes from: it is fixed at 1 outside a session's log."""
    if not issubclass(entry.cls, DaemonEvent):
        return "—"
    return "connection" if entry.cls.model_fields["seq"].default == 1 else "session"
