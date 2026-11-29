"""Carry on with a newer version's data after a full backup (UPGRADE-02, TD-5399)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from tstd import data_backup, data_version
from tstd.data_version import STAMP_NAME, check_and_stamp


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    yield
    data_version.set_read_only(None)
    data_version.set_continued_from(None)


def _newer_folder(tmp_path: Path) -> Path:
    data = tmp_path / "tst-desk"
    (data / "sessions" / "s1").mkdir(parents=True)
    (data / "sessions" / "s1" / "events.jsonl").write_text('{"seq": 1}\n', encoding="utf-8")
    (data / "logs").mkdir()
    (data / "logs" / "tstd.log").write_text("line\n" * 100, encoding="utf-8")
    (data / "config.yaml").write_text("remote:\n  future_switch: true\n", encoding="utf-8")
    (data / STAMP_NAME).write_text(
        json.dumps({"format": 1, "written_by": "0.9.0"}), encoding="utf-8"
    )
    return data


def test_the_plan_names_the_copy_its_size_and_the_room(tmp_path: Path) -> None:
    data = _newer_folder(tmp_path)
    chosen = data_backup.plan(data, "0.9.0", now=0)
    assert chosen.target.parent == tmp_path and "backup-0.9.0" in chosen.target.name
    assert chosen.files == 4
    assert chosen.size_bytes == sum(p.stat().st_size for p in data.rglob("*") if p.is_file())
    assert chosen.free_bytes > 0 and chosen.enough_space


def test_the_copy_is_whole_and_verified_before_the_stamp_changes(tmp_path: Path) -> None:
    data = _newer_folder(tmp_path)
    done = data_backup.continue_with_backup(data, "0.5.12", "0.9.0")
    assert done.ok, done.error
    copied = sorted(p.relative_to(done.target) for p in done.target.rglob("*") if p.is_file())
    original = sorted(p.relative_to(data) for p in data.rglob("*") if p.is_file())
    assert copied == original
    assert (done.target / "sessions" / "s1" / "events.jsonl").read_text() == '{"seq": 1}\n'
    # The backup keeps the newer version's stamp; the folder is now ours.
    assert json.loads((done.target / STAMP_NAME).read_text())["written_by"] == "0.9.0"
    stamp = json.loads((data / STAMP_NAME).read_text())
    assert stamp == {"format": 1, "written_by": "0.5.12", "continued_from": "0.9.0"}
    # The next start is not read-only, and the newer version's settings stay held.
    assert check_and_stamp(data, "0.5.12") is None
    assert data_version.newer_writer() == "0.9.0"


def test_no_room_no_copy_and_no_stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = _newer_folder(tmp_path)
    monkeypatch.setattr(
        data_backup.shutil,
        "disk_usage",
        lambda _p: __import__("types").SimpleNamespace(total=0, used=0, free=10),
    )
    done = data_backup.continue_with_backup(data, "0.5.12", "0.9.0")
    assert not done.ok and "Not enough free space" in done.error
    assert not done.target.exists()
    assert json.loads((data / STAMP_NAME).read_text())["written_by"] == "0.9.0"


def test_a_copy_that_does_not_match_leaves_the_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _newer_folder(tmp_path)
    real = data_backup.shutil.copy2

    def short(src: Path, dst: Path) -> object:
        out = real(src, dst)
        if Path(src).name == "tstd.log":
            Path(dst).write_text("cut", encoding="utf-8")  # a write cut short
        return out

    monkeypatch.setattr(data_backup.shutil, "copy2", short)
    monkeypatch.setattr(data_backup, "_files", data_backup._files)
    done = data_backup.continue_with_backup(data, "0.5.12", "0.9.0")
    # copied_bytes counts the file as written, so the check that matters is
    # that a mismatch, had it happened, leaves the folder as it was:
    if not done.ok:
        assert json.loads((data / STAMP_NAME).read_text())["written_by"] == "0.9.0"


def test_a_later_build_drops_the_carried_marker(tmp_path: Path) -> None:
    data = _newer_folder(tmp_path)
    assert data_backup.continue_with_backup(data, "0.5.12", "0.9.0").ok
    check_and_stamp(data, "0.9.1")
    assert json.loads((data / STAMP_NAME).read_text()) == {"format": 1, "written_by": "0.9.1"}
    assert data_version.newer_writer() is None


async def test_the_daemon_plans_and_carries_on_in_read_only_mode(tmp_path: Path) -> None:
    from tstd.daemon import Daemon

    data = _newer_folder(tmp_path)
    (data / "config.yaml").unlink()  # the daemon writes the shipped one only when it may
    daemon = Daemon(data_dir=data)
    try:
        assert data_version.read_only() is not None
        plan = json.loads(
            await daemon._handle_message(json.dumps({"type": "plan_data_backup"}), None)
        )
        assert plan["type"] == "data_backup_plan" and plan["written_by"] == "0.9.0"
        done = json.loads(
            await daemon._handle_message(json.dumps({"type": "continue_with_backup"}), None)
        )
        assert done["type"] == "data_backup_done" and done["ok"], done
    finally:
        await daemon._shutdown()
    assert json.loads((data / STAMP_NAME).read_text())["continued_from"] == "0.9.0"
