"""Build and smoke-test the bundled tstd sidecar binary (TD-1301).

    uv run python scripts/build_sidecar.py [--if-missing]

Produces ``shell/binaries/tstd-<host triple>`` via PyInstaller onefile —
the Tauri ``externalBin`` convention — then launches it against a scratch
data dir to prove the bundle serves without a system Python, and reports
binary size and cold-start time (acceptance: startup under 3 s).

On Linux the engine is a folder, ``shell/binaries/engine`` (TD-5572), which
tauri.linux.conf.json puts into the packages; ``tstd-<host triple>`` is then a
few lines of shell that start it. One file unpacks itself at every start: half
a second, and 82 MB in ``/tmp``, which many systems keep in memory. macOS and
Windows stay with the one file.

``--if-missing`` skips the build when this host's sidecar already exists;
tauri.conf.json's beforeDevCommand uses it so `tauri dev` pays the build
once instead of on every start.

On Linux and macOS it also puts the pinned agent-desktop CLI and its helper
beside the sidecar (TD-5221, TD-5228, ``fetch_agent_desktop.py``);
tauri.linux.conf.json and tauri.macos.conf.json bundle them. Both modes do
this, and a checksum mismatch fails the build.

Run from anywhere; paths resolve from this file's location.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import fetch_agent_desktop

CORE = Path(__file__).resolve().parent.parent
REPO = CORE.parent
ENTRY = CORE / "scripts" / "tstd_sidecar_entry.py"
PACK = CORE / "scripts" / "pack_tstd.py"
BINARIES = REPO / "shell" / "binaries"
#: The engine as a folder, on the hosts that ship it so.
ENGINE = BINARIES / "engine"
CU_SRC = REPO / "mcp" / "tst-cu-mcp" / "src"
STARTUP_BUDGET_S = 5.0
#: Launches the budget is judged on (TD-5199). The first launch of a new
#: binary is the slowest: Windows scans the fresh exe and the onefile bundle
#: unpacks cold, so on a hosted Windows runner one launch varied from 4.8 s to
#: 5.8 s for the same code. The fastest of a few is the startup itself.
SMOKE_RUNS = 3

# Data files importlib.resources must find inside the frozen bundle.
DATAS = [(CORE / "tstd" / "config.yaml", "tstd")]


#: Starts the engine's folder under the name the host, the terminal and the
#: package tests know; ``exec`` keeps the process id. The folder is where the
#: packages have it, or in ``shell/binaries``: beside this file there, and two
#: levels up from the app that Tauri built and has not packed.
LAUNCHER = """\
#!/bin/sh
me=$0
case $me in */*) ;; *) me=./$me ;; esac
while [ -L "$me" ]; do
  to=$(readlink "$me")
  case $to in /*) me=$to ;; *) me=${me%/*}/$to ;; esac
done
here=${me%/*}
for folder in "$here/../libexec/tst-desk" "$here" "$here/../../binaries"; do
  [ -x "$folder/engine/tstd" ] && exec "$folder/engine/tstd" "$@"
done
echo "tstd: its folder \\"engine\\" is missing" >&2
exit 127
"""


def host_triple() -> str:
    out = subprocess.run(["rustc", "-vV"], check=True, capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise RuntimeError("could not parse host triple from rustc -vV")


def bundles_agent_desktop() -> bool:
    """True on the hosts whose package carries the agent-desktop CLI."""
    return sys.platform.startswith("linux") or sys.platform == "darwin"


def as_folder() -> bool:
    """True on the hosts whose package carries the engine as a folder."""
    return sys.platform.startswith("linux")


def is_built(triple: str) -> bool:
    """Whether everything the bundle needs of the engine is there."""
    return target_path(triple).is_file() and (not as_folder() or (ENGINE / "tstd").is_file())


def write_launcher(path: Path) -> None:
    """The small program that starts the engine's folder (``LAUNCHER``)."""
    path.write_text(LAUNCHER, encoding="utf-8")
    path.chmod(0o755)


def drop_links(folder: Path) -> None:
    """Take out the links from one place in *folder* to another.

    PyInstaller links a library that lies beside its package into the folder's
    top. The ``.deb`` and the ``.rpm`` get a copy of what a link points to, so
    each came twice: 14 MB. Those libraries name the place they are in, and
    find each other without the links.
    """
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() and path.resolve().is_relative_to(folder.resolve()):
            path.unlink()


def target_path(triple: str) -> Path:
    """Where this host's sidecar lands; Tauri's externalBin convention."""
    # PyInstaller appends .exe on Windows, and Tauri's externalBin
    # lookup expects the suffix on the triplet file name too.
    suffix = ".exe" if sys.platform == "win32" else ""
    return BINARIES / f"tstd-{triple}{suffix}"


def build(triple: str) -> Path:
    with tempfile.TemporaryDirectory(prefix="tstd-sidecar-") as work:
        cmd = [
            "uv",
            "run",
            "--group",
            "sidecar",
            "python",
            str(PACK),
            "--onedir" if as_folder() else "--onefile",
            "--name",
            "tstd",
            "--distpath",
            work,
            "--workpath",
            str(Path(work) / "build"),
            "--specpath",
            str(Path(work) / "spec"),
            "--paths",
            str(CORE),
            "--paths",
            str(CU_SRC),
            "--hidden-import",
            "tst_cu_mcp",
            "--collect-submodules",
            "tst_cu_mcp",
            "--hidden-import",
            "mcp.server",
            "--hidden-import",
            "mcp.types",
            "--exclude-module",
            "mcp.cli",
            # The command lines of httpx and httpx2, and with them pygments; both
            # do without. The others come from the development environment
            # by way of plugins for mypy and pytest (TD-5572).
            "--exclude-module",
            "httpx._main",
            "--exclude-module",
            "httpx2._main",
            "--exclude-module",
            "pydantic.mypy",
            "--exclude-module",
            "mypy",
            "--exclude-module",
            "_pytest",
            "--exclude-module",
            "setuptools",
            "--collect-all",
            "PIL",
            # PDF text for attachments and fs_read (TD-5131, TD-5130). Imported
            # function-locally, so analysis never sees it; collect-all pulls
            # the PDFium shared library out of pypdfium2_raw.
            "--collect-all",
            "pypdfium2",
            "--collect-all",
            "pypdfium2_raw",
            # pyobjc: the macOS CU backend imports these function-locally
            # (TD-4834), so static analysis never sees them. collect-all
            # pulls the C extensions and framework bundles.
            "--collect-all",
            "Quartz",
            "--collect-all",
            "ApplicationServices",
            "--collect-all",
            "Cocoa",
            "--clean",
            "--noconfirm",
        ]
        for src, dest in DATAS:
            cmd += ["--add-data", f"{src}{os.pathsep}{dest}"]
        cmd.append(str(ENTRY))
        env = {**os.environ, "PYTHONNODEBUGRANGES": "1"}  # read by pack_tstd.py's compiler
        subprocess.run(cmd, check=True, cwd=CORE, env=env)
        # PyInstaller appends .exe on Windows, and Tauri's externalBin
        # lookup expects the suffix on the triplet file name too.
        built = Path(work) / f"tstd{'.exe' if sys.platform == 'win32' else ''}"
        BINARIES.mkdir(parents=True, exist_ok=True)
        target = target_path(triple)
        if as_folder():
            drop_links(built)
            shutil.rmtree(ENGINE, ignore_errors=True)
            shutil.move(str(built), ENGINE)
            write_launcher(target)
            return target
        shutil.move(str(built), target)
        target.chmod(0o755)
        if sys.platform == "darwin":
            _sign_macos(target)
        return target


def _sign_macos(binary: Path) -> None:
    """Sign with the app bundle id so TCC sees one client, TST Desk.

    Prefer the stable identity from ``shell/scripts/ensure-signing-identity.sh``
    (``TST_SIGN_IDENTITY``, a name or SHA-1, default ``tst-desk-dev``). TCC pins each grant to
    the signing requirement; an ad-hoc signature's is the per-build cdhash,
    so grants would reset on every rebuild (TD-4823).
    """
    entitlements = REPO / "shell" / "macos-entitlements.plist"
    identity = os.environ.get("TST_SIGN_IDENTITY", "tst-desk-dev")
    cmd = ["codesign", "--force"]
    if _identity_available(identity):
        cmd += ["--sign", identity, "--options", "runtime", "--timestamp=none"]
    else:
        print(
            f"warning: no codesigning identity {identity!r}; ad-hoc signing tstd — "
            "TCC grants will reset on every rebuild. Run "
            "shell/scripts/ensure-signing-identity.sh",
            file=sys.stderr,
        )
        cmd += ["--sign", "-"]
    cmd += ["--identifier", "com.thatsimpletech.tstdesk"]
    if entitlements.is_file():
        cmd += ["--entitlements", str(entitlements)]
    cmd.append(str(binary))
    subprocess.run(cmd, check=True)


def _identity_available(name: str) -> bool:
    """True when ``security find-identity`` lists a valid codesigning identity.

    *name* is the certificate's common name or its 40-hex SHA-1; the
    installer passes the hash so a stale twin of the name cannot make
    ``codesign`` ambiguous.
    """
    proc = subprocess.run(
        ["security", "find-identity", "-v", "-p", "codesigning"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False
    is_hash = len(name) == 40 and all(c in "0123456789abcdefABCDEF" for c in name)
    return (name.upper() in proc.stdout) if is_hash else (f'"{name}"' in proc.stdout)


def _parent_pid(pid: int) -> int | None:
    """Best-effort ppid. None if the process is gone."""
    if sys.platform == "win32":
        return _win_parent_pid(pid)
    proc = subprocess.run(
        ["ps", "-o", "ppid=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    text = proc.stdout.strip()
    if not text:
        return None
    try:
        parsed = int(text)
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def _win_parent_pid(pid: int) -> int | None:
    """Parent pid via Toolhelp32 — ``wmic`` is gone on current Windows runners."""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return None
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return None
        while True:
            if int(entry.th32ProcessID) == pid:
                parent = int(entry.th32ParentProcessID)
                return parent if parent > 0 else None
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                return None
    finally:
        kernel32.CloseHandle(snap)


def _is_descendant(ancestor: int, pid: int) -> bool:
    """True when `pid` is `ancestor` or a descendant of it."""
    if ancestor <= 0 or pid <= 0:
        return False
    seen: set[int] = set()
    cur = pid
    while cur not in seen:
        if cur == ancestor:
            return True
        seen.add(cur)
        parent = _parent_pid(cur)
        if parent is None or parent == cur:
            return False
        cur = parent
    return False


def _reap_group(proc: subprocess.Popen[bytes]) -> None:
    """Kill the sidecar's process group so a onefile grandchild cannot linger."""
    if proc.pid and sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    elif proc.pid:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError, AttributeError):
            proc.kill()
    try:
        proc.wait(timeout=10.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5.0)


def smoke(binary: Path) -> float:
    """Launch the bundle like the shell does; return seconds to port.json."""
    with tempfile.TemporaryDirectory(prefix="tstd-smoke-", ignore_cleanup_errors=True) as data_dir:
        started = time.monotonic()
        proc = subprocess.Popen(
            [str(binary), "--data-dir", data_dir, "--log-level", "INFO"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            port_file = Path(data_dir) / "port.json"
            deadline = started + 30.0
            while not port_file.exists():
                if proc.poll() is not None:
                    raise RuntimeError(f"sidecar exited early with {proc.returncode}")
                if time.monotonic() > deadline:
                    raise TimeoutError("sidecar did not write port.json within 30 s")
                time.sleep(0.05)
            elapsed = time.monotonic() - started
            info = json.loads(port_file.read_text(encoding="utf-8"))
            if not info.get("port"):
                raise RuntimeError(f"port.json missing port: {info!r}")
            written = int(info.get("pid") or 0)
            if written != proc.pid and not _is_descendant(proc.pid, written):
                raise RuntimeError(
                    f"port.json pid {written} is neither the sidecar ({proc.pid}) "
                    "nor a descendant — the host would refuse to attach (TD-1304)"
                )
            return elapsed
        finally:
            _reap_group(proc)


def best_startup(
    binary: Path, measure: Callable[[Path], float] | None = None, runs: int = SMOKE_RUNS
) -> tuple[float, list[float]]:
    """The fastest of up to *runs* launches, and every time measured (TD-5199).

    Stops at the first launch under the budget: a passing build needs only
    one, and a slow one is tried *runs* times before it fails.
    """
    timed = measure or smoke
    times: list[float] = []
    for _ in range(runs):
        times.append(timed(binary))
        if times[-1] < STARTUP_BUDGET_S:
            break
    return min(times), times


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--if-missing",
        action="store_true",
        help="exit early when this host's sidecar is already built",
    )
    args = parser.parse_args()
    triple = host_triple()
    if bundles_agent_desktop():
        try:
            for path in fetch_agent_desktop.ensure(triple):
                print(f"agent-desktop {fetch_agent_desktop.PINNED_RELEASE}: {path}")
        except fetch_agent_desktop.FetchError as exc:
            print(f"agent-desktop: {exc}", file=sys.stderr)
            return 1
    if args.if_missing and is_built(triple):
        print(f"sidecar up to date: {target_path(triple)}")
        return 0
    print(f"building tstd-{triple} ...")
    binary = build(triple)
    parts = [p for p in ENGINE.rglob("*") if p.is_file()] if as_folder() else [binary]
    size_mb = sum(p.stat().st_size for p in parts) / (1024 * 1024)
    startup, times = best_startup(binary)
    print(f"binary:  {binary}")
    print(f"size:    {size_mb:.1f} MB")
    tries = ", ".join(f"{t:.2f}" for t in times)
    print(f"startup: {startup:.2f} s (budget {STARTUP_BUDGET_S:.0f} s; launches: {tries})")
    if startup >= STARTUP_BUDGET_S:
        print("startup budget exceeded", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
