"""An unreadable line in a chat's log leaves no hole in the replay (ERR2B-05).

The loader dropped the line and kept the others' seq numbers. A window read
the missing number as a lost frame and re-attached, the replay had the same
hole, and it looped about 90 times a second. Each unreadable line now loads
as an ``event_unreadable`` at its seq.
"""

from __future__ import annotations

import json
from pathlib import Path

from tstd.protocol import EventUnreadable, parse_daemon_event
from tstd.session_persist import SessionPersist


def _line(seq: int, text: str = "hi") -> str:
    return json.dumps({"type": "assistant_delta", "session_id": "s1", "seq": seq, "delta": text})


def _load(tmp_path: Path, lines: list[str]) -> list[object]:
    path = tmp_path / "s1" / "events.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    events = SessionPersist._read_events(path)
    assert events is not None
    return events


def _seqs(events: list[object]) -> list[int]:
    return [e.seq for e in events]  # type: ignore[attr-defined]


def test_a_cut_line_in_the_middle_is_filled(tmp_path: Path) -> None:
    lines = [_line(1), _line(2), _line(3)[:30], _line(4)]
    events = _load(tmp_path, lines)
    assert _seqs(events) == [1, 2, 3, 4]
    hole = events[2]
    assert isinstance(hole, EventUnreadable)
    assert (hole.session_id, hole.kind) == ("s1", "")


def test_a_newer_builds_event_keeps_its_seq_and_type(tmp_path: Path) -> None:
    future = json.dumps({"type": "a_newer_event", "session_id": "s1", "seq": 2, "x": 1})
    events = _load(tmp_path, [_line(1), future, _line(3)])
    assert _seqs(events) == [1, 2, 3]
    assert isinstance(events[1], EventUnreadable) and events[1].kind == "a_newer_event"


def test_a_cut_last_line_with_no_seq_adds_nothing(tmp_path: Path) -> None:
    events = _load(tmp_path, [_line(1), _line(2), '{"type": "assistant_del'])
    assert _seqs(events) == [1, 2]


def test_a_good_log_loads_unchanged(tmp_path: Path) -> None:
    events = _load(tmp_path, [_line(1), _line(2)])
    assert not any(isinstance(e, EventUnreadable) for e in events)
    assert _seqs(events) == [1, 2]


def test_a_newer_versions_line_outlives_the_shortening_of_the_log(tmp_path: Path) -> None:
    """TD-5581: the log is rewritten at its cap, and the line was gone for that version too."""
    path = tmp_path / "sessions" / "s1" / "events.jsonl"
    path.parent.mkdir(parents=True)
    newer = json.dumps({"type": "a_newer_event", "session_id": "s1", "seq": 7, "said": "caf\u00e9"})
    changed = json.dumps({"type": "assistant_delta", "session_id": "s1", "seq": 8, "delta": [1]})
    old = json.dumps({"type": "a_newer_event", "session_id": "s1", "seq": 1})
    lines = [old, *(_line(n) for n in range(2, 7)), newer, changed, _line(9)[:20], _line(10)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    store = SessionPersist(tmp_path, log_max_events=10)
    event = parse_daemon_event(_line(11))
    assert store.append_event("s1", event).trimmed  # type: ignore[arg-type]

    left = path.read_text(encoding="utf-8").splitlines()
    assert newer in left and changed in left and old not in left
    # A broken line has nothing to keep. This version reads the log as before.
    assert _line(9)[:20] not in left
    events = SessionPersist._read_events(path)
    assert events is not None
    assert _seqs(list(events)) == list(range(events[0].seq, 12))
    unread = [(e.seq, e.kind) for e in events if isinstance(e, EventUnreadable)]
    assert unread == [(7, "a_newer_event"), (8, "assistant_delta"), (9, "")]
