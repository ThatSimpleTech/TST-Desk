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
    import shutil

    data = tmp_path / "d"
    store = SessionStore(data)
    await store.upsert("s1", "/work/app", "idle")
    (data / "sessions" / "s1").mkdir(parents=True)
    await store.set_title("s1", "Gone")
    assert (data / "sessions" / "s1" / "meta.json").exists()
    await store.remove("s1")
    shutil.rmtree(data / "sessions" / "s1")  # as SessionPersist.remove does
    await store.set_title("s1", "late write")  # a rename racing the delete
    _damage(data)
    assert SessionStore(data).get("s1") is None


async def test_a_new_chat_keeps_its_meta_once_its_folder_exists(tmp_path: Path) -> None:
    # Review of TD-5387: a chat is created before its folder; the meta was
    # cached as written and never written, so its preset was lost.
    data = tmp_path / "d"
    store = SessionStore(data)
    await store.upsert("s1", "/work/app", "idle", preset="fast")
    assert not (data / "sessions" / "s1").exists()
    (data / "sessions" / "s1").mkdir(parents=True)  # its first event lands
    await store.touch("s1")  # its first turn
    _damage(data)
    record = SessionStore(data).get("s1")
    assert record is not None and record.preset == "fast"


async def test_a_log_that_is_not_utf8_never_stops_a_recovery(tmp_path: Path) -> None:
    data = tmp_path / "d"
    folder = data / "sessions" / "s1"
    folder.mkdir(parents=True)
    (folder / "events.jsonl").write_bytes(
        b'{"type": "boundary_update", "folder_trust": {"folder": "/work/app"}}\n'
        b'{"type": "user_turn", "content": "caf\xc3'  # cut mid-character
    )
    (data / "sessions" / "s2").mkdir()
    (data / "sessions" / "s2" / "meta.json").write_text(json.dumps({"workspace_path": "/work/b"}))
    _damage(data)
    store = SessionStore(data)
    assert store.recovery is not None
    assert {r.session_id for r in store.records()} == {"s1", "s2"}


async def test_a_worktree_chat_keeps_its_worktree(tmp_path: Path) -> None:
    data = tmp_path / "d"
    store = SessionStore(data)
    tree = {"path": "/work/app/.tst/worktrees/x", "branch": "tst/x", "filled": True}
    await store.upsert("s1", "/work/app", "idle", worktree=tree)
    (data / "sessions" / "s1").mkdir(parents=True)
    await store.touch("s1")
    _damage(data)
    record = SessionStore(data).get("s1")
    assert record is not None and record.worktree == tree and record.workspace_path == "/work/app"


async def test_a_title_cleared_on_purpose_stays_cleared(tmp_path: Path) -> None:
    data = tmp_path / "d"
    store = SessionStore(data)
    await store.upsert("s1", "/work/app", "idle")
    (data / "sessions" / "s1").mkdir(parents=True)
    await store.set_title("s1", "Old name")
    await store.set_title("s1", "")  # back to no title (no auto title either)
    (data / "sessions.json").write_text("not json", encoding="utf-8")
    record = SessionStore(data).get("s1")
    assert record is not None and record.title is None


def test_windows_and_unc_folders_count_and_drive_relative_does_not() -> None:
    from tstd.store_recovery import _absolute

    assert _absolute("/work/app") and _absolute("C:\\work") and _absolute("D:/work")
    assert _absolute("\\\\server\\share\\app")
    assert not _absolute("C:work") and not _absolute("work")


def test_two_damages_in_one_second_keep_both_copies(tmp_path: Path) -> None:
    path = tmp_path / "sessions.json"
    path.write_text("first", encoding="utf-8")
    one = set_aside(path)
    path.write_text("second", encoding="utf-8")
    two = set_aside(path)
    assert one is not None and two is not None and one != two
    assert {one.read_text(), two.read_text()} == {"first", "second"}


async def test_a_closed_worktree_stays_closed_after_a_rebuild(tmp_path: Path) -> None:
    data = tmp_path / "d"
    store = SessionStore(data)
    tree = {"path": "/work/app/.tst/worktrees/x", "branch": "tst/x", "filled": True}
    await store.upsert("s1", "/work/app", "idle", worktree=tree)
    (data / "sessions" / "s1").mkdir(parents=True)
    await store.touch("s1")
    await store.set_worktree("s1", None)  # the worktree was closed
    (data / "sessions.json").write_text("not json", encoding="utf-8")
    record = SessionStore(data).get("s1")
    assert record is not None and record.worktree is None


async def test_a_recovered_list_is_written_back_at_once(tmp_path: Path) -> None:
    data = tmp_path / "d"
    store = SessionStore(data)
    await store.upsert("s1", "/work/app", "idle")
    (data / "sessions" / "s1").mkdir(parents=True)
    await store.set_title("s1", "Kept")
    _damage(data)
    SessionStore(data)  # recovers, then the app stops before any save
    again = SessionStore(data)
    assert again.get("s1") is not None
