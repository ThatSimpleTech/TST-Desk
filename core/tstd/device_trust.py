"""Full trust for a paired device, given at the computer (TD-5441).

The owner, of one paired device that he alone uses: "Since this is for my
account only, for this I should have full and complete access", and of the
acts no phone permission opens (owner decision #5, TD-5301): "Everything,
those 4 included".

A device with full trust is treated like this computer's own window: it
needs no phone permission, the acts ``phone_never`` keeps from every other
phone (releasing the computer-use stop, ``shutdown``, sending a saved key
to another server, changing the mail server without the password) are open
to it, and so are the computer's own verbs (Configuration, the audit log,
folder trust, drain and the rest of ``peer_policy.LOOPBACK_VERBS``). Each
device is given it on its own; any number may hold it. Every other device
is as before, and another computer (``kind: machine``) never holds it.

The four messages that give access are refused from every device, full
trust included (``peer_policy.GRANTING_VERBS``): giving or removing full
trust (``set_device_trust``), phone permissions, pairing another computer
and minting a pairing code, in the policy and again in their handlers. That
is not a wall: a device with full trust can run anything on this computer
(an MCP server, a hook, a shell command the agent runs), and such a program
can read ``port.json`` and do what the window does, giving access included.
So full trust is for a device you would hand this computer to.

The record is ``<data dir>/device-trust.yaml``, beside
``remote-devices.yaml``: this computer's own state, not a ``config.yaml`` key,
and never read from a workspace. Each entry keeps the ``paired_at`` of the
device record it was given to, so a device paired again (a new record)
never inherits it, and removing a device removes its entry. The daemon
reads the file again whenever its size or modification time changes, so
deleting it or setting an entry false by hand takes effect on the next
message.

Everything here fails closed. An absent, unreadable or malformed file, a
newer version's file, an entry that is not exactly ``full_trust: true``, an
unknown device, another computer, and a ``paired_at`` that does not match
the device's all read as no full trust.
"""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from .data_version import read_only
from .logging import get_logger
from .phone_permissions import NewerFile, keep_if_damaged, stamp, utc_now
from .protocol import DiagnosticCheck
from .remote_devices import RemoteDeviceRegistry

FILE_NAME: Final = "device-trust.yaml"
_FILE_VERSION: Final = 1
_ID_RE: Final = re.compile(r"^dev_[0-9a-f]{12}$")

# What full trust lets a device do, as ``tst devices trust`` says it: each
# phone permission (``phone_permissions.CAPABILITIES``), the four acts no
# phone permission opens, then the computer's own verbs
# (``peer_policy.LOOPBACK_VERBS`` and the machine verbs) but those that give
# access. The window's dialog says the same.
FULL_TRUST_LINES: Final[tuple[str, ...]] = (
    "add, change and remove MCP servers: programs this computer runs as you, "
    "outside the approval system",
    "turn approval prompts off for every session",
    "add models and API keys, and choose the server a key is sent to",
    "turn computer use on, give it control of the screen, and hide its glow and cursor",
    "start autonomous runs, run a scheduled job now, and create or change scheduled jobs",
    "release a computer-use Stop, even one pressed at this computer",
    "shut TST Desk down on this computer; nothing on the device can start it again",
    "send an API key already saved here to another server",
    "change the mail server without typing the mail password; the saved one goes there",
    "change any setting in Settings > Configuration, or put config.yaml's last working copy back",
    "read and export the audit log",
    "trust a project folder's own instructions after being shown them in full, "
    "or stop trusting one",
    "accept or edit the agent's proposed changes to instruction files",
    "hold every turn for a restart (drain), remove a model, look for model servers on this "
    "computer, and decide what happens to a newer version's data",
    "set a turn's own allow and deny rules, as `tst run` does",
    "trust a project's own .tst/config.yaml, which can loosen the agent's limits and run "
    "its worktree setup command",
    "remove paired devices and computers, reconnect a computer, and cancel a pairing code",
)
# What the four granting messages being refused does and does not mean.
FULL_TRUST_KEPT: Final = (
    "The four messages that give access (full trust, phone permissions, pairing another "
    "computer, a pairing code for a new device) are refused from every device. But a "
    "device with full trust can run anything on this computer, so it can do whatever "
    "the window can, giving access included. Give it only to a device you would hand "
    "this computer to."
)
READ_ONLY_GRANT: Final = (
    "This data folder was last used by a newer TST Desk, so this version changes nothing "
    "in it and cannot give full trust. Run the newer version to give it."
)
READ_ONLY_REVOKE: Final = (
    "{name} no longer has full trust, until TST Desk restarts. This data folder was last "
    "used by a newer TST Desk, so the change is not saved: run the newer version and take "
    "it away there to make it last."
)

NOT_PAIRED: Final = "No paired device {device_id}."


class ReadOnlyFolder(ValueError):
    """UPGRADE-02: a newer version's data folder, which this version never writes."""


NOT_A_PHONE: Final = (
    "Full trust is for a phone or other device you use. Another computer cannot be given it."
)

log = get_logger("tstd.device_trust")


@dataclass(frozen=True)
class Trust:
    """One device's full trust. No trust is the absence of an entry."""

    #: The device record's ``paired_at`` when it was given: a device paired
    #: again is a new record and never matches.
    paired_at: str
    granted_at: str


Records = dict[str, Trust]


def trust_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / FILE_NAME


def _read_mapping(path: Path) -> dict[str, Any]:
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _file_version(data: dict[str, Any]) -> int | None:
    found = data.get("version")
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def newer_file(data_dir: str | Path) -> bool:
    """True when device-trust.yaml is a newer version's: no device holds full trust here."""
    found = _file_version(_read_mapping(trust_path(data_dir)))
    return found is not None and found > _FILE_VERSION


def load(data_dir: str | Path) -> Records:
    """The entries on file. Anything that is not plainly full trust is left out."""
    data = _read_mapping(trust_path(data_dir))
    if _file_version(data) != _FILE_VERSION:
        if newer_file(data_dir):
            log.warning("device trust was saved by a newer version; no device holds it here")
        return {}
    raw = data.get("devices")
    if not isinstance(raw, dict):
        return {}
    records: Records = {}
    for device_id, entry in raw.items():
        if not isinstance(device_id, str) or not _ID_RE.match(device_id):
            continue
        if not isinstance(entry, dict) or entry.get("full_trust") is not True:
            continue
        paired_at, granted_at = entry.get("paired_at"), entry.get("granted_at")
        if not isinstance(paired_at, str) or not paired_at:
            continue
        records[device_id] = Trust(
            paired_at=paired_at, granted_at=granted_at if isinstance(granted_at, str) else ""
        )
    return records


def save(data_dir: str | Path, records: Records) -> bool:
    """Write *records* atomically, readable by this user only.

    Raises :class:`NewerFile` over a newer version's file (UPGRADE-02).
    False, with nothing written, in a newer version's data folder.
    """
    path = trust_path(data_dir)
    found = _file_version(_read_mapping(path))
    if found is not None and found > _FILE_VERSION:
        raise NewerFile(
            f"{path.name} was saved by a newer TST Desk, so full trust cannot be changed "
            "here. Update TST Desk; until then no device holds it."
        )
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return False
    keep_if_damaged(path, "devices")
    devices = {
        device_id: {"full_trust": True, "paired_at": t.paired_at, "granted_at": t.granted_at}
        for device_id, t in sorted(records.items())
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(
                {"version": _FILE_VERSION, "devices": devices},
                f,
                sort_keys=False,
                allow_unicode=True,
            )
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return True


def _signature(path: Path) -> tuple[int, int, int, int] | None:
    """The file's inode, change time, modification time and size, or None.

    The change time and inode catch a replacement that keeps the old size and
    modification time (``cp -p``, ``rsync -a``, a utime): those cannot be set
    back by hand.
    """
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_ino, found.st_ctime_ns, found.st_mtime_ns, found.st_size


class DeviceTrustStore:
    """The daemon's copy of device-trust.yaml, read against the live device list.

    The file is read again whenever its inode, change time, modification
    time or size changes (one stat per check), so a hand edit or a deletion
    applies to the next message. A write that fails leaves memory as it was, so what Settings
    shows is what the next start reads. The exceptions: :meth:`forget` (the
    device is gone either way, and an entry for a device that is not paired
    reads as no full trust) and a revoke in a newer version's read-only
    folder, which applies until the next start.
    """

    def __init__(self, data_dir: str | Path, devices: RemoteDeviceRegistry) -> None:
        self._data_dir = Path(data_dir)
        self._path = trust_path(self._data_dir)
        self._devices = devices
        self._seen: tuple[int, int, int, int] | None = None
        self._records: Records = {}
        #: Revoked in a newer version's read-only folder: not saved, so a re-read
        #: of the file would bring the entry back. Memory wins until restart.
        self._unsaved_revokes: set[str] = set()
        keep_if_damaged(self._path, "devices")
        self._refresh()

    def _refresh(self) -> None:
        seen = _signature(self._path)
        if seen == self._seen:
            return
        self._seen = seen
        self._records = {
            k: v for k, v in load(self._data_dir).items() if k not in self._unsaved_revokes
        }

    def _saved(self, after: Records) -> bool:
        """Write *after*; memory follows only a write that happened or a read-only folder."""
        saved = save(self._data_dir, after)
        self._records = after
        if saved:
            self._seen = _signature(self._path)
        return saved

    def holds(self, device_id: str | None) -> bool:
        """Whether *device_id* is a paired device (phone or machine) given full trust."""
        if device_id is None:
            return False
        self._refresh()
        record = self._records.get(device_id)
        if record is None or self._devices.kind_of(device_id) not in ("phone", "machine"):
            return False
        return self._devices.paired_at_of(device_id) == record.paired_at

    def since(self, device_id: str) -> str | None:
        """When *device_id* was given full trust, while it holds it."""
        return self._records[device_id].granted_at if self.holds(device_id) else None

    def saved_by_newer(self) -> bool:
        return newer_file(self._data_dir)

    def grant(self, device_id: str) -> None:
        """Give one paired device full trust.

        ValueError for an unknown device or another computer; ReadOnlyFolder
        in a newer version's data folder; NewerFile or OSError when the file
        cannot be written.
        """
        kind = self._devices.kind_of(device_id)
        paired_at = self._devices.paired_at_of(device_id)
        if kind is None or paired_at is None:
            raise ValueError(NOT_PAIRED.format(device_id=device_id))
        if kind not in ("phone", "machine"):
            raise ValueError(NOT_A_PHONE)
        if read_only() is not None:
            raise ReadOnlyFolder(READ_ONLY_GRANT)
        self._refresh()
        # Entries for devices no longer paired are dropped while writing.
        after = {k: v for k, v in self._records.items() if self.holds(k)}
        after[device_id] = Trust(paired_at=paired_at, granted_at=stamp(utc_now()))
        self._saved(after)
        log.warning(
            "device given full trust",
            extra={
                "extra_fields": {
                    "device_id": device_id,
                    "device_name": self._devices.name_of(device_id),
                    "granted_at": after[device_id].granted_at,
                }
            },
        )

    def revoke(self, device_id: str) -> tuple[bool, bool]:
        """Take full trust away: ``(held it, saved)``.

        Not saved only in a newer version's read-only folder: memory drops it
        at once and the file keeps it, so it is back at the next start.
        """
        self._refresh()
        if device_id not in self._records:
            return False, True
        held = self.holds(device_id)
        saved = self._saved({k: v for k, v in self._records.items() if k != device_id})
        if not saved:
            self._unsaved_revokes.add(device_id)
        log.warning(
            "device full trust removed" if saved else "device full trust removed until restart",
            extra={
                "extra_fields": {
                    "device_id": device_id,
                    "device_name": self._devices.name_of(device_id),
                    "held": held,
                    "saved": saved,
                }
            },
        )
        return held, saved

    def forget(self, device_id: str) -> None:
        """A device was removed: its entry goes with it. A failed write is logged."""
        self._refresh()
        if device_id not in self._records:
            return
        after = {k: v for k, v in self._records.items() if k != device_id}
        try:
            saved = self._saved(after)
        except NewerFile:
            log.warning("device trust file is a newer version's; left as it is")
            self._records = after
            return
        except OSError:
            log.exception("could not remove a removed device's full trust from the file")
            self._records = after
            return
        log.info(
            "removed device's full trust cleared"
            if saved
            else "removed device's full trust cleared until restart (a newer version's folder)",
            extra={"extra_fields": {"device_id": device_id}},
        )

    def doctor_row(self, *, named: bool) -> DiagnosticCheck | None:
        """A warning while any device holds full trust; no row when none does.

        *named* lists each device by name and id, for the computer's window
        or a device with full trust. Anyone else gets no row: like
        ``setup_state``, which leaves the device list out for a remote peer.
        """
        self._refresh()
        held = [
            f"{self._devices.name_of(device_id) or device_id} ({device_id}) since {t.granted_at}"
            for device_id, t in sorted(self._records.items())
            if self.holds(device_id)
        ]
        if not held or not named:
            return None
        return DiagnosticCheck(
            name="device_full_trust",
            status="warn",
            detail="treated like this computer's window, and can run anything on it: "
            + "; ".join(held),
        )
