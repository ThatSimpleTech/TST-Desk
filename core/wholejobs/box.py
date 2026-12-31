"""The closed box a job runs in, so that it can run beside the real app.

A job sees a computer of its own, made with ``unshare`` (util-linux, no root):

- of the files only programs (``/usr`` and a few parts of ``/etc``), the engine
  under test and this runner, all read-only. The real home is not there.
- one folder to write in, the person's home ``/home/person``, and an empty ``/tmp``;
  both lie in the job's folder outside. The paths are the same in every run.
- a network of its own with nothing but loopback and an address like Tailscale's,
  for the job's phone. No server of this computer can be reached, and none of the
  job's can be reached from outside.
- processes of its own: when the job is over, whatever it left running ends too, and all of
  it ends with the runner, however that one ends.
- a session keyring of its own, the kernel's store for keys, which no namespace parts.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable, Iterator, Sequence
from functools import cache
from pathlib import Path

HOME = Path("/home/person")
RECORD = Path("/home/record")
STAND_INS = Path("/home/stand-ins")
DATA = HOME / ".local/share/tst-desk"
WORK = HOME / "projects/work"
BYTE_CODE = Path("/home/byte-code")
KEYS = RECORD / "keys.json"
#: The address the phone reaches the engine at, on the interface Tailscale names.
PHONE_ADDRESS = "100.64.0.7"
PHONE_INTERFACE = "tailscale0"

HERE = Path(__file__).resolve().parent
CORE = HERE.parent

#: What programs need of /etc. Everything else stays out, so that no settings
#: and no policy of this computer's owner reach the engine.
_ETC = (
    "alternatives",
    "ca-certificates",
    "fonts",
    "ld.so.cache",
    "ld.so.conf",
    "ld.so.conf.d",
    "mime.types",
    "nsswitch.conf",
    "protocols",
    "services",
    "ssl",
)
#: Its own users, network, folders, processes, messages between processes, and name.
_NAMESPACES = ("-U", "--map-current-user", "--keep-caps", "-n", "-m", "-p", "-i", "-u")
_DEV = ("null", "zero", "full", "random", "urandom", "tty")


def environment() -> dict[str, str]:
    """The person's environment, whole: nothing is passed on from outside."""
    return {
        "HOME": str(HOME),
        "USER": "person",
        "LOGNAME": "person",
        "SHELL": "/bin/bash",
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PATH": f"{HOME}/bin:{STAND_INS}:/usr/local/bin:/usr/bin:/bin",
        "XDG_DATA_HOME": str(HOME / ".local/share"),
        "XDG_CONFIG_HOME": str(HOME / ".config"),
        "XDG_CACHE_HOME": str(HOME / ".cache"),
        "XDG_STATE_HOME": str(HOME / ".local/state"),
        "XDG_RUNTIME_DIR": str(HOME / ".run"),
        "TST_CU_MCP_STOP_FILE": str(HOME / "STOP"),
    }


@cache
def missing() -> str | None:
    """What this computer lacks for the box, in one sentence, or None."""
    if sys.platform != "linux":
        return "whole jobs run on Linux only: the box is made of Linux namespaces"
    for program in ("unshare", "setpriv", "pivot_root", "mount", "ip"):
        if shutil.which(program, path=f"{os.environ.get('PATH', '')}:/usr/sbin:/sbin") is None:
            return f"the box needs `{program}` (packages util-linux and iproute2)"
    trial = "mount --make-rprivate / && mount -t tmpfs trial /mnt"
    words = ["unshare", *_NAMESPACES, "--fork", "--", "sh", "-c", trial]
    done = subprocess.run(words, capture_output=True, text=True, check=False)
    if done.returncode:
        return (
            f"this computer lets nobody but root make the box: {done.stderr.strip()} (on Ubuntu "
            "the setting kernel.apparmor_restrict_unprivileged_userns=1 forbids it)"
        )
    return None


def _python() -> list[Path]:
    """The folders the runner's own Python lives in."""
    names = [Path(sys.prefix), Path(sys.base_prefix)]
    link = Path(sys.prefix) / "bin/python"
    if link.is_symlink():
        names.append((link.parent / os.readlink(link)).parent.parent)
    return [q for p in names for q in (Path(os.path.abspath(p)), p.resolve())]


def shown(engine: Sequence[str], more: Iterable[Path] = ()) -> list[Path]:
    """What of this computer is seen in the box, read-only."""
    places = {CORE, *_python(), *more}
    for word in engine:
        path = Path(word)
        if word.startswith("/") and path.exists():
            places |= {_with_neighbours(path), _with_neighbours(path.resolve())}
    found: list[Path] = []
    for place in sorted(places):
        if place.exists() and not any(p in (place, *place.parents) for p in (Path("/usr"), *found)):
            found.append(place)
    return found


def _with_neighbours(path: Path) -> Path:
    """A program's folder, for what lies beside it; the file alone where people live."""
    alone = {Path("/"), Path("/tmp"), Path.home(), *Path.home().parents}
    return path if path.is_dir() or path.parent in alone else path.parent


def command(job: Path, show: Sequence[Path], inner: Sequence[str], byte_code: Path) -> list[str]:
    """The command line that runs *inner* in the box whose files lie in *job*."""
    for name in ("home/projects/work", "home/.run", "record", "tmp", "root", "stand-ins"):
        (job / name).mkdir(parents=True, exist_ok=True)
    (job / "home/.run").chmod(0o700)
    _write_stand_ins(job / "stand-ins")
    (job / "passwd").write_text(
        f"root:x:0:0:root:/root:/bin/sh\nperson:x:{os.getuid()}:{os.getgid()}:Person:{HOME}:/bin/bash\n"
    )
    (job / "group").write_text(f"root:x:0:\nperson:x:{os.getgid()}:\nnogroup:x:65534:\n")
    (job / "hosts").write_text("127.0.0.1 localhost desk\n::1 localhost\n")
    (job / "hostname").write_text("desk\n")
    (job / "box.sh").write_text(_script(job, show, inner, byte_code))
    start = ("sh", "-eu", str(job / "box.sh"))
    # The kernel ends the box when the runner is gone without a word.
    with_us = ("setpriv", "--pdeathsig", "KILL")
    return [*with_us, "unshare", *_NAMESPACES, "--fork", "--kill-child", "--", *start]


def _script(job: Path, show: Sequence[Path], inner: Sequence[str], byte_code: Path) -> str:
    root = job / "root"
    at = shlex.quote(str(root))
    lines = [
        "PATH=$PATH:/usr/sbin:/sbin",
        "ip link set lo up",
        f"ip link add {PHONE_INTERFACE} type dummy",
        f"ip addr add {PHONE_ADDRESS}/32 dev {PHONE_INTERFACE}",
        f"ip link set {PHONE_INTERFACE} up",
        "hostname desk",
        "mount --make-rprivate /",
        f"mount -t tmpfs -o mode=755 box {at}",
    ]

    def bind(source: Path, target: Path, write: bool = False) -> None:
        inside = shlex.quote(str(root) + str(target))
        a_file = f'mkdir -p "$(dirname {inside})"; : > {inside}'
        lines.append(f"mkdir -p {inside}" if source.is_dir() else a_file)
        lines.append(f"mount --bind {shlex.quote(str(source))} {inside}")
        if not write:
            lines.append(f"mount -o remount,bind,ro {inside}")

    bind(Path("/usr"), Path("/usr"))
    for name in ("bin", "sbin", "lib", "lib64", "lib32"):
        top = Path("/") / name
        if top.is_symlink():
            lines.append(f"ln -s {shlex.quote(os.readlink(top))} {at}/{name}")
        elif top.is_dir():
            bind(top, top)
    for name in _ETC:
        if (Path("/etc") / name).exists():
            bind((Path("/etc") / name).resolve(), Path("/etc") / name)
    for name in ("passwd", "group", "hosts", "hostname"):
        bind(job / name, Path("/etc") / name)
    for name in _DEV:
        bind(Path("/dev") / name, Path("/dev") / name, write=True)
    lines += [
        f"ln -s /proc/self/fd {at}/dev/fd",
        f"mkdir -p {at}/dev/shm {at}/dev/pts {at}/proc {at}/sys {at}/run {at}/var",
        f"mount -t tmpfs shm {at}/dev/shm",
        f"mount -t devpts -o newinstance,ptmxmode=0666 pts {at}/dev/pts",
        f"ln -s pts/ptmx {at}/dev/ptmx",
        f"mount -t sysfs -o ro sys {at}/sys",
        f"mount -t proc proc {at}/proc",
        f"ln -s /tmp {at}/var/tmp",
        f": > {at}/etc/fstab",  # umount asks for it when it is not root
    ]
    # Before the folders that are shown: the engine or this runner may lie in the real /tmp.
    bind(job / "tmp", Path("/tmp"), write=True)
    for folder in show:
        bind(folder, folder)
    bind(job / "stand-ins", STAND_INS)
    bind(byte_code, BYTE_CODE)
    bind(job / "home", HOME, write=True)
    bind(job / "record", RECORD, write=True)
    clean = shlex.join(["env", "-i", *(f"{k}={v}" for k, v in environment().items())])
    drop = "setpriv --inh-caps=-all --ambient-caps=-all --bounding-set=-all"
    lines += [
        f"cd {at}",
        "mkdir before",
        "pivot_root . before",
        "umount -l /before",
        "rmdir /before",
        "mount -o remount,ro /",
        f"cd {HOME}",
        # Not `exec`: this shell stays as the box's first process, and with
        # its end everything in the box ends.
        "result=0",
        f"{drop} {clean} {shlex.join([sys.executable, '-I', '-S', '-c', _KEYRING, *inner])} "
        "|| result=$?",
        'exit "$result"',
    ]
    return "\n".join(lines) + "\n"


#: Begins a session keyring and goes on as the program it is given. A kernel without keyrings, or
#: a computer that forbids them to everybody, has none to share.
_KEYRING = """\
import ctypes, errno, os, platform, sys
calls = {"x86_64": 250, "aarch64": 219, "riscv64": 219, "ppc64le": 271, "s390x": 280}
join = 1
libc = ctypes.CDLL(None, use_errno=True)
if libc.syscall(calls[platform.machine()], join, None) < 0:
    if ctypes.get_errno() not in (errno.ENOSYS, errno.EPERM):
        sys.exit("no session keyring for the box: " + os.strerror(ctypes.get_errno()))
os.execvp(sys.argv[1], sys.argv[1:])
"""

#: Keeps what the engine puts in the key store as lines of a file; never the real store.
_KEYRING_STUB = f"""#!/usr/bin/python3
import json, sys
from pathlib import Path
ring = Path("{KEYS}")
verb, rest = sys.argv[1], sys.argv[2:]
while rest and rest[0].startswith("--"):
    rest = rest[1:] if "=" in rest[0] else rest[2:]
name = " ".join(rest)
held = json.loads(ring.read_text()) if ring.exists() else {{}}
if verb == "store":
    held[name] = sys.stdin.read()
elif verb == "clear":
    held.pop(name, None)
elif verb == "lookup":
    if name not in held:
        sys.exit(1)
    sys.stdout.write(held[name])
elif verb == "search" and name in held:
    print("[/1]")
if verb in ("store", "clear"):
    new = ring.with_name("keys.new")
    new.write_text(json.dumps(held, indent=1, sort_keys=True))
    new.replace(ring)
"""

#: Opens nothing: writes down what would have been opened.
_OPENER = f"""#!/bin/sh
printf '%s %s\\n' "$(basename "$0")" "$*" >> {RECORD}/opened.txt
"""


def below(folder: Path) -> Iterator[Path]:
    """All that lies in *folder*, while the engine writes there.

    ``Path.rglob`` stops at a folder that goes meanwhile, as a browser's own does at its end.
    """
    for place, folders, files in os.walk(folder):
        yield from (Path(place, name) for name in (*folders, *files))


def holding(folder: Path, text: str) -> list[Path]:
    """The files in *folder* in which *text* can be read, while the engine writes there."""
    found = []
    for path in sorted(below(folder)):
        with contextlib.suppress(FileNotFoundError):  # it was there a moment ago
            if path.is_file() and text.encode() in path.read_bytes():
                found.append(path)
    return found


def _write_stand_ins(folder: Path) -> None:
    names = ("xdg-open", "gio", "notify-send", "sensible-browser", "x-www-browser")
    for name in names:
        (folder / name).write_text(_OPENER)
    (folder / "secret-tool").write_text(_KEYRING_STUB)
    for path in folder.iterdir():
        path.chmod(0o755)
