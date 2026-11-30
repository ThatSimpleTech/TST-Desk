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

import dataclasses
import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from .managed_scan import Scan, scan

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


# Words, not digits: YAML 1.1 (here) and 1.2 (the updater) read numbers
# differently (0o1, 0b1, 1_), so neither takes one (review round 3).
_TRUE = frozenset({"on", "t", "true", "y", "yes"})
_FALSE = frozenset({"off", "f", "false", "n", "no"})


class UpdatesPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    automatic: bool | None = None

    @field_validator("automatic", mode="before")
    @classmethod
    def _automatic(cls, value: Any) -> Any:
        # The spellings the updater reads as a boolean, and no others (a
        # float such as 1.0 is refused by both): review round 2.
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in _TRUE | _FALSE:
            return value.lower() in _TRUE
        raise ValueError("must be true or false")

    # "0.5": only 0.5.x releases are offered or installed.
    channel_pin: str | None = None

    @field_validator("channel_pin")
    @classmethod
    def _pin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = value.removesuffix(".x").split(".")
        if not 1 <= len(parts) <= 2 or not all(p.isascii() and p.isdigit() for p in parts):
            raise ValueError("channel_pin is a release line such as 0.5 or 0.5.x")
        return ".".join(parts)


class PolicyFile(BaseModel):
    """The file's schema. An unknown key fails closed, like a typo."""

    model_config = ConfigDict(extra="forbid")

    lock: dict[str, Any] = Field(default_factory=dict)
    allow: AllowLists = Field(default_factory=AllowLists)
    updates: UpdatesPolicy = Field(default_factory=UpdatesPolicy)

    @field_validator("updates", mode="before")
    @classmethod
    def _null_updates(cls, value: Any) -> Any:
        # ``updates:`` with nothing under it is unset, as the updater reads it.
        return {} if value is None else value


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
    # The lines the updater reads too (managed_scan): updates and the
    # pinned network keys, read alike by both (review rounds 3 and 4).
    scan: Scan = field(default_factory=Scan)

    @property
    def updates_readable(self) -> bool:
        """Whether the updates block reads; a broken file elsewhere does not matter."""
        return not self.scan.updates_problem

    @property
    def active(self) -> bool:
        return self.state == "active"

    @property
    def broken(self) -> bool:
        return self.state == "broken"

    def leaves(self) -> dict[str, Any]:
        """Every pinned key, dotted, with its value.

        A section lock pins the keys it names, not the whole section
        (review round 5: ``network: {ca_file: x}`` cleared the proxy here
        but not in the updater). The network keys come from the line scan,
        so the daemon and the updater pin the same ones, broken file or not.
        """
        pinned: dict[str, Any] = {}
        if self.active:
            for key, value in self.lock.items():
                _flatten(key, value, pinned)
            # Network pins come from the line scan only; an empty network
            # map here pins nothing, as in the updater (review round 7).
            pinned = {
                k: v for k, v in pinned.items() if k != "network" and not k.startswith("network.")
            }
        if self.state in ("active", "broken"):
            pinned.update({f"network.{k}": v for k, v in self.scan.network.items()})
        return pinned

    def locks(self, dotted: str) -> bool:
        """Whether *dotted* (or a section holding it) is pinned."""
        return any(dotted == k or dotted.startswith(k + ".") for k in self.leaves())

    def pinned(self, dotted: str) -> tuple[bool, Any]:
        """``(True, value)`` when *dotted* is pinned, also through a section
        lock such as ``remote: {bind: ""}`` (review of TD-5419)."""
        pinned = self.leaves()
        return (True, pinned[dotted]) if dotted in pinned else (False, None)

    def mcp_refusal(self, server_id: str, command: list[str], url: str) -> str | None:
        """Why MCP server *server_id* may not run, or None.

        Matched by its full command line or its URL, never its id: the id is
        a name the person picks (review of TD-5419). Pure, so the import
        code can ask it without reaching anything.
        """
        allowed = self.effective_allow().mcp_servers
        if allowed is None:
            return None
        names = {" ".join(command)} if command else set()
        if url:
            names.add(url)
        if names & set(allowed):
            return None
        return (
            f"MCP server {server_id} is not one your organisation allows (policy file {self.path})."
        )

    def host_allowed(self, url: str) -> bool:
        """Whether *url*'s host is on ``model_hosts`` (or there is no list)."""
        from urllib.parse import urlsplit

        allowed = self.effective_allow().model_hosts
        if allowed is None:
            return True
        try:
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
        except ValueError:
            return False
        return bool(host) and host in allowed

    def effective_allow(self) -> AllowLists:
        """A broken file allows nothing; an active one its lists."""
        if self.broken:
            return AllowLists(mcp_servers=[], model_hosts=[], workspace_roots=[])
        return self.allow if self.active else AllowLists()

    def effective_updates(self) -> UpdatesPolicy:
        """Automatic updates off for a file whose shape is broken."""
        if self.state not in ("active", "broken"):
            return UpdatesPolicy()
        if self.scan.updates_problem:
            return UpdatesPolicy(automatic=False)
        return UpdatesPolicy(automatic=self.scan.automatic, channel_pin=self.scan.channel_pin)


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
        # Bytes, decoded: no newline translation, so a lone \r is not a line
        # break here either, as in the updater (review round 5).
        text = where.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        # The updater cannot read it either: automatic updates are off.
        why = f"it could not be read ({type(exc).__name__})"
        return ManagedPolicy(where, "broken", why, scan=Scan(updates_problem=why))
    return parse_policy(text, where)


class _PolicyLoader(yaml.SafeLoader):
    """SafeLoader without timestamps: ``2024-13-45`` is text, as the updater's
    YAML 1.2 reads it, not an error that stops the load (review round 3)."""


_PolicyLoader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in rules if tag != "tag:yaml.org,2002:timestamp"]
    for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _shape_problem(text: str, node: Any) -> tuple[str, int] | None:
    """A form both readers would not read alike: an explicit tag, a key that
    is not text, or an unquoted ``channel_pin``. With its line."""
    for event in yaml.parse(text, Loader=_PolicyLoader):
        # The event stream records a tag only when the file wrote one.
        if getattr(event, "tag", None) is not None:
            return "explicit YAML tags are not allowed", event.start_mark.line + 1
    stack: list[tuple[Any, tuple[str, ...]]] = [(node, ())]
    while stack:
        current, path = stack.pop()
        if isinstance(current, yaml.MappingNode):
            for key, value in current.value:
                text_key = isinstance(key, yaml.ScalarNode) and key.tag == "tag:yaml.org,2002:str"
                # Under lock and allow a key is the daemon's to judge (the
                # updater reads those keys as text); elsewhere it is shape.
                if not text_key and not (path and path[0] in ("lock", "allow")):
                    return "every key must be text", key.start_mark.line + 1
                stack.append((value, (*path, str(getattr(key, "value", "")))))
        elif isinstance(current, yaml.SequenceNode):
            stack.extend((item, path) for item in current.value)
    return None


def _parse_yaml(text: str, where: Path) -> ManagedPolicy:
    """*text* as a policy, or a broken one naming the line that failed.

    Never raises: anything the YAML reader throws (a bad tag, deep nesting)
    is a broken file, which fails closed (review round 3).
    """
    node: Any = None
    try:
        node = yaml.compose(text, Loader=_PolicyLoader)
        shape = _shape_problem(text, node) if node is not None else None
        data = None if shape else yaml.load(text, Loader=_PolicyLoader)
    except yaml.constructor.ConstructorError as exc:
        # A key that cannot be one (a list) under lock or allow: broken, but
        # updates: still reads, as the updater reads it.
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else None
        reason = str(getattr(exc, "problem", None) or "it could not be read")
        return _broken(where, reason, line)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else None
        problem = getattr(exc, "problem", None) or "it is not valid YAML"
        return ManagedPolicy(where, "broken", str(problem), line)
    except Exception as exc:  # the reader's own errors: the file fails closed
        return ManagedPolicy(where, "broken", f"it could not be read ({type(exc).__name__})")
    if shape:
        return ManagedPolicy(where, "broken", shape[0], shape[1])
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return ManagedPolicy(where, "broken", "it must be a mapping of lock, allow and updates", 1)
    try:
        parsed = PolicyFile.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = tuple(first["loc"])
        named = ".".join(str(p) for p in loc)
        return _broken(where, f"{named}: {first['msg']}", line_of(text, loc))
    problem = lock_problem(parsed.lock)
    if problem:
        key, why = problem
        return _broken(where, f"lock.{key}: {why}", line_of(text, ("lock", key)))
    return ManagedPolicy(
        where, "active", lock=dict(parsed.lock), allow=parsed.allow, updates=parsed.updates
    )


def _broken(where: Path, reason: str, line: int | None) -> ManagedPolicy:
    return ManagedPolicy(where, "broken", reason, line)


def parse_policy(text: str, where: Path) -> ManagedPolicy:
    """*text* as a policy: the YAML for the daemon, and the lines both the
    daemon and the updater act on (updates, network pins) by managed_scan."""
    lines = scan(text)
    policy = dataclasses.replace(_parse_yaml(text, where), scan=lines)
    if not policy.active:
        return policy
    # A network pin the updater would read otherwise, or not at all, makes
    # the file broken: both must use the same proxy and CA file.
    yaml_pins: dict[str, Any] = {}
    for name, value in policy.lock.items():
        _flatten(name, value, yaml_pins)
    for key in ("proxy", "ca_file"):
        pinned, value = f"network.{key}" in yaml_pins, yaml_pins.get(f"network.{key}")
        if value == "":
            value = None  # empty is none, as both read it
        read_alike = pinned == (key in lines.network) and (
            not pinned or value == lines.network[key]
        )
        if lines.network_problem or not read_alike:
            why = lines.network_problem or f"lock.network.{key} is not written as a plain line"
            return dataclasses.replace(
                policy, state="broken", reason=why, line=line_of(text, ("lock",)), lock={}
            )
    return policy


def lock_problem(lock: dict[str, Any]) -> tuple[str, str] | None:
    """The first lock that names no config key, or pins one to a bad value.

    Each path is walked through the config schema, so a key inside a named
    entry (``presets.<name>.<key>``, ``credentials.<id>.<key>``) can be
    pinned though the shipped file has no such entry. A path with no named
    entry is also judged with the whole shipped config, which runs the
    checks that span keys; one through a named entry is judged again with
    the person's own file at load (config_from_data).
    """
    from .config import ModelConfig, default_config_yaml

    shipped = yaml.safe_load(default_config_yaml())
    data = shipped if isinstance(shipped, dict) else {}
    for key, value in lock.items():
        if key in SPECIAL_LOCKS:
            if not isinstance(value, bool):
                return key, "must be true or false"
            continue
        if key == "policy":
            # The section form of policy.skip_all, as for any section.
            if not (isinstance(value, dict) and set(value) <= {"skip_all"}):
                return key, "may only hold skip_all"
            if not isinstance(value.get("skip_all", False), bool):
                return key, "skip_all must be true or false"
            continue
        # Each leaf as it will be applied (a section lock pins the keys it
        # names, review round 6); a bad leaf names the lock it came from.
        leaves: dict[str, Any] = {}
        _flatten(key, value, leaves)
        for leaf, leaf_value in leaves.items():
            parts = leaf.split(".")
            if not all(parts):
                return key, "is not a dotted config key"
            problem, through_entry = _walk_schema(ModelConfig, parts, leaf_value)
            if problem:
                return key, f"{leaf}: {problem}" if leaf != key else problem
            if through_entry:
                continue
            set_path(data, parts, leaf_value)
            try:
                ModelConfig.model_validate(data)
            except ValidationError as exc:
                return key, str(exc.errors()[0]["msg"])
    return None


def _strip(annotation: Any) -> Any:
    """*annotation* without ``Annotated`` and ``| None``."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _strip(get_args(annotation)[0])
    if origin in (Union, UnionType):
        rest = [a for a in get_args(annotation) if a is not type(None)]
        if len(rest) == 1:
            return _strip(rest[0])
    return annotation


def _walk_schema(model: Any, parts: list[str], value: Any) -> tuple[str, bool]:
    """Why *value* cannot sit at *parts* of *model* ("" when it can), and
    whether the path passes through a named entry of a mapping."""
    unknown = "is not a config.yaml key this version knows"
    node, through_entry, i = model, False, 0
    while i < len(parts):
        if not (isinstance(node, type) and issubclass(node, BaseModel)):
            return unknown, through_entry
        field = node.model_fields.get(parts[i])
        if field is None:
            return unknown, through_entry
        annotation: Any = field.annotation
        inner = _strip(annotation)
        if get_origin(inner) is dict and i + 1 < len(parts):
            through_entry = True
            annotation = get_args(inner)[1]
            i += 1  # the entry's own name
            inner = _strip(annotation)
        if i == len(parts) - 1:
            try:
                TypeAdapter(annotation).validate_python(value)
            except ValidationError as exc:
                return str(exc.errors()[0]["msg"]), through_entry
            return "", through_entry
        node, i = inner, i + 1
    return "", through_entry


def _flatten(key: str, value: Any, into: dict[str, Any]) -> None:
    """*key*'s pins as dotted leaves. Only a config section, or a map of
    named entries, is opened up; a key whose value is itself a map (an MCP
    server's ``env``) is pinned whole, as written (review round 6)."""
    if key == "policy":  # the section form of policy.skip_all
        if isinstance(value, dict):
            into.update({f"policy.{name}": inner for name, inner in value.items()})
        return
    if isinstance(value, dict) and value and _opens(key):
        for name, inner in value.items():
            _flatten(f"{key}.{name}", inner, into)
    else:
        into[key] = value


def _opens(dotted: str) -> bool:
    """Whether *dotted* is a config section or a map of named entries."""
    from .config import ModelConfig

    node: Any = ModelConfig
    parts = dotted.split(".")
    i = 0
    while i < len(parts):
        if not (isinstance(node, type) and issubclass(node, BaseModel)):
            return False
        field = node.model_fields.get(parts[i])
        if field is None:
            return False
        inner = _strip(field.annotation)
        if get_origin(inner) is dict:
            entry = _strip(get_args(inner)[1])
            entry_is_model = isinstance(entry, type) and issubclass(entry, BaseModel)
            if i + 1 >= len(parts):
                return entry_is_model  # presets: {corp: ...} names entries
            inner, i = entry, i + 1
        node, i = inner, i + 1
    return isinstance(node, type) and issubclass(node, BaseModel)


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
