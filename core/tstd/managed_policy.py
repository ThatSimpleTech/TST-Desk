"""A machine-level policy file an organisation deploys (TD-5419, SETREST-36).

One ``policy.yaml`` per computer, in a folder only an administrator can
write: ``/etc/tst-desk/`` on Linux, ``/Library/Application Support/TST
Desk/`` on macOS, ``%ProgramData%\\TST Desk\\`` on Windows. MDM, Intune,
Jamf and GPO can all deploy a file, so one format serves every OS.

It is read only when root, SYSTEM or the Administrators group owns it and
this user cannot change it (the manager's rule): a "managed" file the user
can edit manages nothing. Otherwise it is ignored, and Doctor says why. A
file that is read but does not parse fails closed: TST Desk runs at its
most restrictive, and the window says which file and line failed.

What it can set:

- ``lock:`` config keys pinned to a value (``sandbox.default: require``),
  plus ``policy.skip_all``, which lives outside config.yaml.
- ``allow:`` lists of MCP servers, model hosts and workspace folders.
  A list that is left out restricts nothing; an empty list allows nothing.
- ``updates:`` automatic updates on or off, and a release line to stay on.

It stops changes made through TST Desk. It is not a sandbox against a
person who can run other software as themselves.
"""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

POLICY_NAME = "policy.yaml"

#: Lock keys that are not config.yaml keys. ``policy.skip_all`` is the
#: data-folder switch "Skip all approvals" (policy.py).
SPECIAL_LOCKS = frozenset({"policy.skip_all"})

State = Literal["none", "active", "ignored", "broken"]


def expand_home(path: str) -> str:
    """A leading ``~`` as the home folder; ``~name`` stays as written."""
    if path == "~" or path.startswith(("~/", "~\\")):
        return str(Path.home()) + path[1:]
    return path


def machine_policy_path() -> Path:
    """Where this OS keeps the policy file. Tests point this elsewhere."""
    if sys.platform == "win32":
        from .managed_policy_windows import program_data

        return program_data() / "TST Desk" / POLICY_NAME
    if sys.platform == "darwin":
        return Path("/Library/Application Support/TST Desk") / POLICY_NAME
    return Path("/etc/tst-desk") / POLICY_NAME


def _host_name(host: str) -> str:
    if not host.strip() or "/" in host or " " in host:
        raise ValueError(f"{host!r} is not a host name (no scheme, path or spaces)")
    return host.strip().lower().rstrip(".")


HostName = Annotated[str, AfterValidator(_host_name)]


class AllowLists(BaseModel):
    """What may be used. ``None``: not restricted; ``[]``: nothing."""

    model_config = ConfigDict(extra="forbid")

    mcp_servers: list[str] | None = None
    # Checked one by one, so a bad entry names its own line.
    model_hosts: list[HostName] | None = None
    workspace_roots: list[str] | None = None


class UpdatesPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    automatic: bool | None = None
    # "0.5": only 0.5.x releases are offered or installed.
    channel_pin: str | None = None

    @field_validator("channel_pin")
    @classmethod
    def _pin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = value.removesuffix(".x").split(".")
        if not 1 <= len(parts) <= 2 or not all(p.isdigit() for p in parts):
            raise ValueError("channel_pin is a release line such as 0.5 or 0.5.x")
        return ".".join(parts)


class PolicyFile(BaseModel):
    """The file's schema. An unknown key fails closed, like a typo."""

    model_config = ConfigDict(extra="forbid")

    lock: dict[str, Any] = Field(default_factory=dict)
    allow: AllowLists = Field(default_factory=AllowLists)
    updates: UpdatesPolicy = Field(default_factory=UpdatesPolicy)


@dataclass(frozen=True)
class ManagedPolicy:
    """The machine policy as this daemon read it."""

    path: Path
    state: State
    # Why it was ignored or could not be read; "" otherwise.
    reason: str = ""
    # The 1-based line a broken file failed at, when known.
    line: int | None = None
    lock: dict[str, Any] = field(default_factory=dict)
    allow: AllowLists = field(default_factory=AllowLists)
    updates: UpdatesPolicy = field(default_factory=UpdatesPolicy)
    # A broken file whose ``updates:`` section still reads: the updater
    # judges only the file's shape and that section, so both readers agree
    # on updates (DECISIONS, TD-5419).
    updates_readable: bool = False

    @property
    def active(self) -> bool:
        return self.state == "active"

    @property
    def broken(self) -> bool:
        return self.state == "broken"

    def locks(self, dotted: str) -> bool:
        """Whether *dotted* (or a section holding it) is pinned."""
        return any(dotted == k or dotted.startswith(k + ".") for k in self.lock)

    def effective_allow(self) -> AllowLists:
        """A broken file allows nothing; an active one its lists."""
        if self.broken:
            return AllowLists(mcp_servers=[], model_hosts=[], workspace_roots=[])
        return self.allow if self.active else AllowLists()

    def effective_updates(self) -> UpdatesPolicy:
        """Automatic updates off for a file whose shape is broken."""
        if self.broken:
            return self.updates if self.updates_readable else UpdatesPolicy(automatic=False)
        return self.updates if self.active else UpdatesPolicy()


#: No policy file: nothing is pinned or restricted.
NO_POLICY = ManagedPolicy(Path(), "none")


def read_policy(path: Path | None = None) -> ManagedPolicy:
    """Read the machine policy. Never raises: every outcome is a state."""
    where = path or machine_policy_path()
    try:
        exists = where.exists() or where.is_symlink()
    except OSError as exc:
        return ManagedPolicy(where, "ignored", f"it could not be checked ({type(exc).__name__})")
    if not exists:
        return ManagedPolicy(where, "none")
    reason = untrusted_reason(where)
    if reason:
        return ManagedPolicy(where, "ignored", reason)
    try:
        text = where.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return ManagedPolicy(where, "broken", f"it could not be read ({type(exc).__name__})")
    return parse_policy(text, where)


def parse_policy(text: str, where: Path) -> ManagedPolicy:
    """*text* as a policy, or a broken one naming the line that failed."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else None
        problem = getattr(exc, "problem", None) or "it is not valid YAML"
        return ManagedPolicy(where, "broken", str(problem), line)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return ManagedPolicy(where, "broken", "it must be a mapping of lock, allow and updates", 1)
    updates = readable_updates(data)
    try:
        parsed = PolicyFile.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = tuple(first["loc"])
        named = ".".join(str(p) for p in loc)
        return _broken(where, f"{named}: {first['msg']}", line_of(text, loc), updates)
    problem = lock_problem(parsed.lock)
    if problem:
        key, why = problem
        return _broken(where, f"lock.{key}: {why}", line_of(text, ("lock", key)), updates)
    return ManagedPolicy(
        where, "active", lock=dict(parsed.lock), allow=parsed.allow, updates=parsed.updates
    )


def _broken(
    where: Path, reason: str, line: int | None, updates: UpdatesPolicy | None
) -> ManagedPolicy:
    return ManagedPolicy(
        where,
        "broken",
        reason,
        line,
        updates=updates or UpdatesPolicy(),
        updates_readable=updates is not None,
    )


def readable_updates(data: dict[str, Any]) -> UpdatesPolicy | None:
    """The ``updates:`` section when the file's shape holds, as the updater reads it."""
    if not set(data) <= {"lock", "allow", "updates"}:
        return None
    if not isinstance(data.get("lock", {}), dict) or not isinstance(data.get("allow", {}), dict):
        return None
    try:
        return UpdatesPolicy.model_validate(data.get("updates") or {})
    except ValidationError:
        return None


def lock_problem(lock: dict[str, Any]) -> tuple[str, str] | None:
    """The first lock that names no config key, or pins one to a bad value."""
    from .config import ModelConfig, default_config_yaml

    shipped = yaml.safe_load(default_config_yaml())
    data = shipped if isinstance(shipped, dict) else {}
    for key, value in lock.items():
        if key in SPECIAL_LOCKS:
            if not isinstance(value, bool):
                return key, "must be true or false"
            continue
        parts = key.split(".")
        if not all(parts):
            return key, "is not a dotted config key"
        set_path(data, parts, value)
        try:
            ModelConfig.model_validate(data)
        except ValidationError as exc:
            why = exc.errors()[0]["msg"]
            return key, f"{why} (is it a config.yaml key this version knows?)"
    return None


def set_path(data: dict[str, Any], parts: list[str], value: Any) -> None:
    """Set ``data[a][b]...`` to *value*, making maps on the way."""
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def line_of(text: str, loc: tuple[Any, ...]) -> int | None:
    """The 1-based line of the YAML key at *loc*, or of its nearest parent."""
    try:
        node: Any = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return None
    line: int | None = None
    for part in loc:
        if isinstance(node, yaml.MappingNode):
            match = next((v for k, v in node.value if k.value == str(part)), None)
            key = next((k for k, v in node.value if k.value == str(part)), None)
            if match is None or key is None:
                break
            line, node = key.start_mark.line + 1, match
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int):
            if part >= len(node.value):
                break
            node = node.value[part]
            line = node.start_mark.line + 1
        else:
            break
    return line


def untrusted_reason(path: Path) -> str:
    """Why *path* is not a policy only an administrator controls; "" when it is."""
    if sys.platform == "win32":
        from .managed_policy_windows import untrusted_reason as windows_reason

        return windows_reason(path)
    return posix_untrusted_reason(path)


def posix_untrusted_reason(path: Path) -> str:
    try:
        link = path.lstat()
        info = path.stat()
    except OSError as exc:
        return f"it could not be checked ({type(exc).__name__})"
    return judge_posix(
        link_owner=link.st_uid if stat.S_ISLNK(link.st_mode) else None,
        regular=stat.S_ISREG(info.st_mode),
        owner=info.st_uid,
        mode=info.st_mode,
        writable=os.access(path, os.W_OK),
    )


def judge_posix(
    *, link_owner: int | None, regular: bool, owner: int, mode: int, writable: bool
) -> str:
    """The POSIX rule on what ``stat`` said: root's, and nobody else can write it."""
    if link_owner is not None and link_owner != 0:
        return f"it is a link owned by user {link_owner}, not root"
    if not regular:
        return "it is not a regular file"
    if owner != 0:
        return f"it is owned by user {owner}, not root"
    if mode & (stat.S_IWGRP | stat.S_IWOTH):
        return "users other than root can change it"
    if writable:
        return "this user can change it"
    return ""
