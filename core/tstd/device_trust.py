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

What hands out access stays the computer's for every device, full trust
included (``peer_policy.GRANTING_VERBS``): giving or removing full trust
(``set_device_trust``), phone permissions, pairing another computer and
minting a pairing code. Each is refused in the policy and again in its
handler, so a device key can never mint more trust, devices or computers.

The record is ``<data dir>/device-trust.yaml``, beside
``remote-devices.yaml``: this computer's own state, not a ``config.yaml`` key,
and never read from a workspace. Each entry keeps the ``paired_at`` of the
device record it was given to, so a device paired again (a new record)
never inherits it, and removing a device removes its entry.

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
from .phone_permissions import NewerFile, stamp, utc_now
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
    "remove paired devices and computers, and reconnect a computer",
)
# What full trust never gives: what hands out access (``peer_policy.GRANTING_VERBS``).
FULL_TRUST_KEPT: Final = (
    "Only this computer can give access: full trust, phone permissions, pairing another "
    "computer, and a pairing code for a new device."
)

NOT_PAIRED: Final = "No paired device {device_id}."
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


def save(data_dir: str | Path, records: Records) -> None:
    """Write *records* atomically, readable by this user only.

    Raises :class:`NewerFile` over a newer version's file (UPGRADE-02).
    """
    path = trust_path(data_dir)
    found = _file_version(_read_mapping(path))
    if found is not None and found > _FILE_VERSION:
        raise NewerFile(
            f"{path.name} was saved by a newer TST Desk, so full trust cannot be changed "
            "here. Update TST Desk; until then no device holds it."
        )
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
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


class DeviceTrustStore:
    """The daemon's copy of device-trust.yaml, read against the live device list.

    A write that fails leaves memory as it was, so what Settings shows is
    what the next start reads. The one exception is :meth:`forget`: the
    device is gone either way, and an entry for a device that is not
    paired reads as no full trust.
    """

    def __init__(self, data_dir: str | Path, devices: RemoteDeviceRegistry) -> None:
        self._data_dir = Path(data_dir)
        self._devices = devices
        self._records = load(self._data_dir)

    def holds(self, device_id: str | None) -> bool:
        """Whether *device_id* is a paired phone-kind device given full trust."""
        if device_id is None:
            return False
        record = self._records.get(device_id)
        if record is None or self._devices.kind_of(device_id) != "phone":
            return False
        return self._devices.paired_at_of(device_id) == record.paired_at

    def since(self, device_id: str) -> str | None:
        """When *device_id* was given full trust, while it holds it."""
        return self._records[device_id].granted_at if self.holds(device_id) else None

    def saved_by_newer(self) -> bool:
        return newer_file(self._data_dir)

    def grant(self, device_id: str) -> None:
        """Give one paired device full trust.

        ValueError for an unknown device or another computer; NewerFile or
        OSError when the file cannot be written.
        """
        kind = self._devices.kind_of(device_id)
        paired_at = self._devices.paired_at_of(device_id)
        if kind is None or paired_at is None:
            raise ValueError(NOT_PAIRED.format(device_id=device_id))
        if kind != "phone":
            raise ValueError(NOT_A_PHONE)
        # Entries for devices no longer paired are dropped while writing.
        after = {k: v for k, v in self._records.items() if self.holds(k)}
        after[device_id] = Trust(paired_at=paired_at, granted_at=stamp(utc_now()))
        save(self._data_dir, after)
        self._records = after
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

    def revoke(self, device_id: str) -> bool:
        """Take full trust away. False when the device did not hold it."""
        if device_id not in self._records:
            return False
        held = self.holds(device_id)
        after = {k: v for k, v in self._records.items() if k != device_id}
        save(self._data_dir, after)
        self._records = after
        log.warning(
            "device full trust removed",
            extra={
                "extra_fields": {
                    "device_id": device_id,
                    "device_name": self._devices.name_of(device_id),
                    "held": held,
                }
            },
        )
        return held

    def forget(self, device_id: str) -> None:
        """A device was removed: its entry goes with it. A failed write is logged."""
        if device_id not in self._records:
            return
        self._records = {k: v for k, v in self._records.items() if k != device_id}
        try:
            save(self._data_dir, self._records)
        except NewerFile:
            log.warning("device trust file is a newer version's; left as it is")
            return
        except OSError:
            log.exception("could not remove a removed device's full trust from the file")
            return
        log.info(
            "removed device's full trust cleared", extra={"extra_fields": {"device_id": device_id}}
        )

    def doctor_row(self) -> DiagnosticCheck | None:
        """A warning while any device holds full trust; no row when none does."""
        held = [
            f"{self._devices.name_of(device_id) or device_id} ({device_id}) since {t.granted_at}"
            for device_id, t in sorted(self._records.items())
            if self.holds(device_id)
        ]
        if not held:
            return None
        return DiagnosticCheck(
            name="device_full_trust",
            status="warn",
            detail="full trust (every phone permission, and the acts no phone permission "
            "opens): " + "; ".join(held),
        )
