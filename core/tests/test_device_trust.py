"""TD-5441: full trust for a paired device, the record and the policy.

The record fails closed, a grant and a revoke round-trip through the file,
removing a device takes its full trust with it, and a re-paired device
starts without it. In the policy a device with full trust needs no phone
permission and is not held to the never-list (TD-5301); every other peer
is exactly as before, and no remote peer can send the grant verb.
"""

from __future__ import annotations

import importlib.util
import logging
import stat
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from tests.test_peer_policy import (
    BRIDGED,
    LOOPBACK_PLAIN,
    MACHINE,
    PHONE_PLAIN,
    PHONE_VIEWER,
    PLAIN_REMOTE,
    SELF_PAIRED,
    VIEWER,
    _code,
    _msg,
)
from tstd import data_version, device_trust
from tstd.data_version import NewerData
from tstd.device_trust import (
    DeviceTrustStore,
    ReadOnlyFolder,
    Trust,
    load,
    newer_file,
    save,
    trust_path,
)
from tstd.peer_policy import (
    FULL_TRUST_REFUSAL,
    GRANTING_VERBS,
    LOOPBACK_VERBS,
    MACHINE_VERBS,
    VIEWER_MACHINE_VERBS,
    check,
)
from tstd.phone_permissions import NewerFile
from tstd.phone_verbs import PHONE_OPT_IN, required_capability
from tstd.remote_devices import RemoteDeviceRegistry

_GENERATOR = Path(__file__).resolve().parent.parent / "scripts" / "generate_protocol_fixtures.py"
DEVICE = "dev_0123456789ab"
PAIRED = "2026-12-01T10:00:00Z"
GOOD: dict[str, Any] = {
    "full_trust": True,
    "paired_at": PAIRED,
    "granted_at": "2026-12-02T09:00:00Z",
}


def _fixtures() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_trust_fixtures", _GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(tmp_path: Path, body: object) -> None:
    trust_path(tmp_path).write_text(yaml.safe_dump(body), encoding="utf-8")


def _registry(tmp_path: Path) -> RemoteDeviceRegistry:
    reg = RemoteDeviceRegistry(tmp_path)
    reg.load()
    return reg


# ── the record fails closed ──────────────────────────────────────────


class TestReading:
    def test_a_missing_file_is_no_full_trust(self, tmp_path: Path) -> None:
        assert load(tmp_path) == {} and not newer_file(tmp_path)

    @pytest.mark.parametrize(
        "text",
        ["{not: [yaml", "\xff\xfe", "- a list\n", "just text\n", "version: 1\ndevices: [a, b]\n"],
    )
    def test_a_damaged_file_is_no_full_trust(self, tmp_path: Path, text: str) -> None:
        trust_path(tmp_path).write_text(text, encoding="utf-8", errors="surrogateescape")
        assert load(tmp_path) == {}

    def test_an_unreadable_file_is_no_full_trust(self, tmp_path: Path) -> None:
        trust_path(tmp_path).mkdir()  # reading a directory is an OSError
        assert load(tmp_path) == {}

    @pytest.mark.parametrize("version", [None, 0, "1", True, 1.0])
    def test_a_wrong_version_is_no_full_trust(self, tmp_path: Path, version: object) -> None:
        _write(tmp_path, {"version": version, "devices": {DEVICE: GOOD}})
        assert load(tmp_path) == {}

    def test_a_newer_versions_file_is_no_full_trust_and_is_not_replaced(
        self, tmp_path: Path
    ) -> None:
        _write(tmp_path, {"version": 2, "devices": {DEVICE: GOOD}})
        before = trust_path(tmp_path).read_text(encoding="utf-8")
        assert load(tmp_path) == {} and newer_file(tmp_path)
        with pytest.raises(NewerFile):
            save(tmp_path, {DEVICE: Trust(paired_at=PAIRED, granted_at="x")})
        assert trust_path(tmp_path).read_text(encoding="utf-8") == before

    @pytest.mark.parametrize(
        "entry",
        [
            {**GOOD, "full_trust": "true"},
            {**GOOD, "full_trust": 1},
            {**GOOD, "full_trust": "yes"},
            {**GOOD, "full_trust": False},
            {k: v for k, v in GOOD.items() if k != "full_trust"},
            {**GOOD, "paired_at": None},
            {**GOOD, "paired_at": ""},
            {**GOOD, "paired_at": 20261201},
            "full_trust",
            True,
            None,
        ],
    )
    def test_anything_but_exactly_true_is_no_full_trust(self, tmp_path: Path, entry: Any) -> None:
        _write(tmp_path, {"version": 1, "devices": {DEVICE: entry}})
        assert load(tmp_path) == {}

    @pytest.mark.parametrize("device_id", ["dev_XYZ", "phone", "dev_0123456789abc", 7])
    def test_an_id_that_is_no_device_id_is_left_out(self, tmp_path: Path, device_id: Any) -> None:
        _write(tmp_path, {"version": 1, "devices": {device_id: GOOD}})
        assert load(tmp_path) == {}

    def test_a_plain_entry_reads(self, tmp_path: Path) -> None:
        _write(tmp_path, {"version": 1, "devices": {DEVICE: GOOD}})
        assert load(tmp_path) == {DEVICE: Trust(paired_at=PAIRED, granted_at=GOOD["granted_at"])}


# ── the store, against the live device list ──────────────────────────


class TestTheStore:
    def test_an_unknown_device_holds_nothing(self, tmp_path: Path) -> None:
        _write(tmp_path, {"version": 1, "devices": {DEVICE: GOOD}})
        store = DeviceTrustStore(tmp_path, _registry(tmp_path))
        assert not store.holds(DEVICE) and not store.holds(None)
        assert store.since(DEVICE) is None and store.doctor_row(named=True) is None

    def test_grant_and_revoke_round_trip(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        other, _ = reg.add("Tablet")
        store = DeviceTrustStore(tmp_path, reg)
        assert not store.holds(phone.id)
        with caplog.at_level(logging.INFO, logger="tstd"):
            store.grant(phone.id)
        assert store.holds(phone.id) and not store.holds(other.id)
        assert store.since(phone.id)
        on_disk = yaml.safe_load(trust_path(tmp_path).read_text(encoding="utf-8"))
        assert on_disk["version"] == 1
        assert on_disk["devices"][phone.id]["full_trust"] is True
        assert on_disk["devices"][phone.id]["paired_at"] == phone.paired_at
        assert stat.S_IMODE(trust_path(tmp_path).stat().st_mode) == 0o600
        # A fresh start reads the same.
        assert DeviceTrustStore(tmp_path, reg).holds(phone.id)
        row = store.doctor_row(named=True)
        assert row is not None and row.status == "warn" and "Pixel" in row.detail
        assert phone.id in row.detail and "can run anything" in row.detail
        # Anyone the device list is not shown to gets no row at all.
        assert store.doctor_row(named=False) is None

        with caplog.at_level(logging.INFO, logger="tstd"):
            assert store.revoke(phone.id) == (True, True)
        assert not store.holds(phone.id) and store.doctor_row(named=True) is None
        assert not DeviceTrustStore(tmp_path, reg).holds(phone.id)
        assert store.revoke(phone.id) == (False, True)
        logged = {r.getMessage(): getattr(r, "extra_fields", {}) for r in caplog.records}
        for message in ("device given full trust", "device full trust removed"):
            assert logged[message]["device_id"] == phone.id, message
            assert logged[message]["device_name"] == "Pixel", message

    def test_another_computer_can_be_given_it_and_unknown_id_cannot(self, tmp_path: Path) -> None:
        reg = _registry(tmp_path)
        machine, _ = reg.add("tower", kind="machine")
        store = DeviceTrustStore(tmp_path, reg)
        with pytest.raises(ValueError, match="No paired device"):
            store.grant(DEVICE)
        assert not trust_path(tmp_path).exists()
        # Paired machines (TD-5441) can be granted and revoked full trust.
        store.grant(machine.id)
        assert store.holds(machine.id)
        assert DeviceTrustStore(tmp_path, reg).holds(machine.id)
        assert store.revoke(machine.id) == (True, True)
        assert not store.holds(machine.id)

    def test_unpairing_clears_it_and_pairing_again_does_not_bring_it_back(
        self, tmp_path: Path
    ) -> None:
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        store = DeviceTrustStore(tmp_path, reg)
        reg.on_removed = store.forget
        store.grant(phone.id)
        assert reg.remove(phone.id)
        assert not store.holds(phone.id)
        on_disk = yaml.safe_load(trust_path(tmp_path).read_text(encoding="utf-8"))
        assert on_disk["devices"] == {}
        again, _ = reg.add("Pixel")
        assert again.id != phone.id and not store.holds(again.id)

    def test_an_entry_for_an_earlier_pairing_holds_nothing(self, tmp_path: Path) -> None:
        """A device record paired again under the same id is not the one trusted."""
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        _write(
            tmp_path,
            {"version": 1, "devices": {phone.id: {**GOOD, "paired_at": "2020-01-01T00:00:00Z"}}},
        )
        assert not DeviceTrustStore(tmp_path, reg).holds(phone.id)
        _write(
            tmp_path, {"version": 1, "devices": {phone.id: {**GOOD, "paired_at": phone.paired_at}}}
        )
        assert DeviceTrustStore(tmp_path, reg).holds(phone.id)

    def test_a_newer_file_cannot_be_changed_and_memory_stays(self, tmp_path: Path) -> None:
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        _write(tmp_path, {"version": 2, "devices": {}})
        store = DeviceTrustStore(tmp_path, reg)
        assert store.saved_by_newer()
        with pytest.raises(NewerFile):
            store.grant(phone.id)
        assert not store.holds(phone.id)

    @pytest.mark.parametrize(
        "edit",
        [
            lambda path: path.unlink(),
            lambda path: path.write_text(
                path.read_text(encoding="utf-8").replace("full_trust: true", "full_trust: false"),
                encoding="utf-8",
            ),
            lambda path: path.write_text("{not yaml", encoding="utf-8"),
        ],
        ids=["deleted", "set-false", "damaged"],
    )
    def test_a_hand_edit_applies_to_the_next_check(self, tmp_path: Path, edit: Any) -> None:
        """No restart: the file is read again when its size or time changes (review round 1)."""
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        store = DeviceTrustStore(tmp_path, reg)
        store.grant(phone.id)
        assert store.holds(phone.id)
        edit(trust_path(tmp_path))
        assert not store.holds(phone.id)
        assert store.since(phone.id) is None and store.doctor_row(named=True) is None

    def test_a_file_written_meanwhile_is_read(self, tmp_path: Path) -> None:
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        store = DeviceTrustStore(tmp_path, reg)
        assert not store.holds(phone.id)
        body = {"version": 1, "devices": {phone.id: {**GOOD, "paired_at": phone.paired_at}}}
        _write(tmp_path, body)
        assert store.holds(phone.id)

    def test_a_read_only_folder_refuses_a_grant_and_keeps_a_revoke_until_restart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """UPGRADE-02: nothing is written; a grant says so, a revoke holds in memory."""
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        other, _ = reg.add("Tablet")
        store = DeviceTrustStore(tmp_path, reg)
        store.grant(phone.id)
        before = trust_path(tmp_path).read_text(encoding="utf-8")
        monkeypatch.setattr(data_version, "_read_only", NewerData(format=9, written_by="9.9.9"))
        with pytest.raises(ReadOnlyFolder, match="newer TST Desk"):
            store.grant(other.id)
        assert not store.holds(other.id)
        assert store.revoke(phone.id) == (True, False)
        assert not store.holds(phone.id)
        assert trust_path(tmp_path).read_text(encoding="utf-8") == before
        # The next start reads the file, which still has it.
        assert DeviceTrustStore(tmp_path, reg).holds(phone.id)

    def test_a_revoke_not_saved_survives_a_touch_of_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Confirmation review: a re-read after a touch (same bytes, new time) brought
        a read-only revoke back. Memory wins until the next start."""
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        store = DeviceTrustStore(tmp_path, reg)
        store.grant(phone.id)
        monkeypatch.setattr(data_version, "_read_only", NewerData(format=9, written_by="9.9.9"))
        assert store.revoke(phone.id) == (True, False)
        path = trust_path(tmp_path)
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        assert not store.holds(phone.id)
        assert DeviceTrustStore(tmp_path, reg).holds(phone.id)

    def test_a_replacement_keeping_size_and_time_is_still_read(self, tmp_path: Path) -> None:
        """Confirmation review: ``cp -p`` of a same-size file kept the old size and time,
        so trust was never re-read. The change time and inode catch it."""
        import os

        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        store = DeviceTrustStore(tmp_path, reg)
        store.grant(phone.id)
        path = trust_path(tmp_path)
        text = path.read_text(encoding="utf-8")
        same_size = text.replace("full_trust: true", "full_trust: null")
        assert len(same_size) == len(text)
        before = path.stat()
        spare = tmp_path / "spare.yaml"
        spare.write_text(same_size, encoding="utf-8")
        os.utime(spare, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(spare, path)
        assert path.stat().st_mtime_ns == before.st_mtime_ns
        assert path.stat().st_size == before.st_size
        assert not store.holds(phone.id)

    def test_a_failed_write_leaves_memory_as_it_was(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reg = _registry(tmp_path)
        phone, _ = reg.add("Pixel")
        store = DeviceTrustStore(tmp_path, reg)

        def refuse(*_: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(device_trust, "save", refuse)
        with pytest.raises(OSError):
            store.grant(phone.id)
        assert not store.holds(phone.id)


# ── the policy ───────────────────────────────────────────────────────


def _opt_in_frames() -> list[Any]:
    """One real message per opt-in verb, each one that needs its permission."""
    fixtures = _fixtures().FIXTURES
    frames = [fixtures[verb] for verb in sorted(PHONE_OPT_IN)]
    assert all(required_capability(f) is not None for f in frames)
    return frames


NEVER_FRAMES = [_msg("shutdown"), _msg("set_cu_kill", killed=False)]


class TestThePolicy:
    @pytest.mark.parametrize("phone", [PHONE_VIEWER, PHONE_PLAIN])
    def test_a_full_trust_device_needs_no_permission_for_any_opt_in_verb(self, phone: Any) -> None:
        for frame in _opt_in_frames():
            assert check(frame, phone, bridged=False, full_trust=True) is None, frame.type
            # An ordinary phone, no grants: refused, as before.
            refusal = check(frame, phone, bridged=False)
            assert _code(refusal) == "phone_permission_off", frame.type

    @pytest.mark.parametrize("phone", [PHONE_VIEWER, PHONE_PLAIN])
    def test_the_never_list_read_off_the_message_does_not_hold_it(self, phone: Any) -> None:
        every = frozenset(PHONE_OPT_IN.values())
        for frame in NEVER_FRAMES:
            assert check(frame, phone, bridged=False, full_trust=True) is None, frame.type
            refusal = check(frame, phone, bridged=False, grants=every)
            assert _code(refusal) == "loopback_only", frame.type

    def test_full_trust_means_nothing_for_any_other_peer(self) -> None:
        frames = [*_opt_in_frames(), *NEVER_FRAMES]
        for frame in frames:
            for peer in (PLAIN_REMOTE, MACHINE):
                with_it = check(frame, peer, bridged=False, full_trust=True)
                assert with_it is not None and with_it == check(frame, peer, bridged=False)
            for peer in (LOOPBACK_PLAIN, VIEWER, SELF_PAIRED):
                assert check(frame, peer, bridged=False, full_trust=True) == check(
                    frame, peer, bridged=False
                )

    def test_no_remote_peer_can_send_the_grant_verb(self) -> None:
        """No remote peer can send the grant message, full trust or not."""
        for full_trust in (True, False):
            frame = _msg("set_device_trust", device_id=DEVICE, full_trust=full_trust)
            assert check(frame, LOOPBACK_PLAIN, bridged=False) is None
            for peer in (PHONE_VIEWER, PHONE_PLAIN, PLAIN_REMOTE, MACHINE, SELF_PAIRED):
                every = frozenset(PHONE_OPT_IN.values()) | {"set_device_trust"}
                refusal = check(frame, peer, bridged=False, grants=every, full_trust=True)
                assert _code(refusal) == "loopback_only", peer
        assert "set_device_trust" in LOOPBACK_VERBS
        assert "set_device_trust" not in PHONE_OPT_IN

    def test_full_trust_sends_the_computers_own_verbs_but_those_that_give_access(self) -> None:
        """Configuration, the audit log, folder trust, drain...: as the window. Never a grant."""
        frames = _own_frames()
        assert set(frames) == LOOPBACK_VERBS | MACHINE_VERBS | GRANTING_VERBS
        for verb, frame in sorted(frames.items()):
            for phone in (PHONE_VIEWER, PHONE_PLAIN):
                trusted = check(frame, phone, bridged=False, full_trust=True)
                if verb in GRANTING_VERBS:
                    assert _code(trusted) == "loopback_only", verb
                    assert trusted is not None and FULL_TRUST_REFUSAL in trusted, verb
                else:
                    assert trusted is None, verb
                # An ordinary phone, every grant on: as before.
                every = frozenset(PHONE_OPT_IN.values())
                ordinary = check(frame, phone, bridged=False, grants=every)
                if verb == "start_pairing":
                    assert ordinary is None  # placed for a phone; its handler refuses it
                elif not (phone.viewer and verb in VIEWER_MACHINE_VERBS):
                    assert _code(ordinary) == "loopback_only", verb

    def test_the_verbs_that_give_access_are_exactly_these(self) -> None:
        assert {
            "set_device_trust",
            "set_phone_permission",
            "add_machine",
            "start_pairing",
        } == GRANTING_VERBS

    def test_a_turns_own_permissions_as_the_computer_for_its_own_sessions(self) -> None:
        msg = _msg(
            "user_message",
            session_id="s1",
            content="hi",
            run_permissions={"allow": [{"tool": "shell", "args": "ls *"}]},
        )
        assert check(msg, PHONE_VIEWER, bridged=False, full_trust=True) is None
        assert _code(check(msg, PHONE_VIEWER, bridged=False)) == "loopback_only"
        bridged = _msg(
            "user_message",
            session_id=BRIDGED,
            content="hi",
            run_permissions={"allow": [{"tool": "shell", "args": "ls *"}]},
        )
        assert _code(check(bridged, PHONE_VIEWER, bridged=True, full_trust=True)) == "loopback_only"


def _own_frames() -> dict[str, Any]:
    """One message per verb of the computer's own, the machine verbs and the grants."""
    fixtures = _fixtures().FIXTURES
    frames = {
        verb: fixtures[verb]
        for verb in LOOPBACK_VERBS | MACHINE_VERBS | GRANTING_VERBS
        if verb in fixtures
    }
    frames.update(
        {
            "plan_data_backup": _msg("plan_data_backup"),
            "plan_support_bundle": _msg("plan_support_bundle"),
            "save_support_bundle": _msg("save_support_bundle", plan_id="p1"),
            "continue_with_backup": _msg("continue_with_backup"),
            "get_undo_size": _msg("get_undo_size"),
            "free_up_undo": _msg("free_up_undo"),
            "restore_last_good_config": _msg("restore_last_good_config"),
            "revoke_folder_trust": _msg("revoke_folder_trust", folder="/work/project"),
            "decide_folder_trust": _msg(
                "decide_folder_trust", session_id="s1", trust=True, shown={"AGENTS.md": "a" * 64}
            ),
        }
    )
    return frames
