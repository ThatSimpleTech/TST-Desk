"""Bubblewrap sandbox for interactive shell commands (TD-5138).

Autonomy runs sit in a rootless container (``autonomy/sandbox.py``); an
interactive command used to run straight on the host. With ``sandbox:
enabled`` in ``.tst/config.yaml`` the shell tool runs each command under
``bwrap`` on Linux instead:

- the root is bound read-only, the workspace read-write and ``/tmp`` is a
  fresh private tmpfs, so writes land only in the workspace and temp;
- the steering files, ``.tst/`` and the whole ``.git`` are bound back
  read-only, so a command cannot edit policy, trust its own config or plant
  a hook or ``core.fsmonitor`` that later runs outside the sandbox. A bound
  path is a mount point, so it cannot be renamed away either; a guarded name
  that is missing or a symlink is checked after the run and anything the
  command put there is moved aside (``guard_snapshot`` / ``guard_restore``);
- every namespace is unshared (no TCP/IP, no abstract sockets), and a
  seccomp filter refuses ``socket(AF_UNIX)`` and io_uring, so a command
  cannot reach a host daemon through a socket file either (docker.sock,
  tailscaled, the system bus). ``socketpair`` still works;
- ``~/.ssh``, ``~/.aws``, the keyrings, TST Desk's own data dir and the
  user's runtime dir (D-Bus, where the Secret Service keychain answers,
  and the ssh and gpg agents) are covered by an empty mode-000 tmpfs.

``sandbox.auto_allow`` lets a command that would otherwise ask run without
asking, because it runs inside the walls. A command matching
``sandbox.exclude`` runs outside, on the host, through the normal gate.
The dispatcher promotes only a class default ``ask`` (never a rule's own
``ask``, never Class C), and the shell tool refuses a promoted command it
could not sandbox, so an auto-run never reaches the host.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import platform
import shlex
import struct
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .host_shell import host_shell
from .logging import user_data_dir
from .policy_shell import split_command
from .sandbox import BackendStatus, Enforcement, current_status
from .sandbox.git_walls import git_walls, taken_in

if TYPE_CHECKING:
    from .autonomy.classifier import DecisionClass
    from .config import SandboxDefaults
    from .policy import PolicyDecision

# Paths under the home directory a sandboxed command must not read:
# keys, cloud and registry credentials, keyrings and password stores.
DEFAULT_HIDDEN_HOME: tuple[str, ...] = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".local/share/keyrings",
    ".password-store",
    ".netrc",
    ".git-credentials",
    ".config/gh",
    ".config/gcloud",
    ".azure",
    ".docker",
    ".kube",
    ".config/tst-secrets",
    ".config/git/credentials",
    ".config/containers/auth.json",
    ".pypirc",
    ".cargo/credentials",
    ".cargo/credentials.toml",
    ".gem/credentials",
    ".local/share/gem/credentials",
)
# Workspace paths bound back read-only: steering files (prime directive 4),
# TST Desk's own workspace config and state, and the whole git dir. Binding
# only .git/config and .git/hooks was not enough: the .git around them stayed
# writable, so a command could rename it away and write a fresh config with
# core.fsmonitor that the host's next ``git status`` runs (review of #63).
GUARDED_NAMES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    ".tst",
    ".git",
)
# Variables that point at a socket the sandbox hides; leaving them set only
# makes tools wait on a socket that is not there.
_UNSET_ENV: tuple[str, ...] = (
    "DBUS_SESSION_BUS_ADDRESS",
    "SSH_AUTH_SOCK",
    "GPG_AGENT_INFO",
    "XDG_RUNTIME_DIR",
)
MAX_EXCLUDES = 100
MAX_HIDDEN = 100

_WALLS = (
    "it can write to the project and its own /tmp, but not to steering files or git's "
    "settings and hooks; "
)
_NO_WEBSITES = "no network"
_WEBSITES = "network only to the listed websites"
AUTO_REASON = "runs in the closed-off space (sandbox.auto_allow)"


class SandboxSection(BaseModel):
    """The ``sandbox:`` section of ``.tst/config.yaml`` (TD-5138).

    Unknown keys are refused, like ``caps``: a typo must not quietly leave
    commands unsandboxed.
    """

    model_config = ConfigDict(extra="forbid")

    # None: follow the user-level ``sandbox.default`` (TD-5295). Merged into a
    # bool by ``effective`` before anything reads it.
    enabled: bool | None = None
    # TD-5306: deny cuts the network off; allowlist lets a command reach the
    # hosts on ``boundary.network`` through the egress proxy. None: follow the
    # user-level ``sandbox.network``. A workspace's allowlist waits for trust.
    network: Literal["deny", "allowlist"] | None = None
    auto_allow: bool = False
    exclude: list[str] = Field(default_factory=list, max_length=MAX_EXCLUDES)
    hidden_paths: list[str] = Field(default_factory=list, max_length=MAX_HIDDEN)

    @field_validator("exclude", "hidden_paths")
    @classmethod
    def _non_empty(cls, v: list[str]) -> list[str]:
        if any(not item.strip() for item in v):
            raise ValueError("entries must be non-empty strings")
        return [item.strip() for item in v]


def effective(section: SandboxSection, defaults: SandboxDefaults | None) -> SandboxSection:
    """The workspace's section over the user's defaults (TD-5295).

    A workspace that says nothing follows the default; what it does say
    wins, which is why turning it off there waits for trust when the
    default is on. Auto-run is on when either asks for it; hidden paths
    add up.
    """
    if defaults is None:
        # Off the daemon: nothing to merge; None already reads as off.
        return section
    if defaults.locked:
        # A newer version's sandbox setting held it at its safest (TD-5399):
        # a workspace may add hidden paths, never loosen it.
        return section.model_copy(
            update={
                "enabled": True,
                "network": "deny",
                "auto_allow": False,
                "hidden_paths": list(
                    dict.fromkeys([*defaults.hidden_paths, *section.hidden_paths])
                ),
            }
        )
    enabled = section.enabled if section.enabled is not None else defaults.default != "off"
    network = section.network if section.network is not None else defaults.network
    return section.model_copy(
        update={
            "enabled": enabled,
            "network": network,
            "auto_allow": section.auto_allow or defaults.auto_allow,
            # Deduped, so merging an already merged section changes nothing.
            "hidden_paths": list(dict.fromkeys([*defaults.hidden_paths, *section.hidden_paths])),
        }
    )


def partial_decision(
    defaults: SandboxDefaults | None,
    decision: PolicyDecision,
    status: BackendStatus,
) -> PolicyDecision | None:
    """For a command that will run in a partial sandbox: refuse, or ask
    naming the gaps where it would have run unasked (TD-5295). None: leave
    the decision as it is."""
    from .policy import PolicyDecision

    if status.enforcement is not Enforcement.PARTIAL or decision.effect == "never":
        return None
    gaps = status.gap_text()
    refuse = defaults is not None and (
        defaults.default == "require" or defaults.on_partial == "refuse"
    )
    if refuse:
        return PolicyDecision("never", f"the closed-off space only partly holds here: {gaps}", None)
    if decision.effect == "auto":
        return PolicyDecision("ask", f"the closed-off space only partly holds here: {gaps}", None)
    return None


def excluded(section: SandboxSection, command: str) -> bool:
    """True when any command of the line matches an ``exclude`` glob.

    Matched against every reading policy's ``ask`` and ``never`` rules see
    (TD-5101), so ``sudo docker run`` or ``a && docker run`` still match
    ``docker *``. Reading more sends more to the host gate, never less.
    """
    if not section.exclude:
        return False
    texts = split_command(command).deny_texts or (command.strip(),)
    return any(fnmatch.fnmatchcase(t, glob) for t in texts for glob in section.exclude)


def applies(section: SandboxSection, command: str, *, autonomy: bool) -> bool:
    """True when *command* must run inside the sandbox."""
    return bool(section.enabled) and not autonomy and not excluded(section, command)


def may_leave(section: SandboxSection, defaults: SandboxDefaults | None) -> bool:
    """Whether a command can ask to run outside the space (TD-5592).

    Not where the sandbox is off, and not where this computer requires it for every command.
    """
    must = defaults is not None and (defaults.locked or defaults.default == "require")
    return bool(section.enabled) and not must


def leaves(
    section: SandboxSection, defaults: SandboxDefaults | None, arguments: Mapping[str, Any]
) -> bool:
    """Whether a shell call runs on the computer though the space is on: it says so, or it is
    a ``git push``, which sends the project away and needs the person's sign-in."""
    from .autonomy.destructive import read_danger

    if not may_leave(section, defaults):
        return False
    command = arguments.get("command")
    return arguments.get("outside") is True or (
        isinstance(command, str) and "push" in command and read_danger(command).pushes
    )


def unavailable_reason() -> str | None:
    """Why this host cannot run the sandbox, or None when it can (TD-5294: probed)."""
    return current_status().unavailable


def seccomp_supported() -> bool:
    """Whether the AF_UNIX filter can be built for this machine."""
    return _seccomp_arch() is not None


def network_allowed(section: SandboxSection) -> bool:
    """True when a sandboxed command may reach the allow-listed hosts (TD-5306)."""
    return section.network == "allowlist"


def note(status: BackendStatus | None = None, *, network: bool = False) -> str:
    """The line a sandboxed result carries: what it ran in, and how strongly."""
    status = status or current_status()
    text = f"ran in the closed-off space ({status.backend}, {status.enforcement.value}): {_WALLS}"
    text += _WEBSITES if network else _NO_WEBSITES
    if status.gaps:
        text += f"; partial: {status.gap_text()}"
    return text


def runs_unasked(section: SandboxSection, arguments: Mapping[str, Any], *, autonomy: bool) -> bool:
    """Whether a command that stays inside runs there without a card, if no rule says otherwise.

    Only a sandbox that holds every promise may skip the ask (TD-5294).
    """
    command = arguments.get("command")
    return (
        bool(section.auto_allow)
        and isinstance(command, str)
        and applies(section, command, autonomy=autonomy)
        and current_status().enforcement is Enforcement.FULL
    )


def promote(
    section: SandboxSection,
    command: object,
    decision: PolicyDecision,
    decision_class: DecisionClass,
    *,
    autonomy: bool,
) -> PolicyDecision | None:
    """An ``auto`` decision when a sandboxed command may skip its ask.

    Only the class default ``ask`` of a Class A/B call is promoted: a
    workspace ``ask`` rule is the user's own word and still asks, Class C
    still asks, and a line policy could not split with confidence asks.
    """
    from .autonomy.classifier import DecisionClass
    from .policy import PolicyDecision

    if not (section.enabled and section.auto_allow) or autonomy:
        return None
    if not isinstance(command, str) or decision.effect != "ask" or decision.rule is not None:
        return None
    if decision_class is DecisionClass.C:
        return None
    if not split_command(command).complete or not applies(section, command, autonomy=False):
        return None
    # TD-5294: only a sandbox that holds every promise may skip the ask.
    if current_status().enforcement is not Enforcement.FULL:
        return None
    return PolicyDecision("auto", AUTO_REASON, None)


# ── Seccomp: no AF_UNIX sockets ─────────────────────────────────────────
#
# A read-only mount does not stop connect() on a socket file, and the root
# is bound read-only, not hidden: /run/docker.sock, tailscaled's socket and
# the system bus would all answer (review of #63). Refusing socket(AF_UNIX)
# closes every pathname socket wherever it lives; io_uring is refused too,
# because IORING_OP_SOCKET would make one without the socket syscall.

# (audit arch, socket syscall number) per machine; io_uring_setup, _enter
# and _register share 425-427 on both.
_SECCOMP_ARCHES: dict[str, tuple[int, int]] = {
    "x86_64": (0xC000003E, 41),
    "amd64": (0xC000003E, 41),
    "aarch64": (0xC00000B7, 198),
    "arm64": (0xC00000B7, 198),
}
_IO_URING = (425, 426, 427)
_X32_BIT = 0x40000000
_AF_UNIX = 1
_EPERM = 1
_ENOSYS = 38
_SECCOMP_FD = 9


def _seccomp_arch() -> tuple[int, int] | None:
    return _SECCOMP_ARCHES.get(platform.machine().lower())


def seccomp_program(arch: int, socket_nr: int) -> bytes:
    """The classic-BPF filter bwrap installs with ``--seccomp``.

    A foreign-arch call (a 32-bit binary, x32) gets ENOSYS, so the
    socketcall path cannot slip past the native number check.
    """
    ld_abs, jeq, jge, ret = 0x20, 0x15, 0x35, 0x06
    allow, errno = 0x7FFF0000, 0x00050000
    prog: list[tuple[int, int, int, int]] = [
        (ld_abs, 0, 0, 4),  # 0: arch
        (jeq, 1, 0, arch),  # 1: native -> 3
        (ret, 0, 0, errno | _ENOSYS),  # 2
        (ld_abs, 0, 0, 0),  # 3: syscall number
        (jge, 0, 1, _X32_BIT),  # 4: x32 -> 5, else 6
        (ret, 0, 0, errno | _ENOSYS),  # 5
        (jeq, 6, 0, _IO_URING[0]),  # 6 -> 13
        (jeq, 5, 0, _IO_URING[1]),  # 7 -> 13
        (jeq, 4, 0, _IO_URING[2]),  # 8 -> 13
        (jeq, 0, 2, socket_nr),  # 9: socket -> 10, else 12
        (ld_abs, 0, 0, 16),  # 10: args[0], low word (little-endian)
        (jeq, 1, 0, _AF_UNIX),  # 11: AF_UNIX -> 13
        (ret, 0, 0, allow),  # 12
        (ret, 0, 0, errno | _EPERM),  # 13
    ]
    return b"".join(struct.pack("<HBBI", *ins) for ins in prog)


_seccomp_file: Path | None = None


def seccomp_file() -> Path:
    """A private copy of the filter for bwrap to read on fd 9.

    Kept in a fresh ``mkdtemp`` dir (mode 0700), rewritten if a temp
    cleaner removed it or its bytes changed.
    """
    global _seccomp_file
    found = _seccomp_arch()
    if found is None:
        raise ValueError("the closed-off space has no seccomp filter for this machine")
    program = seccomp_program(*found)
    path = _seccomp_file
    with contextlib.suppress(OSError):
        if path is not None and path.read_bytes() == program:
            return path
    folder = Path(tempfile.mkdtemp(prefix="tstd-sandbox-"))
    path = folder / f"no-unix-{hashlib.sha256(program).hexdigest()[:12]}.bpf"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    with os.fdopen(fd, "wb") as fh:
        fh.write(program)
    _seccomp_file = path
    return path


def _filter_fd(taken: Sequence[int]) -> int:
    """The highest of 3 to 9 that is not in *taken*. ``sh`` is dash on Debian
    and Ubuntu, and dash redirects one-digit numbers only."""
    return next(fd for fd in range(_SECCOMP_FD, 2, -1) if fd not in taken)


@dataclass(frozen=True)
class SandboxPlan:
    """What one sandboxed command is wrapped in."""

    argv: list[str]
    unset_env: tuple[str, ...] = _UNSET_ENV
    seccomp: Path | None = None
    #: Descriptors the host shell must pass in: the egress channel (TD-5306).
    pass_fds: tuple[int, ...] = ()

    def shell_text(self) -> str:
        """The line the host shell ``exec``s, so the spawned pid stays the
        process-group leader the timeout and cancel kills reach. The host
        shell opens the filter on fd 9 before the exec, or on another number
        when 9 is one of ``pass_fds``: it took that one's place, and the
        command died with "Bad file descriptor" (TD-5592)."""
        argv = self.argv
        if self.seccomp is None:
            return "exec " + shlex.join(argv)
        fd = _filter_fd(self.pass_fds)
        if fd != _SECCOMP_FD:
            at = argv.index("--seccomp") + 1
            argv = [*argv[:at], str(fd), *argv[at + 1 :]]
        return f"exec {shlex.join(argv)} {fd}< {shlex.quote(str(self.seccomp))}"


# ── Guarded names ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Seen:
    kind: str  # "missing", "link" or "real"
    link: str = ""
    ident: tuple[int, int] = (0, 0)


def _seen(path: Path) -> _Seen:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return _Seen("missing")
    if path.is_symlink():
        return _Seen("link", link=os.readlink(path))
    return _Seen("real", ident=(st.st_dev, st.st_ino))


GuardSnapshot = dict[str, _Seen]
"""What :func:`guard_snapshot` saw, for :func:`guard_restore` after the run."""


def guard_snapshot(workspace: str) -> dict[str, _Seen]:
    """How each guarded name looks before a sandboxed run.

    A real file or dir is bound read-only at its own path, a mount point
    the command cannot rename or remove. A missing name, or a symlink
    (which bwrap can only pin at its target), can still be created or
    replaced from inside, so ``guard_restore`` checks it after the run.
    """
    root = Path(workspace)
    return {name: _seen(root / name) for name in GUARDED_NAMES}


def _aside(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d%H%M%S")
    n = 0
    while True:
        dest = path.with_name(f"{path.name}.blocked-{stamp}{f'-{n}' if n else ''}")
        if not os.path.lexists(dest):
            return dest
        n += 1


def guard_restore(workspace: str, before: dict[str, _Seen]) -> list[str]:
    """Undo what a sandboxed command did to a guarded name; one note each.

    Whatever the command put at a guarded name is moved aside, never
    deleted, and a symlink it replaced is put back. The sandbox's pid
    namespace dies with the command, so nothing can race this. In a chat's
    lasting space it doesn't: ``sandbox.box_names`` looks again there (TD-5592).
    """
    root = Path(workspace)
    notes: list[str] = []
    for name, was in before.items():
        path = root / name
        now = _seen(path)
        if now == was:
            continue
        moved = ""
        if now.kind != "missing":
            dest = _aside(path)
            try:
                os.rename(path, dest)
            except OSError as e:
                notes.append(
                    f"the command in the closed-off space changed {name} and it could not be "
                    f"moved: {e}"
                )
                continue
            moved = f"; moved what it left to {dest.name}"
        if was.kind == "link":
            with contextlib.suppress(OSError):
                os.symlink(was.link, path)
                moved += f"; restored the {name} symlink"
        notes.append(
            f"blocked: the command in the closed-off space changed {name}, which shell commands "
            f"may not write{moved}"
        )
    return notes


def _pins(real_ws: Path, git_open: bool = False) -> list[Path]:
    """The paths bound back read-only, each once. With *git_open*, ``.git`` isn't one.

    A real guarded name is pinned where it stands (a mount point cannot be
    renamed). A symlink is pinned at its target. A ``.git`` file (a linked
    worktree) also pins the git dir it names when that lies inside the
    workspace; outside it, the read-only root already covers it.
    """
    out: list[Path] = []

    def add(p: Path) -> None:
        if p.exists() and p not in out:
            out.append(p)

    for name in GUARDED_NAMES:
        path = real_ws / name
        if not (git_open and name == ".git" and path.is_dir()):
            add(path.resolve() if path.is_symlink() else path)
    gitfile = real_ws / ".git"
    if gitfile.is_file():
        with contextlib.suppress(OSError, UnicodeDecodeError):
            first = gitfile.read_text().splitlines()[0]
            if first.startswith("gitdir:"):
                gitdir = (real_ws / first[len("gitdir:") :].strip()).resolve()
                if gitdir.is_relative_to(real_ws):
                    add(gitdir)
    return out


def _writable_binds(real_ws: Path, folders: Sequence[Path]) -> list[Path]:
    """The *folders* safe to bind writable over the read-only pins.

    Only a real directory inside ``.tst`` whose path has no symlink in it:
    a bind follows a symlink, so a link planted there could otherwise turn
    ``.git`` or a steering file writable again. Anything else stays as read-only
    as the rest of ``.tst``.
    """
    tst = real_ws / ".tst"
    out: list[Path] = []
    for folder in folders:
        path = Path(os.path.abspath(folder))
        if (
            path.is_relative_to(tst)
            and path != tst
            and path.is_dir()
            and path.resolve() == path
            and path not in out
        ):
            out.append(path)
    return out


def _git_binds(real_ws: Path) -> list[str] | None:
    """The mounts that open the project's git but for its settings and hooks (TD-5592).

    None: all of it stays read-only, where git isn't the project's own or something in it
    could not be shut (:mod:`.sandbox.git_walls`).
    """
    walls = git_walls(real_ws)
    if walls is None or not walls.ready:
        return None
    argv: list[str] = []
    for path in walls.open:
        argv += ["--bind", str(path), str(path)]
    for path in walls.shut:
        argv += ["--ro-bind", str(path), str(path)]
    return argv


def _taken_binds(real_ws: Path) -> list[str]:
    """The mounts that shut what git's settings include from the project (TD-5592)."""
    taken = taken_in(real_ws)
    argv: list[str] = []
    for way in taken.ways:
        if way.is_dir() and any(path.is_file() and way in path.parents for path in taken.files):
            argv += ["--bind", str(way), str(way)]
    for path in taken.files:
        if path.is_file():
            argv += ["--ro-bind", str(path), str(path)]
    return argv


@dataclass(frozen=True)
class SpaceFolders:
    """What a chat's lasting space keeps on the disk, outside the project (TD-5592)."""

    #: Its ``/tmp``.
    tmp: Path
    #: What package managers download, for all chats of the project.
    caches: Path
    #: A copy of the person's ``.npmrc`` without its tokens, and the file it covers.
    npmrc: tuple[Path, Path] | None = None


#: Where a command in the lasting space finds :attr:`SpaceFolders.caches`.
CACHES_AT = "/tmp/.tst-desk-cache"

# The mode of a mask over a directory the workspace is inside (TD-5261):
# search only, so the path to the workspace resolves and nothing is listed.
_PASS_THROUGH = "0111"


def hidden_paths(
    section: SandboxSection, home: Path | None = None, extra: Sequence[Path] = ()
) -> list[Path]:
    """Every existing path the sandbox covers, symlink targets included.

    *extra* is the daemon's own data dir when it is not the default one
    (``--data-dir``): sessions, the audit log and the trust store.
    """
    root = home if home is not None else Path.home()
    names: list[Path] = [root / rel for rel in DEFAULT_HIDDEN_HOME]
    names.append(user_data_dir())
    names += list(extra)
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    names.append(Path(runtime))
    names += [Path(p).expanduser() for p in section.hidden_paths]
    out: list[Path] = []
    for name in names:
        for candidate in (name, name.resolve()):
            if candidate.exists() and candidate not in out:
                out.append(candidate)
    return out


def build_plan(
    workspace: str,
    command: str,
    section: SandboxSection,
    *,
    bwrap: str = "bwrap",
    home: Path | None = None,
    extra_hidden: Sequence[Path] = (),
    seccomp: Path | None = None,
    bridge: Sequence[str] = (),
    pass_fds: tuple[int, ...] = (),
    writable: Sequence[Path] = (),
    outside: Sequence[Path] = (),
    lasting: SpaceFolders | None = None,
) -> SandboxPlan:
    """The ``bwrap`` argv that runs *command* in *workspace*.

    Order matters: bwrap applies mounts in sequence, so the workspace bind
    comes after the read-only root and the masks come last, which keeps
    ``~/.ssh`` covered even when the workspace is the home directory.

    A hidden directory that *contains* the workspace is the other way round
    (TD-5261): a session's worktree lives under TST Desk's data dir by
    default, and a mask laid over the workspace bind left every command
    unable to enter its own folder. Such a directory is masked first, with
    a tmpfs that can be passed through but not listed, and the workspace is
    then bound into it. Everything else that was in it is still gone.
    *seccomp* defaults to ``seccomp_file()``. *bridge* is the egress
    bridge's argv (TD-5306): it runs first and execs the command.
    *writable* names folders inside a pinned one that are bound back
    writable, the chat's scratch folder in ``.tst/`` (TD-5479); see
    :func:`_writable_binds`. *outside* names files of the app's own that the command's
    shell writes to, wherever they are (TD-5590). *lasting* are the folders of a chat's
    lasting space: ``/tmp`` is one of them then, and ``.git`` is open but for its settings
    and hooks (TD-5592).
    """
    real_ws = Path(workspace).resolve()
    filter_path = seccomp if seccomp is not None else seccomp_file()
    hidden = hidden_paths(section, home, extra_hidden)
    # Judged on resolved paths, each directory once (TD-5278): the hidden
    # list holds a symlinked directory under both its names, and the
    # unresolved one, left for last, would cover the workspace again.
    around: list[Path] = []
    for path in hidden:
        real = path.resolve()
        contains = real.is_dir() and real != real_ws and real_ws.is_relative_to(real)
        if contains and real not in around:
            around.append(real)
    # Outermost first, so an inner one is mounted inside the outer.
    around.sort(key=lambda p: len(p.parts))
    argv = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--seccomp",
        str(_SECCOMP_FD),
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
    ]
    if lasting is None:
        argv += ["--tmpfs", "/tmp"]
    else:
        argv += ["--bind", str(lasting.tmp), "/tmp"]
        argv += ["--bind", str(lasting.caches), CACHES_AT]
    git = _git_binds(real_ws) if lasting is not None else None
    for path in around:
        argv += ["--perms", _PASS_THROUGH, "--tmpfs", str(path)]
    argv += ["--bind", str(real_ws), str(real_ws)]
    if lasting is not None:
        argv += _taken_binds(real_ws)
    for pin in _pins(real_ws, git_open=git is not None):
        argv += ["--ro-bind", str(pin), str(pin)]
    argv += git or []
    for folder in _writable_binds(real_ws, writable):
        argv += ["--bind", str(folder), str(folder)]
    for file in outside:
        argv += ["--bind", str(file), str(file)]
    # Once the workspace is bound into it, the mask itself is closed to
    # writes: nothing can be put beside the workspace or re-moded (TD-5278).
    for path in around:
        argv += ["--remount-ro", str(path)]
    if lasting is not None and lasting.npmrc is not None:
        argv += ["--ro-bind", *map(str, lasting.npmrc)]
    # The real path only: bubblewrap can't lay a mount on a link with an absolute target,
    # and then no command would start (TD-5592). Through the link, too, one reads the mask.
    for path in dict.fromkeys(path.resolve() for path in hidden):
        if path in around:
            continue
        if path.is_dir():
            argv += ["--perms", "0000", "--tmpfs", str(path)]
        else:
            argv += ["--ro-bind", "/dev/null", str(path)]
    # TODO(TD-5264): pass --disable-userns once it has been tried on Fedora
    # or Arch. A command that can make a user namespace of its own inside
    # the sandbox can undo a read-only bind there. Ubuntu's kernel policy
    # already refuses that (checked on this project's Linux machine, kernel
    # 7.0, bubblewrap 0.11.1); distributions that allow unprivileged user
    # namespaces everywhere do not. The flag needs bubblewrap 0.8 or newer
    # and a version probe, and nobody has run it where it matters, so it
    # is left out rather than shipped untested.
    for name in _UNSET_ENV:
        argv += ["--unsetenv", name]
    argv += ["--chdir", workspace, "--", *bridge, host_shell(), "-c", command]
    return SandboxPlan(argv, seccomp=filter_path, pass_fds=pass_fds)
