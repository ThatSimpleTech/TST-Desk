"""The single actuation guard: a kill-switch checked before every input event.

Since v1 is whole-desktop and autonomous (no per-action approval), this is the
safety net. Actuation is refused if any of these hold:

* config ``actuation.enabled`` is false (the file is re-read on every call,
  and one that cannot be read counts as false),
* the env var ``TST_CU_MCP_STOP`` is truthy, or
* a stop-file exists (``$TST_CU_MCP_STOP_FILE`` or ``~/.tst-cu-mcp/STOP``).

Every public actuation function calls :func:`ensure_actuation_allowed` first, so
dropping the stop-file (or ``touch``-ing it) halts input immediately.

The stop-file may hold one line saying why it exists. Takeover writes
:data:`PAUSED_REASON` or :data:`STOPPED_REASON` there, and the refusal then
tells the model the person did it. Any other content reads as a plain stop.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from pathlib import Path

from tst_cu_mcp.config import Config

STOP_ENV = "TST_CU_MCP_STOP"
STOP_FILE_ENV = "TST_CU_MCP_STOP_FILE"
DEFAULT_STOP_FILE = Path.home() / ".tst-cu-mcp" / "STOP"
_TRUTHY = {"1", "true", "yes", "on"}


#: Stop-file reasons written by takeover (the person's own input).
PAUSED_REASON = "paused: the person used the mouse or keyboard"
STOPPED_REASON = "stopped: the person pressed Escape twice"

_RESUME = "It resumes when they press Resume in TST Desk."
_END = "End the desktop task and tell them what you were doing."
#: What the model reads for each reason: before an action, and when one is cut short.
_MESSAGES = {
    PAUSED_REASON: (
        f"Paused by the person: they used the mouse or keyboard. Nothing was done. {_RESUME}",
        "Paused by the person: they used the mouse or keyboard while this action ran, "
        f"so it stopped partway. {_RESUME}",
    ),
    STOPPED_REASON: (
        f"Stopped by the person (Escape twice). {_END}",
        "Stopped by the person (Escape twice) while this action ran, "
        f"so it stopped partway. {_END}",
    ),
}


class KillSwitchEngaged(RuntimeError):
    """Raised when actuation is blocked by the kill-switch or config."""


_config: Config | None = None
# The policy file as last read: its (mtime, size, inode) and what it said.
_file_cache: tuple[tuple[int, ...] | None, Config] | None = None
# What a damaged file means: nothing may act or look (CU-01 fails closed).
_DAMAGED = Config(actuation_enabled=False)


def set_config(config: Config | None) -> None:
    """Pin a config in place of the file (tests and embedders); None unpins."""
    global _config
    _config = config


def active_config() -> Config:
    """The pinned config, else the policy file as it is now (CU-01).

    Read on every call, like the stop-file: a server or in-process driver
    that started before Settings turned computer use Off sees it on its
    next action. A stat decides whether the file changed, so the common
    case parses nothing. A file that cannot be read or parsed reads as Off.
    """
    if _config is not None:
        return _config
    return _policy_file_config()


def _policy_file_config() -> Config:
    global _file_cache
    from tst_cu_mcp.config import load_config, policy_path

    path = policy_path()
    try:
        stat = path.stat()
        # ctime too: an inode number freed by the replace can be reused.
        key: tuple[int, ...] | None = (
            stat.st_mtime_ns,
            stat.st_ctime_ns,
            stat.st_size,
            stat.st_ino,
        )
    except FileNotFoundError:
        key = None
    except OSError:
        return _DAMAGED
    if _file_cache is not None and _file_cache[0] == key:
        return _file_cache[1]
    try:
        config = load_config(path) if key is not None else Config()
    except Exception:
        # A half-written or hand-broken file: never guess a safety setting.
        config = _DAMAGED
    _file_cache = (key, config)
    return config


def stop_file_path(config: Config | None = None) -> Path:
    cfg = config if config is not None else active_config()
    if cfg.stop_file:
        return Path(cfg.stop_file)
    override = os.environ.get(STOP_FILE_ENV)
    return Path(override) if override else DEFAULT_STOP_FILE


def _env_stop_engaged() -> bool:
    return os.environ.get(STOP_ENV, "").strip().lower() in _TRUTHY


def killswitch_engaged() -> bool:
    """True if actuation is currently blocked for any reason."""
    if not active_config().actuation_enabled:
        return True
    if _env_stop_engaged():
        return True
    return stop_file_path().exists()


def notify_blocked() -> None:
    """Tell the real-display overlay an actuation was refused.

    Best-effort by contract: signaling must never turn a refusal into a
    crash, so any overlay trouble is swallowed here.
    """
    try:
        from tst_cu_mcp.overlay import get_overlay

        get_overlay().notify_blocked()
    except Exception:
        pass


def ensure_actuation_allowed() -> None:
    """Raise :class:`KillSwitchEngaged` if actuation is currently blocked."""
    cfg = active_config()
    if not cfg.actuation_enabled:
        notify_blocked()
        raise KillSwitchEngaged("actuation is disabled in config (actuation.enabled = false)")
    if _env_stop_engaged():
        notify_blocked()
        raise KillSwitchEngaged(
            f"actuation halted by kill-switch env {STOP_ENV}; unset it to resume"
        )
    path = stop_file_path(cfg)
    if path.exists():
        notify_blocked()
        raise KillSwitchEngaged(
            person_message(stop_reason(path))
            or f"actuation halted by kill-switch stop-file {path}; delete it to resume"
        )


def stop_reason(path: Path | None = None) -> str | None:
    """The stop-file's first line, or None when it is absent, empty or unreadable."""
    target = path if path is not None else stop_file_path()
    try:
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            line = handle.readline(200).strip()
    except OSError:
        return None
    return line or None


def person_message(reason: str | None, *, partway: bool = False) -> str | None:
    """The model-facing text for a takeover reason; None for any other content.

    Only the known reasons map: the file can be written by anyone, so its
    text never reaches the model as-is.
    """
    messages = _MESSAGES.get(reason or "")
    if messages is None:
        return None
    return messages[1] if partway else messages[0]


def engage_stop(reason: str, *, replace: bool = False) -> Path:
    """Create the stop-file holding *reason*.

    An existing stop-file is kept as it is unless *replace* is set, so a
    pause never overwrites a Stop. With *replace* the new file is swapped in
    whole, so the file never disappears in between.
    """
    path = stop_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = f"{reason}\n"
    if replace:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".STOP.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(line)
            Path(tmp).replace(path)
        except Exception:
            with suppress(OSError):
                Path(tmp).unlink()
            raise
        return path
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return path
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(line)
    return path


def ensure_capture_allowed() -> None:
    """Refuse a screenshot while computer use is Off in Settings (CU-01).

    Only the switch: the stop-file and env halt the hands, not the eyes.
    """
    if not active_config().actuation_enabled:
        raise KillSwitchEngaged(
            "computer use is turned off in Settings (actuation.enabled = false); "
            "nothing was captured"
        )
