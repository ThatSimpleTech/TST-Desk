"""The support bundle: ``plan_support_bundle`` / ``save_support_bundle`` and ``tst support-bundle``.

TD-5425: a zip with the Doctor report, versions, redacted config and policy,
the end of the scrubbed logs, the data stamp, the audit chain status and the
data folder's file names and sizes; no chats, audit db, keys or memory. It
shows what it will hold first, and the zip saved is the one shown.

Every planted value is built at run time, so no token-shaped text sits in
the source.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import secrets
import sys
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.audit_chain_helpers import fill
from tests.machine_helpers import Fleet, ask, window
from tstd import managed_policy, support_bundle
from tstd.audit import AuditStore, audit_db_path
from tstd.cli import CliError, parse_args
from tstd.cli_pairing import _with_daemon
from tstd.cli_support import NO_TTY, _support_bundle
from tstd.config import ensure_user_config
from tstd.daemon import Daemon
from tstd.protocol import DiagnosticCheck, DiagnosticsReport, HandshakeError, parse_daemon_event
from tstd.support_bundle import (
    LOG_TAIL_LINES,
    doctor_entry,
    folder_listing,
    hide_input_values,
    log_tail,
)

ENTRY_NAMES = [
    "doctor.json",
    "versions.json",
    "config.json",
    "policy.json",
    "logs/tstd.log",
    "logs/tstd.stderr.log",
    "data_version.json",
    "audit_chain.json",
    "data_folder.json",
]


def _canary(what: str) -> str:
    """A plain, unique text: if it shows up in the zip, its file's contents did."""
    return f"canary{what}{secrets.token_hex(6)}"


# Token-shaped values, put together here so the source holds none.
API_KEY = "sk-" + "ant-api03-" + "Q" * 20 + secrets.token_hex(10)
GITHUB_TOKEN = "gh" + "p_" + secrets.token_hex(18)
URL_PASSWORD = "pw" + secrets.token_hex(8)
PROXY_PASSWORD = "px" + secrets.token_hex(8)

CHAT = _canary("chat")
AUDIT = _canary("audit")
MEMORY = _canary("memory")
SESSION_KEY = _canary("sessionkey")
# Short: pydantic keeps about 25 characters from each end of the value it quotes.
CHAT_PHRASE = _canary("rc")
ARTIFACT_NAME = _canary("Dana-Levi-divorce-settlement-draft") + ".docx"
WORKTREE_FILE = _canary("worktreefile") + ".py"
WORKTREE_FOLDER = _canary("AcmeCorp-merger")
SITE = _canary("visitedsite")
DEVICE_NAME = _canary("devicename")
WORKSPACE_NAME = _canary("workspacefolder")

LOG_LINES = LOG_TAIL_LINES + 500


def _log_line(n: int) -> str:
    return json.dumps({"level": "INFO", "message": f"entry-{n:05d}"})


def _rejected_chat_line() -> str:
    """The warning tstd.log keeps for a session line that does not validate, from a real error."""
    line = json.dumps({"type": "user_turn", "seq": 7, "turn_id": "t1", "content": CHAT_PHRASE})
    try:
        parse_daemon_event(line)
    except (HandshakeError, ValueError) as e:
        error = str(e)
    else:
        raise AssertionError("the line was meant not to validate")
    assert CHAT_PHRASE in error and "input_value=" in error
    return json.dumps(
        {
            "level": "WARNING",
            "message": "unreadable session event kept as a placeholder",
            "line": 1,
            "error": error,
        }
    )


def _plant_config(data: Path) -> None:
    path = ensure_user_config(data / "config.yaml")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["mcp"] = {
        "servers": {
            "planted": {
                "transport": "stdio",
                "command": ["true"],
                "enabled": False,
                "env": {"SERVICE_TOKEN": GITHUB_TOKEN},
            }
        }
    }
    raw["credentials"]["mine"] = {
        "name": "Mine",
        "base_url": f"https://someone:{URL_PASSWORD}@models.example.test/v1",
    }
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")


def _plant_policy(tmp: Path) -> Path:
    policy = tmp / "policy" / "policy.yaml"
    policy.parent.mkdir()
    policy.write_text(
        "# deployed by IT; key "
        + API_KEY
        + "\nnetwork:\n  proxy: http://ops:"
        + PROXY_PASSWORD
        + "@proxy.example.test:8080\n",
        encoding="utf-8",
    )
    return policy


@pytest.fixture
async def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    data = tmp_path / "data"
    data.mkdir()
    _plant_config(data)
    policy = _plant_policy(tmp_path)
    monkeypatch.setattr(managed_policy, "machine_policy_path", lambda: policy)
    store = AuditStore(audit_db_path(data))
    try:
        fill(store)
        store.append_decision("s1", "B", f"saw {AUDIT} and {API_KEY}", "why", None, ts=1009)
    finally:
        store.close()
    chats = data / "sessions" / "planted-chat"
    chats.mkdir(parents=True)
    (chats / "events.jsonl").write_text(
        json.dumps({"type": "user_message", "text": f"{CHAT} {API_KEY}"}) + "\n", encoding="utf-8"
    )
    (data / "sessions" / "planted-chat.key").write_text(SESSION_KEY, encoding="utf-8")
    artifacts = chats / "artifacts" / "a1"
    artifacts.mkdir(parents=True)
    (artifacts / ARTIFACT_NAME).write_bytes(b"x" * 300)
    (artifacts / "notes.txt").write_bytes(b"y" * 20)
    site = data / "browser-profile" / "Default" / "IndexedDB"
    site = site / f"https_www.{SITE}.example_0.indexeddb.leveldb"
    site.mkdir(parents=True)
    (site / "000003.log").write_bytes(b"s" * 40)
    (data / "browser-profile" / "Local State").write_bytes(b"l" * 2)
    (data / "worktrees" / "aaa-first").mkdir(parents=True)
    (data / "worktrees" / "aaa-first" / "one.txt").write_bytes(b"o" * 7)
    tree = data / "worktrees" / WORKTREE_FOLDER / "src"
    tree.mkdir(parents=True)
    (tree / WORKTREE_FILE).write_bytes(b"z" * 1000)
    (tree.parent / "README.md").write_bytes(b"r" * 24)
    logs = data / "logs"
    logs.mkdir()
    lines = [_log_line(n) for n in range(LOG_LINES)]
    lines[-3] = json.dumps({"level": "INFO", "message": f"leaked Authorization: {API_KEY}"})
    lines[-5] = _rejected_chat_line()
    (logs / "tstd.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (logs / "tstd.stderr.log").write_text("started\n", encoding="utf-8")
    fleet = Fleet(monkeypatch)
    try:
        yield await fleet.start(data)
    finally:
        await fleet.close()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / WORKSPACE_NAME
    memory = folder / ".tst" / "memory"
    memory.mkdir(parents=True)
    (memory / "MEMORY.md").write_text(f"- {MEMORY} {API_KEY}\n", encoding="utf-8")
    return folder


async def _plan(ws: Any) -> dict[str, Any]:
    plan = await ask(ws, {"type": "plan_support_bundle"}, "support_bundle_plan")
    assert plan["type"] == "support_bundle_plan", plan
    return plan


async def _plan_and_save(daemon: Daemon) -> tuple[dict[str, Any], dict[str, Any]]:
    async with window(daemon) as ws:
        plan = await _plan(ws)
        frame = {"type": "save_support_bundle", "plan_id": plan["plan_id"]}
        saved = await ask(ws, frame, "support_bundle_saved")
    assert saved["type"] == "support_bundle_saved", saved
    return plan, saved


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _json(members: dict[str, bytes], name: str) -> Any:
    return json.loads(members[name].decode("utf-8"))


def _size(path: Path) -> int:
    """Sync on purpose: blocking file calls do not belong in an async body (ASYNC240)."""
    return path.stat().st_size


def _empty(folder: Path) -> bool:
    return not folder.exists() or not any(folder.iterdir())


def _secret_files(data: Path) -> list[str]:
    """What the data folder holds that is a key or a token, by its exact text."""
    found = []
    for name in ("audit.key", "remote-token"):
        path = data / name
        if path.is_file():
            found.extend(t for t in path.read_text(encoding="utf-8").split() if len(t) >= 8)
    return found


# ── what it holds ─────────────────────────────────────────────────────────


async def test_the_plan_names_each_entry_and_the_zip_holds_exactly_those_bytes(
    daemon: Daemon,
) -> None:
    plan, saved = await _plan_and_save(daemon)
    assert [e["name"] for e in plan["entries"]] == ENTRY_NAMES
    assert all(e["what"] for e in plan["entries"])
    path = Path(saved["path"])
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
    assert [i.filename for i in infos] == ENTRY_NAMES
    assert {i.filename: i.file_size for i in infos} == {
        e["name"]: e["size_bytes"] for e in plan["entries"]
    }
    assert saved["size_bytes"] == _size(path)


async def test_the_zip_holds_doctor_versions_stamp_chain_and_listing(daemon: Daemon) -> None:
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))

    doctor = _json(members, "doctor.json")
    names = [check["name"] for check in doctor]
    assert names[0] == "daemon" and "audit" in " ".join(names)
    assert all({"name", "status", "detail"} <= set(check) for check in doctor)

    versions = _json(members, "versions.json")
    assert versions["tst_desk"] == daemon._version()
    assert versions["python"] == sys.version and versions["os"]
    assert versions["data_format"] >= 1 and versions["protocol"] >= 1

    stamp = _json(members, "data_version.json")
    assert stamp["stamp"]["format"] == stamp["this_build_format"]
    assert stamp["read_only"] is False

    chain = _json(members, "audit_chain.json")
    assert chain["status"] in ("ok", "unsigned", "unchecked", "broken")
    assert chain["detail"] and "rows" not in chain

    listing = {e["name"]: e for e in _json(members, "data_folder.json")}
    assert listing["audit.db"]["size_bytes"] == (daemon.data_dir / "audit.db").stat().st_size
    assert "config.yaml" in listing and "logs/tstd.log" in listing
    assert listing["sessions/planted-chat/events.jsonl"]["size_bytes"] > 0
    assert all(set(e) <= {"name", "size_bytes", "link", "files"} for e in listing.values())


async def test_the_logs_are_their_end_scrubbed_again(daemon: Daemon) -> None:
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))
    tail = members["logs/tstd.log"].decode("utf-8")
    lines = tail.splitlines()
    first_kept = LOG_LINES - LOG_TAIL_LINES
    assert len(lines) == LOG_TAIL_LINES
    assert f"entry-{first_kept:05d}" in lines[0]
    assert f"entry-{first_kept - 1:05d}" not in tail
    assert f"entry-{LOG_LINES - 1:05d}" in lines[-1]
    assert "leaked Authorization" in tail and API_KEY not in tail
    assert members["logs/tstd.stderr.log"] == b"started\n"


async def test_config_and_policy_are_there_with_their_secrets_hidden(daemon: Daemon) -> None:
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))

    config = _json(members, "config.json")
    server = config["values"]["mcp"]["servers"]["planted"]
    # A secrets map's value becomes where it lives, as Settings → Configuration shows it.
    assert server["env"] == {"SERVICE_TOKEN": "config"}
    mine = config["values"]["credentials"]["mine"]
    assert mine["name"] == "Mine" and "models.example.test" in mine["base_url"]
    assert URL_PASSWORD not in mine["base_url"]
    assert "mcp.servers.planted.env.SERVICE_TOKEN" in config["set_in_file"]

    policy = _json(members, "policy.json")
    assert policy["path"].endswith("policy.yaml") and policy["state"] == "ignored"
    assert "proxy.example.test" in policy["text"] and "deployed by IT" in policy["text"]

    every = b"".join(members.values()).decode("utf-8")
    for planted in (GITHUB_TOKEN, URL_PASSWORD, PROXY_PASSWORD, API_KEY):
        assert planted not in every


# ── what it never holds ───────────────────────────────────────────────────


async def test_no_chats_audit_rows_keys_or_memory(daemon: Daemon, workspace: Path) -> None:
    async with window(daemon) as ws:
        opened = await ask(ws, {"type": "open_workspace", "path": str(workspace)}, "session_state")
        assert opened["type"] == "session_state", opened
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))
    assert list(members) == ENTRY_NAMES
    every = b"".join(members.values()).decode("utf-8")
    secrets_here = [daemon.ws_server.token, *_secret_files(daemon.data_dir)]
    assert daemon.ws_server.token
    for planted in (CHAT, AUDIT, MEMORY, SESSION_KEY, API_KEY, *secrets_here):
        assert planted not in every, planted
    # The memory file is not in the data folder, so not even its name is listed.
    assert "MEMORY.md" not in every


# ── the file ──────────────────────────────────────────────────────────────


async def test_the_zip_is_owner_only_in_the_exports_folder(daemon: Daemon) -> None:
    _, saved = await _plan_and_save(daemon)
    path = Path(saved["path"])
    assert path.parent == daemon.data_dir / "exports"
    assert path.name.startswith("support-bundle-") and path.suffix == ".zip"
    if os.name == "posix":
        assert os.stat(path).st_mode & 0o777 == 0o600


async def test_saving_needs_the_plan_that_was_shown(daemon: Daemon) -> None:
    exports = daemon.data_dir / "exports"
    async with window(daemon) as ws:
        frame = {"type": "save_support_bundle", "plan_id": "never-planned"}
        reply = await ask(ws, frame, "support_bundle_saved")
        assert reply["type"] == "error" and reply["code"] == "support_bundle_not_planned"
        assert reply["in_reply_to"] == "save_support_bundle"
        plan = await _plan(ws)
        saved = await ask(
            ws, {"type": "save_support_bundle", "plan_id": plan["plan_id"]}, "support_bundle_saved"
        )
        assert saved["type"] == "support_bundle_saved"
        # Once saved, the same plan is not written twice.
        again = await ask(
            ws, {"type": "save_support_bundle", "plan_id": plan["plan_id"]}, "support_bundle_saved"
        )
        assert again["type"] == "error" and again["code"] == "support_bundle_not_planned"
    assert len(list(exports.iterdir())) == 1


async def test_a_phone_or_another_computer_gets_neither_verb(daemon: Daemon) -> None:
    exports = daemon.data_dir / "exports"
    phone_key = daemon.remote_devices.add("Pixel")[1]
    machine_key = daemon.remote_devices.add("other", kind="machine")[1]
    async with window(daemon) as ws:
        plan = await _plan(ws)
    frames = (
        {"type": "plan_support_bundle"},
        {"type": "save_support_bundle", "plan_id": plan["plan_id"]},
    )
    async with window(daemon, token=phone_key, path="/phone") as phone:
        for frame in frames:
            reply = await ask(phone, frame, "support_bundle_plan")
            assert reply["type"] == "error" and reply["code"] == "loopback_only", reply
            assert reply["in_reply_to"] == frame["type"]
    async with window(daemon, ["bridge"], token=machine_key, path="/phone") as other:
        for frame in frames:
            reply = await ask(other, frame, "support_bundle_plan")
            assert reply["type"] == "error" and reply["code"] == "loopback_only", reply
    assert _empty(exports)


# ── tst support-bundle ────────────────────────────────────────────────────


def _cli_args(data: Path, *extra: str) -> argparse.Namespace:
    return parse_args(["support-bundle", "--data-dir", str(data), *extra])


def test_the_cli_parses_yes_and_output(tmp_path: Path) -> None:
    args = _cli_args(tmp_path, "--yes", "-o", str(tmp_path / "b.zip"))
    assert args.command == "support-bundle" and args.yes is True
    assert args.output == tmp_path / "b.zip"
    assert _cli_args(tmp_path).yes is False


async def test_tst_support_bundle_yes_lists_then_saves_and_copies(
    daemon: Daemon, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "bundle.zip"
    args = _cli_args(daemon.data_dir, "--yes", "-o", str(out))

    async def body(ws: Any) -> int:
        return await _support_bundle(ws, args)

    assert await _with_daemon(daemon.data_dir, body) == 0
    printed = capsys.readouterr().out
    for name in ENTRY_NAMES:
        assert name in printed
    assert printed.index("doctor.json") < printed.index("Support bundle saved")
    assert list(_members(out)) == ENTRY_NAMES
    if os.name == "posix":
        assert os.stat(out).st_mode & 0o777 == 0o600
    assert len(list((daemon.data_dir / "exports").iterdir())) == 1


async def test_tst_support_bundle_will_not_prompt_without_a_terminal(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    args = _cli_args(daemon.data_dir)

    async def body(ws: Any) -> int:
        return await _support_bundle(ws, args)

    with pytest.raises(CliError) as refused:
        await _with_daemon(daemon.data_dir, body)
    assert str(refused.value) == NO_TTY
    # The list is still shown; nothing is saved.
    assert "doctor.json" in capsys.readouterr().out
    assert _empty(daemon.data_dir / "exports")


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(("answer", "saved"), [("n", False), ("y", True)])
async def test_tst_support_bundle_asks_on_a_terminal(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch, answer: str, saved: bool
) -> None:
    monkeypatch.setattr(sys, "stdin", _Terminal())
    asked: list[str] = []

    def fake_input(prompt: str) -> str:
        asked.append(prompt)
        return answer

    monkeypatch.setattr("builtins.input", fake_input)
    args = _cli_args(daemon.data_dir)

    async def body(ws: Any) -> int:
        return await _support_bundle(ws, args)

    assert await _with_daemon(daemon.data_dir, body) == (0 if saved else 1)
    assert asked == ["Save this support bundle? [y/N] "]
    assert _empty(daemon.data_dir / "exports") is not saved


# ── the pieces ────────────────────────────────────────────────────────────


def test_log_tail_reads_across_chunks(tmp_path: Path) -> None:
    path = tmp_path / "big.log"
    path.write_text("".join(f"{'x' * 200} {n}\n" for n in range(3000)), encoding="utf-8")
    tail = log_tail(path, 1000).splitlines()
    assert len(tail) == 1000 and tail[0].endswith(" 2000") and tail[-1].endswith(" 2999")
    short = tmp_path / "short.log"
    short.write_text("one\ntwo", encoding="utf-8")
    assert log_tail(short, 1000) == "one\ntwo"


# ── review round 1 ────────────────────────────────────────────────────────


async def test_a_file_name_that_is_not_utf8_is_listed_escaped(daemon: Daemon) -> None:
    if sys.platform != "linux":
        pytest.skip("only Linux keeps a file name that is not UTF-8 as its bytes")
    _write_bytes_name(daemon.data_dir, b"caf\xe9.txt", b"12345")
    _, saved = await _plan_and_save(daemon)
    listing = {e["name"]: e for e in _json(_members(Path(saved["path"])), "data_folder.json")}
    assert listing["caf\\xe9.txt"]["size_bytes"] == 5


def _write_bytes_name(folder: Path, name: bytes, data: bytes) -> None:
    fd = os.open(os.path.join(os.fsencode(folder), name), os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


async def test_an_unexpected_failure_is_a_plain_refusal(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**_kwargs: object) -> None:
        raise UnicodeEncodeError("utf-8", "x", 0, 1, "surrogates not allowed")

    monkeypatch.setattr(support_bundle, "build", broken)
    async with window(daemon) as ws:
        reply = await ask(ws, {"type": "plan_support_bundle"}, "support_bundle_plan")
    assert reply["type"] == "error" and reply["code"] == "support_bundle_failed", reply
    assert reply["in_reply_to"] == "plan_support_bundle"
    assert "could not be put together (UnicodeEncodeError)" in reply["message"]


async def test_a_rejected_chat_line_in_the_log_shows_no_chat_text(daemon: Daemon) -> None:
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))
    tail = members["logs/tstd.log"].decode("utf-8")
    assert "unreadable session event kept as a placeholder" in tail
    assert "input_value=[hidden], input_type=dict" in tail
    assert CHAT_PHRASE not in b"".join(members.values()).decode("utf-8")
    # tstd.log itself is not changed.
    assert CHAT_PHRASE in _text(daemon.data_dir / "logs" / "tstd.log")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_input_values_are_hidden_to_their_input_type_or_the_line_end() -> None:
    text = (
        "a [type=missing, input_value={'content': 'hi, there'}, input_type=dict]\nb input_value='x"
    )
    assert hide_input_values(text) == (
        "a [type=missing, input_value=[hidden], input_type=dict]\nb input_value=[hidden]"
    )


async def test_artifacts_and_worktrees_are_a_count_and_a_size(daemon: Daemon) -> None:
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))
    listing = {e["name"]: e for e in _json(members, "data_folder.json")}
    assert listing["sessions/planted-chat/artifacts"] == {
        "name": "sessions/planted-chat/artifacts",
        "files": 2,
        "size_bytes": 320,
    }
    # Numbered in sorted order, never named: "aaa-first" is 1, the planted folder 2.
    assert listing["worktrees/1"] == {"name": "worktrees/1", "files": 1, "size_bytes": 7}
    assert listing["worktrees/2"] == {"name": "worktrees/2", "files": 2, "size_bytes": 1024}
    assert [n for n in listing if n.startswith("worktrees/")] == ["worktrees/1", "worktrees/2"]
    assert not any(name.startswith("sessions/planted-chat/artifacts/") for name in listing)
    every = b"".join(members.values()).decode("utf-8")
    assert ARTIFACT_NAME not in every and WORKTREE_FILE not in every
    assert WORKTREE_FOLDER not in every and "aaa-first" not in every
    assert "Dana-Levi" not in every


async def test_doctor_names_no_device_and_no_workspace(daemon: Daemon, workspace: Path) -> None:
    summary, _key = daemon.remote_devices.add(DEVICE_NAME)
    daemon.device_trust.grant(summary.id)
    async with window(daemon) as ws:
        opened = await ask(ws, {"type": "open_workspace", "path": str(workspace)}, "session_state")
        assert opened["type"] == "session_state", opened
        # The window's own Doctor still names both.
        report = await ask(ws, {"type": "run_diagnostics"}, "diagnostics_report")
    assert DEVICE_NAME in json.dumps(report) and WORKSPACE_NAME in json.dumps(report)
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))
    rows = {row["name"]: row for row in _json(members, "doctor.json")}
    assert rows["workspace"] == {
        "name": "workspace",
        "status": "ok",
        "detail": "a workspace is open and writable",
        "fix": None,
    }
    assert "device_full_trust" not in rows
    every = b"".join(members.values()).decode("utf-8")
    assert DEVICE_NAME not in every and WORKSPACE_NAME not in every


async def test_tst_support_bundle_names_the_saved_zip_when_the_copy_fails(
    daemon: Daemon, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "no-such-folder" / "bundle.zip"
    args = _cli_args(daemon.data_dir, "--yes", "-o", str(out))

    async def body(ws: Any) -> int:
        return await _support_bundle(ws, args)

    assert await _with_daemon(daemon.data_dir, body) == 1
    printed = capsys.readouterr()
    saved = _listdir(daemon.data_dir / "exports")
    assert len(saved) == 1
    assert "Support bundle saved" in printed.out and str(saved[0]) in printed.out
    assert "could not copy" in printed.err and str(out) in printed.err


def _listdir(folder: Path) -> list[Path]:
    return list(folder.iterdir())


# ── review round 2 ────────────────────────────────────────────────────────


async def test_the_browser_profile_is_a_count_and_a_size(daemon: Daemon) -> None:
    _, saved = await _plan_and_save(daemon)
    members = _members(Path(saved["path"]))
    listing = {e["name"]: e for e in _json(members, "data_folder.json")}
    assert listing["browser-profile"] == {"name": "browser-profile", "files": 2, "size_bytes": 42}
    assert not any(name.startswith("browser-profile/") for name in listing)
    every = b"".join(members.values()).decode("utf-8")
    assert SITE not in every and "IndexedDB" not in every


def test_undo_is_a_count_and_a_size(tmp_path: Path) -> None:
    kept = tmp_path / "undo" / "a-project" / "files"
    kept.mkdir(parents=True)
    (kept / "one").write_bytes(b"1" * 7)
    (kept / "two").write_bytes(b"2" * 5)
    assert folder_listing(tmp_path) == [{"name": "undo", "files": 2, "size_bytes": 12}]


def test_the_agents_chrome_is_a_count_and_a_size(tmp_path: Path) -> None:
    """Its profile lies there while it runs, and after a kill until the next start (TD-5591)."""
    site = tmp_path / "browser-run" / "run-x" / "profile" / f"https_www.{SITE}.example_0"
    site.mkdir(parents=True)
    (site / "000003.log").write_bytes(b"s" * 40)
    assert folder_listing(tmp_path) == [{"name": "browser-run", "files": 1, "size_bytes": 40}]


def _doctor(workspace: Path, *rows: tuple[str, str, str]) -> list[dict[str, Any]]:
    checks = [DiagnosticCheck(name=n, status=st, detail=d) for n, st, d in rows]  # type: ignore[arg-type]
    entry = doctor_entry(DiagnosticsReport(checks=checks), workspace)
    return [row["detail"] for row in json.loads(entry.data.decode("utf-8"))]


def test_the_workspace_path_is_replaced_only_where_it_ends() -> None:
    details = _doctor(
        Path("/x/proj"),
        ("steering", "ok", "read /x/proj/AGENTS.md; /x/project2 is another folder"),
        ("skills", "warn", "nothing in '/x/proj'"),
        ("git", "ok", "found in /x/proj."),
    )
    assert details == [
        "read the open workspace/AGENTS.md; /x/project2 is another folder",
        "nothing in 'the open workspace'",
        "found in the open workspace.",
    ]


def test_a_common_word_folder_name_changes_no_other_wording() -> None:
    details = _doctor(
        Path("/x/skills"),
        ("workspace", "fail", "skills is not writable: Permission denied"),
        ("skills", "ok", "3 skills loaded from .tst/skills; skills are on"),
        ("steering", "warn", "skills/AGENTS.md is long; see 'skills'"),
    )
    assert details == [
        "the open workspace is not writable: Permission denied",
        "3 skills loaded from .tst/skills; skills are on",
        "the open workspace/AGENTS.md is long; see 'the open workspace'",
    ]
