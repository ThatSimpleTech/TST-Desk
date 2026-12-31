"""Which version wrote this data folder, and read-only mode when it was a newer one (UPGRADE-02).

``data_version.json`` in the data folder names the folder's format and the
version that last ran on it. A build that finds a newer format than its own
starts read-only: the person can read and copy their chats, a banner says to
update, and nothing in the folder changes until then. Log files are still
written. A missing stamp is an older folder (or a new one) and is stamped.

Every store writer calls :func:`guard_write` first; in read-only mode it
raises :class:`DataReadOnly`, which callers that run in the background
treat as "skip", and the protocol turns into a ``data_read_only`` refusal.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .logging import get_logger

log = get_logger("tstd.data_version")

#: This build's data format. Raise it when a store changes in a way an older
#: build would misread; an older build then opens the folder read-only.
#: 2: the audit log's hash chain (TD-5420, schema v9). An older build's
#: unchained inserts would break the chain for good, so it reads only.
DATA_FORMAT = 2
STAMP_NAME = "data_version.json"


@dataclass(frozen=True)
class NewerData:
    """The folder was written by a newer format than this build reads."""

    format: int
    written_by: str


#: Client messages that change nothing in the data folder, so they work in
#: read-only mode: reading, copying out, stopping and quitting.
READ_ONLY_MESSAGES = frozenset(
    {
        "hello",
        "attach",
        "detach",
        "get_setup_state",
        "get_usage",
        "export_usage",
        "get_audit_rows",
        "export_audit",
        # TD-5425: writes only its zip to the exports folder, as the exports do.
        "plan_support_bundle",
        "save_support_bundle",
        "get_charter",
        "get_code_feed",
        "get_config_editor",
        "get_hooks",
        "get_instruction_stack",
        "get_preset_roles",
        "get_session_job_source",
        "list_artifacts",
        "list_commands",
        "list_endpoint_models",
        "list_grok_extensions",
        "list_grok_sessions",
        "list_instructions",
        "list_job_runs",
        "list_job_templates",
        "list_jobs",
        "list_machines",
        "list_memory",
        "list_pins",
        "list_policy_rules",
        "list_sessions",
        "preview_mcp_import",
        "preview_restore_files",
        "show_turn_changes",
        "read_artifact_chunk",
        "search_sessions",
        "check_cu_permissions",
        "plan_data_backup",
        "continue_with_backup",
        "check_presets",
        "cancel_pairing",
        "cancel",
        "stop_turn",
        "worker_stop",
        "shutdown",
        "drain",
        "run_diagnostics",
        "open_artifact",
        "open_in_terminal",
        "design_hit_test",
        "parse_job",
        "test_model",
        "validate_api_key",
        "scan_local_servers",
        "extract_attachment",
        "transcribe",
        "read_aloud",
        "stop_read_aloud",
    }
)


class DataReadOnly(RuntimeError):
    """A write was refused: the data folder belongs to a newer version."""


_read_only: NewerData | None = None
# The newer version this folder was carried on from with a backup (TD-5399):
# its settings may still name keys this build does not know; only those keys
# (``_carried_keys``) stay tolerated, so a later typo is still an error.
_continued_from: str | None = None
_carried_keys: frozenset[str] = frozenset()


def read_only() -> NewerData | None:
    """Why this process may not change its data folder, or None."""
    return _read_only


def newer_writer() -> str | None:
    """The newer version whose data this build is reading, or None.

    Read-only mode names it; so does a folder carried on with a backup, whose
    stamp remembers which version it came from.
    """
    if _read_only is not None:
        return _read_only.written_by
    return _continued_from


def set_continued_from(version: str | None, keys: frozenset[str] = frozenset()) -> None:
    global _continued_from, _carried_keys
    _continued_from = version
    _carried_keys = keys if version is not None else frozenset()


def tolerated(key: str) -> bool:
    """Whether a strict section's unknown *key* is tolerated (TD-5399).

    In read-only mode, any; in a folder carried on with a backup, only a key
    the newer version had written when the backup was made.
    """
    if _read_only is not None:
        return True
    return _continued_from is not None and key in _carried_keys


def set_read_only(newer: NewerData | None) -> None:
    global _read_only
    _read_only = newer


def guard_write(what: str) -> None:
    """Raise :class:`DataReadOnly` when the data folder must not change."""
    if _read_only is not None:
        raise DataReadOnly(
            f"{what} was not saved: this data folder was written by TST Desk "
            f"{_read_only.written_by}. Update TST Desk to keep working."
        )


def stamped_format(data_dir: Path) -> int | None:
    """The format on the folder's stamp as found, or None (no stamp, or unreadable).

    Read before :func:`check_and_stamp`, so a start can tell it is the first
    since an upgrade (TD-5420, review round 5).
    """
    try:
        raw = json.loads((data_dir / STAMP_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = raw.get("format") if isinstance(raw, dict) else None
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def check_and_stamp(data_dir: Path, version: str) -> NewerData | None:
    """Read the stamp; a newer or unreadable one is left as it is, else stamp ours."""
    path = data_dir / STAMP_NAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = None
    except (OSError, ValueError) as exc:
        # The audit of 0.5.10 (UPGRADE-02): this was restamped as ours, which
        # wiped the one record of who wrote the folder. It is left as it is;
        # this build runs, and a later version can still read what is there.
        log.warning(
            "data_version.json unreadable; left as it is",
            extra={"extra_fields": {"error": str(exc)}},
        )
        return None
    if raw is not None and not isinstance(raw, dict):
        # Valid JSON but not a stamp this build knows: not ours to overwrite.
        log.warning("data_version.json not a stamp; left as it is")
        return None
    if isinstance(raw, dict):
        found = raw.get("format")
        by = raw.get("written_by")
        if isinstance(found, int) and not isinstance(found, bool) and found > DATA_FORMAT:
            return NewerData(found, by if isinstance(by, str) else "a newer version")
        # The audit of UPGRADE-02: the format only moves when someone bumps
        # it, so a newer app that changed a store without bumping it went
        # unnoticed. A newer app version on the stamp is newer data too.
        if isinstance(by, str) and is_newer_version(by, version):
            return NewerData(found if isinstance(found, int) else DATA_FORMAT, by)
        carried = raw.get("continued_from")
        # A build as new as the one the folder came from no longer needs it.
        kept = carried if isinstance(carried, str) and is_newer_version(carried, version) else None
        raw_keys = raw.get("carried_keys")
        keys = (
            frozenset(k for k in raw_keys if isinstance(k, str))
            if kept is not None and isinstance(raw_keys, list)
            else frozenset()
        )
        set_continued_from(kept, keys)
        if raw.get("format") == DATA_FORMAT and raw.get("written_by") == version:
            if carried == kept:
                return None
            _write_stamp(path, version, kept, keys)
            return None
        _write_stamp(path, version, kept, keys)
        return None
    set_continued_from(None)
    _write_stamp(path, version)
    return None


_VERSION_PART = re.compile(r"^v?(\d+(?:\.\d+)*)")


def _version_key(text: str) -> tuple[int, ...] | None:
    """``0.5.10`` -> (0, 5, 10); a build suffix (``+6``, ``-dev``) is ignored."""
    match = _VERSION_PART.match(text.strip())
    if match is None:
        return None
    parts = [int(p) for p in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer_version(stamped: str, ours: str) -> bool:
    """True when *stamped* is a later release than *ours*. Unparseable is never newer."""
    theirs, mine = _version_key(stamped), _version_key(ours)
    return theirs is not None and mine is not None and theirs > mine


def _write_stamp(
    path: Path,
    version: str,
    continued_from: str | None = None,
    carried_keys: frozenset[str] = frozenset(),
) -> None:
    stamp: dict[str, object] = {"format": DATA_FORMAT, "written_by": version}
    if continued_from is not None:
        stamp["continued_from"] = continued_from
        if carried_keys:
            stamp["carried_keys"] = sorted(carried_keys)
    text = json.dumps(stamp) + "\n"
    tmp = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".data_version.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except OSError as exc:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        log.warning("could not stamp the data folder", extra={"extra_fields": {"error": str(exc)}})
