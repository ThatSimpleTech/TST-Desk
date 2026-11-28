"""ERR2B-04, the audit's gaps: a rebuilt chat list keeps what the list knew.

- The rebuild needed a "Workspace root:" line, which 28 of 183 real
  folders lack; the event log names the folder too.
- Title, archive state and preset were lost on rebuild; each folder now
  keeps its own meta.json, also laid over a .bak that is one save behind.
- A second damage in the same second replaced the first .damaged copy.
"""

from __future__ import annotations

import json
from pathlib import Path

from tstd.session_store import SessionStore
from tstd.store_recovery import set_aside


def _log(folder: Path, *events: dict[str, object]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "events.jsonl").open("w", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event) + "\n")


def _damage(data: Path) -> None:
    (data / "sessions.json").write_text('[{"session_id": "x", "work', encoding="utf-8")
    (data / "sessions.json.bak").unlink(missing_ok=True)


async def test_a_folder_with_no_workspace_line_is_rebuilt_from_its_log(tmp_path: Path) -> None:
    data = tmp_path / "d"
    folder = data / "sessions" / "s1"
    _log(
        folder,
        {"type": "boundary_update", "folder_trust": {"folder": "/work/app", "state": "trusted"}},
        {"type": "user_turn", "content": "Fix the login page", "seq": 2},
    )
    (folder / "conversation.json").write_text(
        json.dumps([{"role": "user", "content": "Fix the login page"}]), encoding="utf-8"
    )
    data.mkdir(exist_ok=True)
    _damage(data)
    store = SessionStore(data)
    record = store.get("s1")
    assert record is not None
    assert record.workspace_path == "/work/app"
    assert record.title == "Fix the login page"


async def test_title_archive_and_preset_survive_a_rebuild(tmp_path: Path) -> None:
    data = tmp_path / "d"
    first = SessionStore(data)
    await first.upsert("s1", "/work/app", "idle", preset="fast")
    (data / "sessions" / "s1").mkdir(parents=True)  # its first event made the folder
    await first.set_title("s1", "Login redesign")
    await first.set_archived("s1", True)
    _damage(data)
    rebuilt = SessionStore(data)
    record = rebuilt.get("s1")
    assert record is not None
    assert (record.title, record.archived, record.preset, record.workspace_path) == (
        "Login redesign",
        True,
        "fast",
        "/work/app",
    )
    assert rebuilt.recovery is not None and rebuilt.recovery.rebuilt == 1


async def test_a_backup_one_save_behind_takes_the_folders_newer_title(tmp_path: Path) -> None:
    data = tmp_path / "d"
    store = SessionStore(data)
    await store.upsert("s1", "/work/app", "idle")
    (data / "sessions" / "s1").mkdir(parents=True)
    await store.set_title("s1", "Old name")
    await store.set_title("s1", "New name")  # .bak now holds "Old name"
    (data / "sessions.json").write_text("not json", encoding="utf-8")
    record = SessionStore(data).get("s1")
    assert record is not None and record.title == "New name"


async def test_a_deleted_chat_does_not_come_back(tmp_path: Path) -> None:
    data = tmp_path / "d"
    store = SessionStore(data)
    await store.upsert("s1", "/work/app", "idle")
    await store.set_title("s1", "Gone")  # no folder yet: nothing is written
    assert not (data / "sessions" / "s1").exists()


def test_two_damages_in_one_second_keep_both_copies(tmp_path: Path) -> None:
    path = tmp_path / "sessions.json"
    path.write_text("first", encoding="utf-8")
    one = set_aside(path)
    path.write_text("second", encoding="utf-8")
    two = set_aside(path)
    assert one is not None and two is not None and one != two
    assert {one.read_text(), two.read_text()} == {"first", "second"}
