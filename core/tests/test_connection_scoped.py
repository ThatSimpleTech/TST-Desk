"""Every event the daemon sends outside a session's log reaches the window (TD-5416).

The window's client keeps a replay cursor per chat and drops a frame whose
``seq`` is not past it, as a duplicate. An event that is not in the log
carries a fixed ``seq`` of 1; if it also names a chat (``session_id``), the
client must take it as connection-scoped, or it is dropped once that chat
has any history. ``folder_trust_local`` was (packaged check of 0.5.13: the
computer could not trust a folder), and so were ``session_job_source`` and
``autonomy_start``. This walks every such event and fails on one the client
would drop.
"""

from __future__ import annotations

import re
import sys
import typing
from pathlib import Path

from tstd import protocol

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from generate_protocol import read_wire

CLIENT = Path(__file__).resolve().parents[2] / "ui" / "src" / "lib" / "client.ts"

# Not dropped, though not connection-scoped: the client handles it itself.
HANDLED_APART = {
    # TD-2901: it moves the cursor to the log's first kept event.
    "log_trimmed",
}


def _fixed_seq_events() -> dict[str, bool]:
    """Each event type sent with a fixed seq of 1, and whether it names a chat."""
    inner = typing.get_args(protocol.DaemonEventT)[0]
    found: dict[str, bool] = {}
    for cls in typing.get_args(inner):
        fields = cls.model_fields
        seq = fields.get("seq")
        if seq is None or seq.is_required() or seq.default != 1:
            continue
        found[str(fields["type"].default)] = "session_id" in fields
    return found


def _never_sent_to_a_window() -> set[str]:
    """Marked ``@window no`` in ``protocol.py``, such as what a phone's alert line carries."""
    left_out = [entry.cls for entry in read_wire().daemon if entry.tags.get("window") == "no"]
    return {str(cls.model_fields["type"].default) for cls in left_out}


def _connection_scoped() -> set[str]:
    text = CLIENT.read_text(encoding="utf-8")
    block = re.search(r"CONNECTION_SCOPED: ReadonlySet<string> = new Set\(\[(.*?)\]\)", text, re.S)
    assert block is not None, "CONNECTION_SCOPED not found in client.ts"
    # One entry per line; a commented-out one does not count (review of TD-5416).
    return set(re.findall(r'^\s*"([a-z0-9_]+)",', block.group(1), re.M))


def test_the_walk_finds_the_events() -> None:
    events = _fixed_seq_events()
    assert len(events) > 40, "a broken walk cannot pass this file"
    assert events["folder_trust_local"] and events["session_job_source"]
    assert not events["setup_state"]


def test_every_fixed_seq_event_that_names_a_chat_reaches_the_window() -> None:
    scoped = _connection_scoped()
    dropped = sorted(
        kind
        for kind, names_a_chat in _fixed_seq_events().items()
        if names_a_chat and kind not in scoped and kind not in HANDLED_APART
    )
    assert _never_sent_to_a_window() == {"alert", "alert_over", "alerts", "drain_result", "ping"}
    dropped = [kind for kind in dropped if kind not in _never_sent_to_a_window()]
    assert dropped == [], f"the window would drop these as seq duplicates: {dropped}"


def test_the_list_names_only_events_the_daemon_sends() -> None:
    inner = typing.get_args(protocol.DaemonEventT)[0]
    known = {str(cls.model_fields["type"].default) for cls in typing.get_args(inner)}
    assert _connection_scoped() - known == set()
