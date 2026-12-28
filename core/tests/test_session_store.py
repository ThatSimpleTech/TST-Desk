"""Tests for the durable session registry snapshot (TD-1002)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from tstd.session_store import SessionStore


def _written(folder: Path) -> dict[str, str]:
    """Every file under *folder*, by its name."""
    return {path.name: path.read_text() for path in folder.rglob("*") if path.is_file()}


class TestSessionStore:
    async def test_upsert_then_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws/one", "idle")
            recs = store.records()
            assert len(recs) == 1
            assert recs[0].session_id == "s1"
            assert recs[0].workspace_path == "/ws/one"
            assert recs[0].state == "idle"

    async def test_update_state_preserves_created_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle", created_at="t0")
            await store.update_state("s1", "running")
            rec = store.get("s1")
            assert rec is not None
            assert rec.state == "running"
            assert rec.created_at == "t0"

    async def test_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.remove("s1")
            assert store.get("s1") is None
            assert store.records() == []

    async def test_restricted_mode(self) -> None:
        """0o600 on POSIX; on Windows the chmod is a no-op, by decision.

        TD-1406 chose the documented no-op over shelling out to ``icacls``:
        the store lives under ``%LOCALAPPDATA%``, whose ACL already grants
        the user, SYSTEM and Administrators and nobody else, so the
        directory is what protects the file and 0o600 never was.  The
        no-op is asserted rather than skipped so it stays a decision on
        the record instead of an untested silence — see ``docs/windows.md``.
        """
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            path = Path(tmp) / "sessions.json"
            assert path.exists()
            mode = path.stat().st_mode & 0o777
            if sys.platform == "win32":
                # os.chmod can only toggle the read-only attribute, and
                # 0o600 carries a write bit, so the file stays writable
                # and stat reports the Windows default.
                assert mode == 0o666, f"expected the Windows no-op 0o666, got {oct(mode)}"
                assert path.read_text()  # still owner-readable, write did not raise
            else:
                assert mode == 0o600, f"expected 0o600, got {oct(mode)}"

    async def test_writes_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            await SessionStore(Path(tmp)).upsert("s1", "/ws", "idle")
            data = json.loads((Path(tmp) / "sessions.json").read_text())
            assert data[0]["session_id"] == "s1"
            assert "created_at" in data[0]
            assert "updated_at" in data[0]

    async def test_persists_across_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            await SessionStore(Path(tmp)).upsert("s1", "/ws", "running")
            store2 = SessionStore(Path(tmp))
            rec = store2.get("s1")
            assert rec is not None
            assert rec.state == "running"
            assert rec.workspace_path == "/ws"

    async def test_engine_survives_a_state_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle", engine="grok")
            await store.upsert("s1", "/ws", "running")
            rec = store.get("s1")
            assert rec is not None
            assert rec.engine == "grok"
            reloaded = SessionStore(Path(tmp)).get("s1")
            assert reloaded is not None
            assert reloaded.engine == "grok"

    async def test_missing_engine_stays_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            rec = store.get("s1")
            assert rec is not None
            assert rec.engine is None

    async def test_missing_store_loads_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            assert store.records() == []

    async def test_corrupt_store_loads_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sessions.json").write_text("{not valid json")
            store = SessionStore(Path(tmp))
            assert store.records() == []


class TestLifecycleMetadata:
    """Archive + move-to-project durability (TD-1715)."""

    async def test_archived_flag_persists_across_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            assert await store.set_archived("s1", True) is True

            reloaded = SessionStore(Path(tmp))
            rec = reloaded.get("s1")
            assert rec is not None
            assert rec.archived is True

    async def test_unarchive_persists_too(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.set_archived("s1", True)
            await store.set_archived("s1", False)
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.archived is False

    async def test_a_state_refresh_does_not_unfile_a_session(self) -> None:
        """A live session's state changes constantly; archiving must survive it."""
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.set_archived("s1", True)
            await store.update_state("s1", "running")
            await store.upsert("s1", "/ws", "complete")
            rec = store.get("s1")
            assert rec is not None
            assert rec.archived is True

    async def test_workspace_reassignment_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws/origin", "idle")
            created = store.get("s1")
            assert created is not None
            created_at = created.created_at

            assert await store.set_workspace("s1", "/ws/target") is True
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.workspace_path == "/ws/target"
            # A move is not a new session: identity and birthday are kept.
            assert rec.session_id == "s1"
            assert rec.created_at == created_at

    async def test_unknown_ids_report_rather_than_pretending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            assert await store.set_archived("nope", True) is False
            assert await store.set_workspace("nope", "/ws") is False
            assert await store.set_preset("nope", "budget") is False

    async def test_a_store_written_before_this_field_still_loads(self) -> None:
        """Older snapshots have no `archived` key; they must load, not drop."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sessions.json").write_text(
                json.dumps(
                    [
                        {
                            "session_id": "s1",
                            "workspace_path": "/ws",
                            "state": "complete",
                            "created_at": "2026-08-13T10:00:00Z",
                            "updated_at": "2026-08-13T10:00:00Z",
                        }
                    ]
                )
            )
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.archived is False
            assert rec.title is None
            assert rec.preset == ""


class TestSessionTitle:
    """Auto-title from the first non-empty user message (TD-3001)."""

    async def test_first_message_titles_and_later_ones_do_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            assert await store.maybe_set_title("s1", "  Fix the rail titles  ") is True
            rec = store.get("s1")
            assert rec is not None
            assert rec.title == "Fix the rail titles"
            assert rec.auto_title == "Fix the rail titles"

            assert await store.maybe_set_title("s1", "a later message") is False
            assert store.get("s1") is not None
            assert store.get("s1").title == "Fix the rail titles"  # type: ignore[union-attr]
            assert store.get("s1").auto_title == "Fix the rail titles"  # type: ignore[union-attr]

    async def test_empty_and_whitespace_stay_untitled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            assert await store.maybe_set_title("s1", "") is False
            assert await store.maybe_set_title("s1", "   \n\t  ") is False
            rec = store.get("s1")
            assert rec is not None
            assert rec.title is None
            assert rec.auto_title is None

    async def test_title_is_first_line_collapsed_and_capped(self) -> None:
        from tstd.session_store import SESSION_TITLE_MAX_LEN, title_from_user_message

        assert title_from_user_message("hello\nworld") == "hello"
        assert title_from_user_message("  lots   of\tspace  ") == "lots of space"
        long = "x" * (SESSION_TITLE_MAX_LEN + 20)
        assert title_from_user_message(long) == "x" * SESSION_TITLE_MAX_LEN
        assert title_from_user_message("") is None

    async def test_a_key_in_the_title_is_hidden_before_the_cut(self) -> None:
        # TD-5568: the cut left the first 50 of a key's 73 letters, which no
        # pattern knows, and they stayed in the list, its .bak and meta.json.
        key = "sk-or-v1-" + "0a1b2c3d" * 8
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            folder = Path(tmp) / "sessions" / "s1"
            folder.mkdir(parents=True)
            await store.upsert("s1", "/ws", "idle")
            await store.maybe_set_title("s1", f"my key {key} please")
            assert store.get("s1").title == "my key [REDACTED]"  # type: ignore[union-attr]
            await store.set_title("s1", f"key {key}")
            assert store.get("s1").title == "key [REDACTED]"  # type: ignore[union-attr]
            # Ten letters of it before the cut: no pattern knows them.
            await store.set_title("s1", f"{'word ' * 10}{key} please")
            assert store.get("s1").title == f"{'word ' * 10}[REDACTED]"  # type: ignore[union-attr]
            await store.set_title("s1", "My tasks")  # one more save, for the .bak
            written = _written(Path(tmp))
            assert {"sessions.json", "sessions.json.bak", "meta.json"} <= written.keys()
            assert not [name for name, text in written.items() if key[:20] in text]

    async def test_title_survives_upsert_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.maybe_set_title("s1", "Keep this title")
            await store.update_state("s1", "running")
            await store.upsert("s1", "/ws", "complete")
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.title == "Keep this title"
            assert rec.auto_title == "Keep this title"

    async def test_a_store_written_before_title_still_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sessions.json").write_text(
                json.dumps(
                    [
                        {
                            "session_id": "s1",
                            "workspace_path": "/ws",
                            "state": "idle",
                            "created_at": "2026-08-13T10:00:00Z",
                            "updated_at": "2026-08-13T10:00:00Z",
                            "archived": False,
                        }
                    ]
                )
            )
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.title is None
            assert rec.auto_title is None


class TestSessionRename:
    """Display title vs auto_title (TD-3002)."""

    async def test_set_title_writes_display_without_touching_auto_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.maybe_set_title("s1", "First message title")
            assert await store.set_title("s1", "  My custom name  ") is True
            rec = store.get("s1")
            assert rec is not None
            assert rec.title == "My custom name"
            assert rec.auto_title == "First message title"

    async def test_empty_set_title_restores_auto_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.maybe_set_title("s1", "First message title")
            await store.set_title("s1", "Custom")
            assert await store.set_title("s1", "") is True
            rec = store.get("s1")
            assert rec is not None
            assert rec.title == "First message title"
            assert rec.auto_title == "First message title"
            await store.set_title("s1", "   \n\t  ")
            assert store.get("s1").title == "First message title"  # type: ignore[union-attr]
            await store.set_title("s1", None)
            assert store.get("s1").title == "First message title"  # type: ignore[union-attr]

    async def test_empty_set_title_without_auto_title_clears_display(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.set_title("s1", "Custom")
            await store.set_title("s1", "")
            rec = store.get("s1")
            assert rec is not None
            assert rec.title is None
            assert rec.auto_title is None

    async def test_rename_then_first_message_keeps_custom_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.set_title("s1", "Custom")
            assert await store.maybe_set_title("s1", "First message") is True
            rec = store.get("s1")
            assert rec is not None
            assert rec.title == "Custom"
            assert rec.auto_title == "First message"

    async def test_set_title_is_first_line_collapsed_and_capped(self) -> None:
        from tstd.session_store import SESSION_TITLE_MAX_LEN

        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.set_title("s1", "hello\nworld")
            assert store.get("s1").title == "hello"  # type: ignore[union-attr]
            long = "x" * (SESSION_TITLE_MAX_LEN + 20)
            await store.set_title("s1", long)
            assert store.get("s1").title == "x" * SESSION_TITLE_MAX_LEN  # type: ignore[union-attr]

    async def test_rename_survives_upsert_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle")
            await store.maybe_set_title("s1", "Auto")
            await store.set_title("s1", "Custom")
            await store.update_state("s1", "running")
            await store.upsert("s1", "/ws", "complete")
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.title == "Custom"
            assert rec.auto_title == "Auto"

    async def test_a_store_written_before_auto_title_treats_title_as_auto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sessions.json").write_text(
                json.dumps(
                    [
                        {
                            "session_id": "s1",
                            "workspace_path": "/ws",
                            "state": "idle",
                            "created_at": "2026-08-13T10:00:00Z",
                            "updated_at": "2026-08-13T10:00:00Z",
                            "archived": False,
                            "title": "Old title",
                        }
                    ]
                )
            )
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.title == "Old title"
            assert rec.auto_title == "Old title"

    async def test_unknown_id_reports_rather_than_pretending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            assert await store.set_title("nope", "x") is False


class TestSessionPreset:
    """Catalog preset name on the session row (TD-1721)."""

    async def test_upsert_records_and_preserves_preset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle", preset="budget")
            rec = store.get("s1")
            assert rec is not None
            assert rec.preset == "budget"
            await store.upsert("s1", "/ws", "running")
            rec = store.get("s1")
            assert rec is not None
            assert rec.preset == "budget"
            assert rec.state == "running"

    async def test_set_preset_persists_across_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            await store.upsert("s1", "/ws", "idle", preset="tst-default")
            assert await store.set_preset("s1", "local") is True
            rec = SessionStore(Path(tmp)).get("s1")
            assert rec is not None
            assert rec.preset == "local"


def _leftover_temps(directory: Path) -> list[Path]:
    return list(directory.glob(".sessions.json.*.tmp"))


def _slow_replace(monkeypatch: pytest.MonkeyPatch, delay: float = 0.02) -> None:
    """Hold every rename open long enough for a second writer to overlap it."""
    real_replace = os.replace

    def slow(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        time.sleep(delay)
        real_replace(src, dst)

    monkeypatch.setattr("tstd.session_store.os.replace", slow)


async def test_overlapping_writes_are_not_dropped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TD-5016: writers that overlap each land, in order, with no leftovers.

    One shared temp name and no lock let a second rename find the file
    already moved, and that write was dropped (tstd.log 2026-10-14).
    """
    store = SessionStore(tmp_path)
    ids = [f"s{i}" for i in range(20)]
    for sid in ids:
        await store.upsert(sid, "/ws", "idle")
    _slow_replace(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="tstd.session_store"):
        await asyncio.gather(
            *(store.update_state(sid, f"state-{sid}") for sid in ids),
            *(store.maybe_set_title(sid, f"Title {sid}") for sid in ids),
        )

    assert not [r for r in caplog.records if r.getMessage() == "failed to write session store"]
    reloaded = {r.session_id: r for r in SessionStore(tmp_path).records()}
    assert sorted(reloaded) == sorted(ids)
    for sid in ids:
        assert reloaded[sid].state == f"state-{sid}"
        assert reloaded[sid].title == f"Title {sid}"
        assert reloaded[sid].auto_title == f"Title {sid}"
    assert _leftover_temps(tmp_path) == []


async def test_a_failed_write_removes_its_own_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = SessionStore(tmp_path)
    await store.upsert("s1", "/ws", "idle")

    def refuse(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("tstd.session_store.os.replace", refuse)
    with caplog.at_level(logging.WARNING, logger="tstd.session_store"):
        await store.update_state("s1", "running")

    assert [r for r in caplog.records if r.getMessage() == "failed to write session store"]
    assert _leftover_temps(tmp_path) == []
    # The last good write is still the file on disk.
    rec = SessionStore(tmp_path).get("s1")
    assert rec is not None
    assert rec.state == "idle"


async def test_a_cancelled_writer_cannot_overwrite_a_later_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled caller (shutdown, a dropped socket) leaves its thread running.

    The lock has to stay held until that thread lands. Released early, a
    later write lands first and the older payload then replaces it.
    """
    store = SessionStore(tmp_path)
    await store.upsert("s1", "/ws", "idle")
    real_replace = os.replace
    in_rename = threading.Event()
    let_go = threading.Event()
    first_landed = threading.Event()

    def hold_the_first(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if in_rename.is_set():
            real_replace(src, dst)
            return
        in_rename.set()
        let_go.wait(timeout=5)
        real_replace(src, dst)
        first_landed.set()

    monkeypatch.setattr("tstd.session_store.os.replace", hold_the_first)
    first = asyncio.create_task(store.update_state("s1", "running"))
    assert await asyncio.to_thread(in_rename.wait, 5)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    later = asyncio.create_task(store.update_state("s1", "cancelled"))
    await asyncio.sleep(0.05)  # room for the later write to overtake
    let_go.set()
    await later
    assert await asyncio.to_thread(first_landed.wait, 5)

    rec = SessionStore(tmp_path).get("s1")
    assert rec is not None
    assert rec.state == "cancelled"
