"""UPGRADE-01/02, the audit's gaps: a newer version's data is left as it is.

- The stamp compares the app version, not only the data format, which only
  moves when someone bumps it.
- templates.json from a newer version was read as empty and overwritten.
- A newer phone permissions file read as no grants, and the next save
  replaced it with this version's.
- In read-only mode the session store still wrote a copy of itself.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import yaml

from tests.machine_helpers import Fleet, ask, window
from tests.test_scheduler_templates import _draft
from tstd import data_version, phone_permissions
from tstd.data_version import check_and_stamp, is_newer_version, set_read_only
from tstd.scheduler.template_check import TemplateError
from tstd.scheduler.templates import list_templates, save_template, templates_path


@pytest.fixture(autouse=True)
def writable() -> None:
    set_read_only(None)


@pytest.mark.parametrize(
    ("stamped", "ours", "newer"),
    [
        ("0.5.11", "0.5.10", True),
        ("0.6.0", "0.5.10", True),
        ("0.5.9", "0.5.10", False),
        ("0.5.10", "0.5.10", False),
        ("0.5.10+6", "0.5.10", False),
        ("0.5.0", "0.5", False),
        ("a newer version", "0.5.10", False),
    ],
)
def test_versions_compare_as_releases(stamped: str, ours: str, newer: bool) -> None:
    assert is_newer_version(stamped, ours) is newer


def test_a_newer_app_on_the_same_format_opens_read_only(tmp_path: Path) -> None:
    stamp = tmp_path / data_version.STAMP_NAME
    stamp.write_text(json.dumps({"format": data_version.DATA_FORMAT, "written_by": "0.5.11"}))
    found = check_and_stamp(tmp_path, "0.5.10")
    assert found is not None and found.written_by == "0.5.11"
    assert json.loads(stamp.read_text())["written_by"] == "0.5.11", "the stamp was kept"
    assert check_and_stamp(tmp_path, "0.5.12") is None  # a later build takes it over
    assert json.loads(stamp.read_text())["written_by"] == "0.5.12"


def test_a_newer_templates_file_is_neither_emptied_nor_overwritten(tmp_path: Path) -> None:
    path = templates_path(tmp_path)
    path.parent.mkdir(parents=True)
    body = {"version": 2, "templates": [{"id": "t" * 32, "name": "Mine", "shape": "new"}]}
    path.write_text(json.dumps(body))
    with pytest.raises(TemplateError) as refused:
        save_template(tmp_path, _draft(), catalog={})
    assert refused.value.code == "templates_newer"
    assert json.loads(path.read_text()) == body


def test_rows_and_keys_this_version_cannot_show_are_kept(tmp_path: Path) -> None:
    path = templates_path(tmp_path)
    save_template(tmp_path, _draft(name="Known"), catalog={})
    saved = json.loads(path.read_text())
    saved["templates"][0]["colour"] = "teal"  # a newer version's field
    unreadable = {"id": "u" * 32, "name": "", "cadence": "on the full moon"}
    saved["templates"].append(unreadable)
    path.write_text(json.dumps(saved))
    assert [t.name for t in list_templates(tmp_path) if not t.builtin] == ["Known"]
    save_template(tmp_path, _draft(name="Another"), catalog={})
    rows = json.loads(path.read_text())["templates"]
    assert rows[0]["colour"] == "teal"
    assert unreadable in rows
    assert [r.get("name") for r in rows] == ["Known", "Another", ""]


def test_a_damaged_templates_file_is_kept_aside_before_a_save(tmp_path: Path) -> None:
    path = templates_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{ not json")
    list_templates(tmp_path)
    assert list(path.parent.glob("templates.json.unread-*")) == [], "reading copies nothing"
    save_template(tmp_path, _draft(), catalog={})
    (copy,) = path.parent.glob("templates.json.unread-*")
    assert copy.read_text() == "{ not json"


def test_a_newer_phone_permissions_file_reads_off_and_is_not_replaced(tmp_path: Path) -> None:
    path = phone_permissions.permissions_path(tmp_path)
    body = {"version": 2, "grants": {"mcp_servers": {"enabled": True, "scope": "all"}}}
    path.write_text(yaml.safe_dump(body))
    assert phone_permissions.load_grants(tmp_path) == {}
    assert phone_permissions.newer_file(tmp_path)
    with pytest.raises(phone_permissions.NewerFile, match="newer TST Desk"):
        phone_permissions.save_grants(tmp_path, {})
    assert yaml.safe_load(path.read_text()) == body


def test_a_capability_this_version_does_not_know_is_kept(tmp_path: Path) -> None:
    path = phone_permissions.permissions_path(tmp_path)
    body = {"version": 1, "grants": {"future_power": {"enabled": True}}}
    path.write_text(yaml.safe_dump(body))
    phone_permissions.save_grants(tmp_path, {})
    grants = yaml.safe_load(path.read_text())["grants"]
    assert grants["future_power"] == {"enabled": True}


def test_read_only_mode_keeps_no_copy_of_the_session_store(tmp_path: Path) -> None:
    from tstd.session_store import SessionStore

    store = tmp_path / "sessions.json"
    store.write_text(json.dumps(["junk row"]))  # a row this build cannot read
    set_read_only(data_version.NewerData(2, "0.6.0"))
    try:
        SessionStore(tmp_path)
    finally:
        set_read_only(None)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sessions.json"]


# ── what the window is told (review of TD-5386) ─────────────────────


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


async def test_a_newer_app_version_alone_opens_the_folder_read_only(
    tmp_path: Path, fleet: Fleet
) -> None:
    from tstd import __version__

    data = tmp_path / "d"
    await fleet.stop(await fleet.start(data))  # a folder this version used
    later = ".".join([*__version__.split(".")[:-1], str(int(__version__.split(".")[-1]) + 1)])
    (data / data_version.STAMP_NAME).write_text(
        json.dumps({"format": data_version.DATA_FORMAT, "written_by": later})
    )
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        assert state["data_written_by"] == later


async def test_the_window_hears_why_templates_and_phone_grants_are_missing(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = tmp_path / "d"
    path = templates_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 2, "templates": []}))
    phone_permissions.permissions_path(data).write_text(yaml.safe_dump({"version": 2}))
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        listed = await ask(ws, {"type": "list_job_templates"}, "job_templates")
        assert listed["saved_by_newer"] is True
        frame = {
            "type": "save_job_template",
            "name": "Mine",
            "instruction": "x",
            "cadence": "weekdays at 7:45",
            "deliver_to": "window",
        }
        refused = await ask(ws, frame, "error")
        assert refused["code"] == "templates_newer"
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        assert state["phone_permissions_newer"] is True


def test_a_folder_this_build_stamped_is_read_only_to_a_format_1_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5420: the chained audit log is format 2. A format-1 build's unchained
    inserts would fail Doctor for good, so it must only read the folder."""
    assert check_and_stamp(tmp_path, "0.5.10") is None
    monkeypatch.setattr(data_version, "DATA_FORMAT", 1)
    found = check_and_stamp(tmp_path, "0.5.10")
    assert found is not None and found.format >= 2
