"""A support bundle: what a helper needs to see, and nothing of the person's own (TD-5425).

Settings → About → "Save a support bundle…" and ``tst support-bundle`` ask
the daemon what the bundle will hold (``plan_support_bundle``), show it,
and only then save it (``save_support_bundle``). The zip saved is the one
shown: the plan builds every entry, the daemon keeps it, and saving writes
exactly those bytes.

What it holds, each entry scrubbed as it is built (the file never passes
the wire's scrub):

- ``doctor.json``: the Doctor report, with no device named and the open
  workspace in plain words, never its path or name.
- ``versions.json``: TST Desk's version, the protocol and data format, Python and the OS.
- ``config.json``: config.yaml as Settings → Configuration shows it (a
  ``secrets`` map's values become where they live, URL user info masked),
  every text scrubbed again. Credentials are names and hosts; their keys
  live in the keychain and never in config.yaml.
- ``policy.json``: the organisation's policy file, as this daemon read it,
  and its text, scrubbed.
- ``logs/<name>``: the end of each log file, scrubbed again; what a
  pydantic error quotes of a value it refused (a chat line that did not
  validate) is hidden.
- ``data_version.json``: the data folder's version stamp.
- ``audit_chain.json``: the audit log's chain check: its status, never a row.
- ``data_folder.json``: every file name in the data folder with its size;
  never a file's contents. The names are scrubbed too. A session's
  artifacts (named in its chat) and each worktree are one line: a file
  count and a total size, no names inside; worktrees are numbered, not
  named. The browser's profile is one such line too: it names its storage
  after each site visited.

What it never holds: chats, the audit log, keys (the keychain, key files,
tokens, the port file's token) or memory. Nothing is copied from the data
folder but the logs' ends, the stamp, and config.yaml as masked above.

The zip is created owner-only (0600) in the daemon's exports folder, under
a name no other file has, never over one already there.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import secrets
import sys
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from .audit_wire import AuditChainCheck
from .config import ConfigError
from .config_editor import build_view
from .config_editor_checks import ConfigEditRefused, scrub
from .data_version import DATA_FORMAT, STAMP_NAME, read_only
from .logging import LOG_FILE_NAME, STDERR_LOG_NAME, log_directory
from .managed_policy import ManagedPolicy, machine_policy_path
from .protocol import PROTOCOL_VERSION, DiagnosticsReport

#: How much of each log "the end" is: enough lines to cover the last few
#: actions around a problem; the full log stays on this computer.
LOG_TAIL_LINES = 1000

#: The logs whose end is included, in the order they are shown.
BUNDLE_LOGS = (LOG_FILE_NAME, STDERR_LOG_NAME)

_CHUNK = 64 * 1024


@dataclass(frozen=True)
class BundleEntry:
    """One file of the zip: its name there, what it is, and its bytes."""

    name: str
    what: str
    data: bytes


@dataclass(frozen=True)
class BundlePlan:
    """The bundle as shown to the person; saving writes exactly this."""

    plan_id: str
    entries: tuple[BundleEntry, ...]


def _clean(value: Any) -> Any:
    """Every text in *value* (keys too) with URL user info masked and secrets redacted."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, Mapping):
        return {_clean(str(k)): _clean(v) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return [_clean(item) for item in value]
    return value


def _readable(text: str) -> str:
    """*text* as UTF-8 can hold it: a byte no encoding decoded (a surrogate escape) as ``\\xNN``."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def _json(value: Any) -> bytes:
    text = json.dumps(_clean(value), indent=2, ensure_ascii=False) + "\n"
    # Anything still unencodable (a lone surrogate from elsewhere) is escaped, not raised.
    return text.encode("utf-8", "backslashreplace")


#: The words a Doctor row gets in place of the open workspace's path or name.
WORKSPACE_WORDS = "the open workspace"


#: What may follow the workspace's full path for it to be that path: a
#: separator, a quote, a space, punctuation, or the end ("/x/proj" is not
#: "/x/project2"). A full stop counts only before a space or the end.
_PATH_END = r"(?=[/\\\s\"'`,;:!?)\]}]|\.(?:\s|$)|$)"
#: The bare folder name counts only as the first part of a relative path or
#: a quoted name: after the start, a space, a quote or "(", and before a
#: separator or a quote. Never inside a word, nor inside another path.
_NAME_START = r"(?<![^\s\"'`(])"
_NAME_END = r"(?=[/\\\"'`])"


def _without_workspace(text: str | None, workspace: Path | None) -> str | None:
    if text is None or workspace is None:
        return text
    spellings = {str(workspace)}
    with contextlib.suppress(OSError):
        spellings.add(str(workspace.resolve()))
    # The longer spelling first, so one that holds the other is replaced whole.
    for path in sorted(spellings, key=len, reverse=True):
        text = re.sub(re.escape(path) + _PATH_END, WORKSPACE_WORDS, text)
    if workspace.name:
        name = re.escape(workspace.name)
        text = re.sub(_NAME_START + name + _NAME_END, WORKSPACE_WORDS, text)
    return text


def doctor_entry(report: DiagnosticsReport, workspace: Path | None = None) -> BundleEntry:
    """The Doctor rows, with the open workspace named in plain words, never by its path."""
    checks = []
    for check in report.checks:
        row = check.model_dump(mode="json")
        if check.name == "workspace" and workspace is not None:
            if check.status == "ok":
                row["detail"] = "a workspace is open and writable"
            elif row["detail"].startswith(f"{workspace.name} "):
                # The row names the folder first: "<name> is not writable: ...".
                row["detail"] = WORKSPACE_WORDS + row["detail"][len(workspace.name) :]
        row["detail"] = _without_workspace(row["detail"], workspace)
        row["fix"] = _without_workspace(row.get("fix"), workspace)
        checks.append(row)
    return BundleEntry(
        "doctor.json", "The Doctor report: every check and its result.", _json(checks)
    )


def versions_entry(version: str) -> BundleEntry:
    versions = {
        "tst_desk": version,
        "protocol": PROTOCOL_VERSION,
        "data_format": DATA_FORMAT,
        "python": sys.version,
        "python_implementation": platform.python_implementation(),
        "os": platform.platform(),
        "os_system": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
    }
    return BundleEntry(
        "versions.json",
        "Versions: TST Desk, its protocol and data format, Python and the operating system.",
        _json(versions),
    )


def redacted_config(config_path: Path) -> dict[str, Any]:
    """config.yaml as Settings → Configuration shows it; a file that does not load, why only.

    A parse error's own text can quote the file, so only its line is kept.
    """
    if not config_path.is_file():
        return {"error": "config.yaml is not there."}
    try:
        text = config_path.read_bytes().decode("utf-8")
        yaml.safe_load(text)
    except UnicodeDecodeError:
        return {"error": "config.yaml is not UTF-8 text."}
    except OSError as e:
        return {"error": f"config.yaml could not be read ({type(e).__name__})."}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        return {
            "error": "config.yaml is not valid YAML.",
            "line": mark.line + 1 if mark is not None else None,
        }
    try:
        view = build_view(config_path)
    except (ConfigEditRefused, ConfigError, ValueError, OSError):
        # A validator's message can quote the value it refused.
        return {"error": "config.yaml does not load as this version reads it; Doctor says more."}
    return {
        "values": view.values,
        "set_in_file": [".".join(str(part) for part in path) for path in view.set_paths],
    }


def config_entry(config_path: Path) -> BundleEntry:
    return BundleEntry(
        "config.json",
        "Your settings (config.yaml), with secrets and URL passwords hidden; "
        "credentials by name only.",
        _json(redacted_config(config_path)),
    )


def _policy_text(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def redacted_policy(policy: ManagedPolicy) -> dict[str, Any]:
    """The organisation's policy as this daemon read it, and its file's text, scrubbed."""
    path = policy.path if policy.state != "none" else machine_policy_path()
    found: dict[str, Any] = {
        "path": str(path),
        "state": policy.state,
        "reason": policy.reason,
        "line": policy.line,
        "pinned": policy.leaves(),
        "allow": policy.effective_allow().model_dump(mode="json"),
        "updates": policy.effective_updates().model_dump(mode="json"),
    }
    found["text"] = _policy_text(path) if policy.state != "none" else None
    return found


def policy_entry(policy: ManagedPolicy) -> BundleEntry:
    return BundleEntry(
        "policy.json",
        "Your organisation's policy file, as TST Desk read it, with secrets hidden.",
        _json(redacted_policy(policy)),
    )


def log_tail(path: Path, lines: int = LOG_TAIL_LINES) -> str:
    """The last *lines* lines of *path*, read from the end."""
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        data = b""
        while pos > 0 and data.count(b"\n") <= lines:
            step = min(_CHUNK, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data
    kept = data.splitlines(keepends=True)[-lines:]
    return b"".join(kept).decode("utf-8", errors="replace")


#: What a pydantic error quotes of the value it refused, up to its ``input_type``
#: (or the end of the line): a session line that did not validate is a chat's
#: text, and the log keeps both ends of it.
_INPUT_VALUE = re.compile(r"input_value=(?:(?!, input_type=)[^\n])*")


def hide_input_values(text: str) -> str:
    """*text* with every pydantic ``input_value=...`` shown as ``input_value=[hidden]``."""
    return _INPUT_VALUE.sub("input_value=[hidden]", text)


def log_entries(data_dir: Path) -> list[BundleEntry]:
    """The end of each log there is, scrubbed again; a log not written yet is left out."""
    found: list[BundleEntry] = []
    folder = log_directory(data_dir)
    for name in BUNDLE_LOGS:
        path = folder / name
        try:
            tail = log_tail(path)
        except FileNotFoundError:
            continue
        except OSError as e:
            tail = f"{name} could not be read ({type(e).__name__}).\n"
        found.append(
            BundleEntry(
                f"logs/{name}",
                f"The end of {name} (its last {LOG_TAIL_LINES} lines at most), scrubbed again "
                "and with the values of rejected chat lines hidden.",
                hide_input_values(scrub(tail)).encode("utf-8", "backslashreplace"),
            )
        )
    return found


def stamp_entry(data_dir: Path) -> BundleEntry:
    stamp: Any
    try:
        stamp = json.loads((data_dir / STAMP_NAME).read_bytes().decode("utf-8"))
    except FileNotFoundError:
        stamp = None
    except (OSError, ValueError) as e:
        stamp = {"error": f"{STAMP_NAME} could not be read ({type(e).__name__})."}
    newer = read_only()
    found = {
        "stamp": stamp,
        "this_build_format": DATA_FORMAT,
        "read_only": newer is not None,
        "written_by_newer": newer.written_by if newer is not None else None,
    }
    return BundleEntry(
        "data_version.json",
        "The data folder's version stamp, and whether this version opened it read-only.",
        _json(found),
    )


def chain_entry(check: AuditChainCheck | Exception) -> BundleEntry:
    if isinstance(check, Exception):
        found: dict[str, Any] = {
            "status": "unreadable",
            "detail": f"The audit log could not be checked: {check}",
        }
    else:
        found = check.model_dump(mode="json")
    return BundleEntry(
        "audit_chain.json",
        "The audit log's hash chain check: its status only, no audit rows.",
        _json(found),
    )


def _summary(folder: Path) -> tuple[int, int]:
    """How many files *folder* holds and their total size. A link counts as a file, not followed."""
    files = size = 0
    for dirpath, dirs, names in os.walk(folder, followlinks=False):
        here = Path(dirpath)
        for name in [*(d for d in dirs if (here / d).is_symlink()), *names]:
            try:
                info = (here / name).lstat()
            except OSError:
                continue
            files += 1
            size += info.st_size
    return files, size


def _artifacts(rel: tuple[str, ...]) -> bool:
    """A session's artifacts folder: its files are named in the chat. The session id is random."""
    return len(rel) == 3 and rel[0] == "sessions" and rel[2] == "artifacts"


def _worktrees(data_dir: Path) -> list[dict[str, Any]]:
    """Each entry of ``worktrees/`` by number, in sorted order: its own name can name a project."""
    found: list[dict[str, Any]] = []
    folder = data_dir / "worktrees"
    try:
        entries = sorted(os.listdir(folder))
    except OSError:
        return found
    for n, name in enumerate(entries, start=1):
        path = folder / name
        try:
            info = path.lstat()
        except OSError:
            continue
        if path.is_symlink():
            found.append({"name": f"worktrees/{n}", "link": True})
        elif path.is_dir():
            files, size = _summary(path)
            found.append({"name": f"worktrees/{n}", "files": files, "size_bytes": size})
        else:
            found.append({"name": f"worktrees/{n}", "size_bytes": info.st_size})
    return found


#: Top-level folders listed as one line, a file count and a size: a browser's
#: profile names its storage after each site the agent visited, and undo keeps
#: thousands of files that say nothing by their names (TD-5585). ``box`` is what the
#: closed-off spaces downloaded, and their temporary files (TD-5592).
FOLDED = ("browser-profile", "browser-run", "undo", "box")


def folder_listing(data_dir: Path) -> list[dict[str, Any]]:
    """Every file under *data_dir*: its name there and its size. Links are named, not followed.

    A session's artifacts are one line, a file count and a total size, no
    names inside, and so are the folders in :data:`FOLDED`. Each
    worktree is one line too, numbered ``worktrees/1``,
    ``worktrees/2``, ... in sorted order: no name, not even the folder's.
    """
    found: list[dict[str, Any]] = []
    for dirpath, dirs, names in os.walk(data_dir, followlinks=False):
        here = Path(dirpath)
        dirs.sort()
        if here == data_dir and "worktrees" in dirs and not (here / "worktrees").is_symlink():
            dirs.remove("worktrees")
            found.extend(_worktrees(data_dir))
        for folded in FOLDED:
            if here == data_dir and folded in dirs and not (here / folded).is_symlink():
                dirs.remove(folded)
                files, size = _summary(here / folded)
                found.append({"name": folded, "files": files, "size_bytes": size})
        for d in list(dirs):
            parts = (here / d).relative_to(data_dir).parts
            if _artifacts(parts) and not (here / d).is_symlink():
                dirs.remove(d)
                files, size = _summary(here / d)
                rel = _readable((here / d).relative_to(data_dir).as_posix())
                found.append({"name": rel, "files": files, "size_bytes": size})
        for name in [*(d for d in dirs if (here / d).is_symlink()), *sorted(names)]:
            path = here / name
            rel = _readable(path.relative_to(data_dir).as_posix())
            try:
                info = path.lstat()
            except OSError:
                continue
            if path.is_symlink():
                found.append({"name": rel, "link": True})
            else:
                found.append({"name": rel, "size_bytes": info.st_size})
    return found


def listing_entry(data_dir: Path) -> BundleEntry:
    return BundleEntry(
        "data_folder.json",
        "The data folder's file names and sizes; no file's contents. A chat's "
        "artifacts and each worktree are a file count and a size only.",
        _json(folder_listing(data_dir)),
    )


def build(
    *,
    data_dir: Path,
    config_path: Path,
    version: str,
    report: DiagnosticsReport,
    workspace: Path | None,
    policy: ManagedPolicy,
    chain: AuditChainCheck | Exception,
) -> BundlePlan:
    """Every entry, built and scrubbed now. Blocking: run it on a worker thread."""
    entries = [
        doctor_entry(report, workspace),
        versions_entry(version),
        config_entry(config_path),
        policy_entry(policy),
        *log_entries(data_dir),
        stamp_entry(data_dir),
        chain_entry(chain),
        listing_entry(data_dir),
    ]
    return BundlePlan(plan_id=secrets.token_hex(8), entries=tuple(entries))


def bundle_path(exports: Path) -> Path:
    """A name no other file has: two saves in the same second each get their own."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return exports / f"support-bundle-{stamp}-{secrets.token_hex(4)}.zip"


def write_bundle(plan: BundlePlan, path: Path) -> int:
    """Write *plan*'s entries to a new owner-only zip at *path*. Returns its size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with open(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as zf:
            for entry in plan.entries:
                zf.writestr(entry.name, entry.data)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path.stat().st_size
