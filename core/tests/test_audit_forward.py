"""TD-5422: the audit log forwarded with no server (ENTERPRISE-02).

``audit.forward: off | jsonl | oslog``, off by default: a rotating 0600
``audit.jsonl`` of redacted rows with their row hashes, or the OS log.
Nothing is sent over the network.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import stat
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.audit_chain_helpers import fill
from tstd import audit_forward, audit_forward_os
from tstd import config as config_module
from tstd.audit import AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_forward import JSONL_NAME, AuditForward, record
from tstd.audit_forward_os import SYSLOG_IDENT, SYSLOG_PRI, EventLog
from tstd.audit_hash import row_hash
from tstd.audit_insert import Committed
from tstd.audit_schema import CHAIN_COLUMNS, DATA_COLUMNS
from tstd.config import ConfigError, ModelConfig, config_from_data, default_config_yaml, load_config
from tstd.logging import redact_structure

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and UNIX sockets")
SECRET = "sk-proj-td5422abcdefghijklmnopqrstuvwxyz0123456789"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path


def _store(folder: Path, mode: str) -> tuple[AuditStore, AuditForward]:
    store = AuditStore(folder / "audit.db")
    forward = AuditForward(folder, mode)
    store.set_forward(forward)
    return store, forward


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _stored(store: AuditStore) -> dict[tuple[str, int], dict[str, Any]]:
    """Every chained row of audit.db, by (table, rowid): data and chain columns."""
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for table in CHAINED_TABLES:
        cols = (*DATA_COLUMNS[table], *CHAIN_COLUMNS)
        for raw in store._conn.execute(f"SELECT rowid, {', '.join(cols)} FROM {table}"):
            out[(table, raw[0])] = dict(zip(cols, raw[1:], strict=True))
    return out


@pytest.fixture
def log_socket() -> Iterator[tuple[Path, socket.socket]]:
    """A UNIX datagram socket standing in for the local syslog socket.

    Made in a short folder: a UNIX socket path is limited to about 100 bytes.
    """
    short = Path(tempfile.mkdtemp(prefix="tsl", dir="/tmp"))
    path = short / "log"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(str(path))
    server.settimeout(2)
    try:
        yield path, server
    finally:
        server.close()
        shutil.rmtree(short, ignore_errors=True)


def _received(server: socket.socket) -> list[bytes]:
    server.setblocking(False)
    got: list[bytes] = []
    while True:
        try:
            got.append(server.recv(1 << 20))
        except BlockingIOError:
            return got


# ── Off by default ─────────────────────────────────────────────────────


def test_off_by_default_writes_no_file_and_no_os_log_entry(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ModelConfig().audit.forward == "off"
    shipped = config_from_data(yaml.safe_load(default_config_yaml()), Path("config.yaml"))
    assert shipped.audit.forward == "off"

    def no_os_log() -> Any:
        raise AssertionError("the OS log was opened while audit.forward is off")

    monkeypatch.setattr(audit_forward, "open_os_log", no_os_log)
    store = AuditStore(folder / "audit.db")
    forward = AuditForward(folder)
    store.set_forward(forward)
    fill(store)
    store.close()
    assert forward.mode == "off" and forward.failed == 0
    assert not list(folder.glob(f"{JSONL_NAME}*"))


# ── jsonl ──────────────────────────────────────────────────────────────


def test_jsonl_rows_are_the_stored_rows_redacted_with_hashes_that_verify(folder: Path) -> None:
    store, forward = _store(folder, "jsonl")
    fill(store)
    lines = _lines(folder / JSONL_NAME)
    stored = _stored(store)
    assert store.verify_chain().first_bad is None
    # Every row once, in the order written.
    assert sorted((ln["table"], ln["rowid"]) for ln in lines) == sorted(stored)
    heads: dict[str, str] = {}
    for ln in lines:
        row = stored[(ln["table"], ln["rowid"])]
        data = {c: row[c] for c in DATA_COLUMNS[ln["table"]]}
        assert ln["row"] == redact_structure(data)
        for col in CHAIN_COLUMNS:
            assert ln[col] == row[col], (ln["table"], col)
        assert ln["redacted"] is False
        # The line checks on its own: its hash is over its own row.
        assert ln["row_hash"] == row_hash(ln["prev_hash"], ln["rowid"], ln["row"])
        # And it links to the line before it from the same table.
        if ln["table"] in heads:
            assert ln["prev_hash"] == heads[ln["table"]]
        heads[ln["table"]] = ln["row_hash"]
    assert forward.failed == 0
    store.close()


def test_a_secret_is_redacted_and_the_hash_is_still_the_stored_one(folder: Path) -> None:
    store, _ = _store(folder, "jsonl")
    store.append_session("s1", "/ws", started_at=1000)
    # Written below the store's own scrub, as a row a hand could store.
    with store._chain.transaction() as tx:
        rowid = tx.insert(
            "decisions",
            {"session_id": "s1", "decision_class": "B", "what": f"key {SECRET}", "why": "w"}
            | {"commit_sha": None, "ts": 1001.0, "worker_id": None, "parent_call_id": None},
        )
    text = (folder / JSONL_NAME).read_text(encoding="utf-8")
    assert SECRET not in text
    (line,) = [ln for ln in _lines(folder / JSONL_NAME) if ln["table"] == "decisions"]
    stored = _stored(store)[("decisions", rowid)]
    assert stored["what"] == f"key {SECRET}", "audit.db holds what was written"
    assert line["redacted"] is True and "[REDACTED]" in line["row"]["what"]
    assert line["row_hash"] == stored["row_hash"] and line["prev_hash"] == stored["prev_hash"]
    assert store.verify_chain().first_bad is None
    store.close()


def test_a_blob_is_forwarded_as_the_row_hash_writes_it() -> None:
    row = Committed("t", 3, {"a": b"\x00\xff", "prev_hash": "p", "row_hash": "h"})
    assert record(row)["row"] == {"a": {"blob": "00ff"}}
    assert row_hash("p", 3, record(row)["row"]) == row_hash("p", 3, {"a": b"\x00\xff"})


def test_a_rolled_back_write_forwards_nothing(folder: Path) -> None:
    store, _ = _store(folder, "jsonl")
    store.append_session("s1", "/ws", started_at=1000)
    before = (folder / JSONL_NAME).read_bytes()
    with pytest.raises(RuntimeError), store._chain.transaction() as tx:
        tx.insert(
            "turns",
            {"session_id": "s1", "turn_index": 1, "tier": "brain", "tokens": 1, "cost": 0.0}
            | {"duration": 1.0, "ts": 1001.0},
        )
        raise RuntimeError("the write fails after its insert")
    assert (folder / JSONL_NAME).read_bytes() == before
    store.close()


@posix_only
def test_the_file_is_0600_on_create_after_rotation_and_when_found_wider(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = os.umask(0o022)
    try:
        monkeypatch.setattr(audit_forward, "ROTATE_BYTES", 1500)
        store, forward = _store(folder, "jsonl")
        store.append_session("s1", "/ws", started_at=1000)
        assert stat.S_IMODE((folder / JSONL_NAME).stat().st_mode) == 0o600
        fill(store)
        assert (folder / f"{JSONL_NAME}.1").exists(), "it rotated"
        for path in folder.glob(f"{JSONL_NAME}*"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name
        os.chmod(folder / JSONL_NAME, 0o644)
        store.append_decision("s1", "B", "read", "w", None, ts=2000)
        assert stat.S_IMODE((folder / JSONL_NAME).stat().st_mode) == 0o600
        assert forward.failed == 0
        store.close()
    finally:
        os.umask(old)


@pytest.mark.parametrize("keep", [audit_forward.KEEP_ROTATED, 3])
def test_rotation_keeps_n_files_and_loses_no_line_it_keeps(
    folder: Path, monkeypatch: pytest.MonkeyPatch, keep: int
) -> None:
    monkeypatch.setattr(audit_forward, "ROTATE_BYTES", 800)
    monkeypatch.setattr(audit_forward, "KEEP_ROTATED", keep)
    store, forward = _store(folder, "jsonl")
    store.append_session("s1", "/ws", started_at=1000)
    for i in range(60):
        store.append_decision("s1", "B", f"decision {i}", "why", None, ts=1000 + i)
    names = sorted(p.name for p in folder.glob(f"{JSONL_NAME}*"))
    assert names == sorted([JSONL_NAME, *(f"{JSONL_NAME}.{n}" for n in range(1, keep + 1))])
    kept: list[dict[str, Any]] = []
    for n in range(keep, 0, -1):
        part = folder / f"{JSONL_NAME}.{n}"
        assert part.stat().st_size <= 800
        kept += _lines(part)
    kept += _lines(folder / JSONL_NAME)
    whats = [ln["row"]["what"] for ln in kept if ln["table"] == "decisions"]
    # The newest rows, whole and in order, ending with the last one written.
    assert whats == [f"decision {i}" for i in range(60 - len(whats), 60)]
    assert forward.failed == 0
    store.close()


# ── oslog ──────────────────────────────────────────────────────────────


@posix_only
def test_oslog_writes_one_entry_per_row_with_its_hash_on_the_local_socket(
    folder: Path, monkeypatch: pytest.MonkeyPatch, log_socket: tuple[Path, socket.socket]
) -> None:
    path, server = log_socket
    monkeypatch.setattr(audit_forward_os, "syslog_socket_path", lambda: path)
    store, forward = _store(folder, "oslog")
    fill(store)
    got = _received(server)
    stored = _stored(store)
    assert len(got) == len(stored), "one entry per row"
    prefix = f"<{SYSLOG_PRI}>{SYSLOG_IDENT}[{os.getpid()}]: ".encode()
    seen = set()
    for entry in got:
        assert entry.startswith(prefix)
        body = json.loads(entry[len(prefix) :].decode("utf-8"))
        row = stored[(body["table"], body["rowid"])]
        assert body["row_hash"] == row["row_hash"] and body["prev_hash"] == row["prev_hash"]
        assert body["row"] == redact_structure({c: row[c] for c in DATA_COLUMNS[body["table"]]})
        seen.add((body["table"], body["rowid"]))
    assert seen == set(stored)
    assert not list(folder.glob(f"{JSONL_NAME}*")), "oslog writes no file"
    assert forward.failed == 0
    forward.close()
    store.close()


class _FakeEventLog:
    """advapi32's three calls, recorded."""

    def __init__(self, refuse: bool = False) -> None:
        self.refuse = refuse
        self.sources: list[str] = []
        self.reports: list[str] = []
        self.closed = 0

    def register(self, source: str) -> int:
        self.sources.append(source)
        return 7

    def report(self, handle: int, text: str) -> bool:
        assert handle == 7
        if self.refuse:
            return False
        self.reports.append(text)
        return True

    def deregister(self, handle: int) -> None:
        self.closed += 1

    def last_error(self) -> OSError:
        return OSError(1784, "the event log refused it")


def test_on_windows_each_row_is_one_event_log_entry(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = _FakeEventLog()
    monkeypatch.setattr(audit_forward, "open_os_log", lambda: EventLog(api))
    store, forward = _store(folder, "oslog")
    fill(store)
    stored = _stored(store)
    assert api.sources == ["TST Desk"]
    assert len(api.reports) == len(stored)
    for text in api.reports:
        body = json.loads(text)
        assert body["row_hash"] == stored[(body["table"], body["rowid"])]["row_hash"]
    forward.close()
    assert api.closed == 1 and forward.failed == 0
    store.close()


@pytest.mark.skipif(sys.platform != "win32", reason="the real Windows event log")
def test_the_real_windows_event_log_takes_an_entry() -> None:
    log = audit_forward_os.open_os_log()
    try:
        log.put(json.dumps({"table": "test", "rowid": 0, "row_hash": "0" * 64}))
    finally:
        log.close()


# ── A failed forward never touches the audit write ─────────────────────


def test_a_failed_forward_never_stops_the_audit_write_and_logs_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("x")
    store = AuditStore(tmp_path / "audit.db")
    forward = AuditForward(not_a_folder, "jsonl")
    store.set_forward(forward)
    with caplog.at_level(logging.INFO, logger="tstd.audit_forward"):
        fill(store)
        store.append_tool_call("s1", "c9", "shell", {"cmd": "secret-ish"}, "A", "success")
    stored = _stored(store)
    assert len(stored) == forward.failed, "every row is in audit.db, and counted not forwarded"
    assert store.verify_chain().first_bad is None
    mine = [r for r in caplog.records if r.name in ("tstd.audit_forward", "tstd.audit_chain")]
    warned = [r for r in mine if r.levelno == logging.WARNING]
    assert len(warned) == 1, "logged once while it keeps failing"
    said = json.dumps([(r.getMessage(), getattr(r, "extra_fields", {})) for r in mine])
    for value in ("secret-ish", "git log", "/ws", "s1", "c9"):
        assert value not in said, value
    assert "NotADirectoryError" in said or "FileNotFoundError" in said
    # It works again: one line saying so, and the next row is forwarded.
    caplog.clear()
    forward._folder = tmp_path / "ok"
    forward._folder.mkdir()
    with caplog.at_level(logging.INFO, logger="tstd.audit_forward"):
        store.append_decision("s1", "B", "read", "w", None, ts=3000)
    assert len(_lines(tmp_path / "ok" / JSONL_NAME)) == 1
    again = [r.getMessage() for r in caplog.records if r.name == "tstd.audit_forward"]
    assert again == ["audit forward works again"]
    store.close()


def test_no_os_log_socket_is_counted_and_the_write_stands(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_forward_os, "syslog_socket_path", lambda: folder / "no-such-log")
    if sys.platform == "win32":
        monkeypatch.setattr(audit_forward, "open_os_log", lambda: EventLog(_FakeEventLog(True)))
    store, forward = _store(folder, "oslog")
    fill(store)
    assert forward.failed == len(_stored(store)) > 0
    assert store.verify_chain().first_bad is None
    store.close()


def test_a_forward_that_raises_is_caught_by_the_chain(folder: Path) -> None:
    class Broken:
        def send(self, rows: Any) -> None:
            raise RuntimeError("a bug in a forward")

    store = AuditStore(folder / "audit.db")
    store.set_forward(Broken())
    fill(store)
    assert len(_stored(store)) > 10
    assert store.verify_chain().first_bad is None
    store.close()


def test_a_data_folder_a_newer_version_wrote_is_not_changed(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_forward, "read_only", lambda: object())
    store, forward = _store(folder, "jsonl")
    fill(store)
    assert not list(folder.glob(f"{JSONL_NAME}*"))
    assert forward.failed == len(_stored(store))
    store.close()


# ── Nothing is sent over the network ───────────────────────────────────


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Fail any IPv4 or IPv6 connect or send; record every socket family made."""
    families: list[int] = []
    inet = (socket.AF_INET, socket.AF_INET6)
    real_init = socket.socket.__init__

    def init(self: socket.socket, *args: Any, **kwargs: Any) -> None:
        real_init(self, *args, **kwargs)
        families.append(self.family)

    def refuse(name: str) -> Any:
        real = getattr(socket.socket, name)

        def call(self: socket.socket, *args: Any, **kwargs: Any) -> Any:
            if self.family in inet:
                raise AssertionError(f"socket.{name} on an IP socket")
            return real(self, *args, **kwargs)

        return call

    monkeypatch.setattr(socket.socket, "__init__", init)
    for name in ("connect", "connect_ex", "sendto", "send", "sendall", "sendmsg"):
        if hasattr(socket.socket, name):
            monkeypatch.setattr(socket.socket, name, refuse(name))

    def no_connection(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("socket.create_connection")

    monkeypatch.setattr(socket, "create_connection", no_connection)
    return families


def test_jsonl_sends_nothing_over_the_network(folder: Path, no_network: list[int]) -> None:
    store, forward = _store(folder, "jsonl")
    fill(store)
    assert forward.failed == 0 and len(_lines(folder / JSONL_NAME)) == len(_stored(store))
    assert not set(no_network) & {socket.AF_INET, socket.AF_INET6}, "no IP socket is made"
    store.close()


@posix_only
def test_oslog_sends_nothing_over_the_network(
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    log_socket: tuple[Path, socket.socket],
    no_network: list[int],
) -> None:
    path, server = log_socket
    no_network.clear()  # the stand-in's own socket
    monkeypatch.setattr(audit_forward_os, "syslog_socket_path", lambda: path)
    store, forward = _store(folder, "oslog")
    fill(store)
    assert forward.failed == 0 and len(_received(server)) == len(_stored(store))
    assert socket.AF_UNIX in no_network, "the entries went to the UNIX socket"
    assert not set(no_network) & {socket.AF_INET, socket.AF_INET6}, "no IP socket is made"
    forward.close()
    store.close()


@posix_only
def test_the_real_syslog_path_is_a_local_socket_file() -> None:
    path = audit_forward_os.syslog_socket_path()
    assert path.is_absolute() and str(path) in ("/dev/log", "/var/run/syslog")


# ── The setting ────────────────────────────────────────────────────────


def _config(tmp_path: Path, audit: Any) -> Path:
    data = yaml.safe_load(default_config_yaml())
    data["audit"] = audit
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("audit", "mode"),
    [({"forward": "jsonl"}, "jsonl"), ({"forward": "oslog"}, "oslog"), ({"forward": False}, "off")],
)
def test_each_value_loads_and_a_bare_off_is_off(tmp_path: Path, audit: Any, mode: str) -> None:
    assert load_config(_config(tmp_path, audit)).audit.forward == mode
    text = "audit:\n  forward: off\n"
    assert ModelConfig.model_validate(yaml.safe_load(text)).audit.forward == "off"


@pytest.mark.parametrize(
    ("audit", "says"),
    [
        ({"forward": "syslog"}, "audit.forward"),
        ({"forward": True}, "audit.forward"),
        ({"forward": 1}, "audit.forward"),
    ],
)
def test_a_bad_value_is_refused_as_any_other_key_is(tmp_path: Path, audit: Any, says: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(_config(tmp_path, audit))
    assert says in str(caught.value)


def test_an_unknown_audit_key_is_named_like_any_other(tmp_path: Path) -> None:
    loaded = load_config(_config(tmp_path, {"forward": "jsonl", "where": "x"}))
    assert loaded.audit.forward == "jsonl" and "audit.where" in loaded.unknown_keys


def test_settings_shows_it_with_its_choices_and_edits_it(tmp_path: Path) -> None:
    from tstd.config import ensure_user_config
    from tstd.config_editor import apply_edit, build_view
    from tstd.config_editor_checks import ConfigEditRefused
    from tstd.config_help import SECTION_TITLES
    from tstd.config_schema import editor_defs

    defs = editor_defs()
    root = {f.name: f.node for f in defs["ModelConfig"].fields}
    assert root["audit"].ref == "AuditConfig" and SECTION_TITLES["audit"] == "Audit log"
    (field,) = defs["AuditConfig"].fields
    assert field.name == "forward" and field.node.kind == "enum"
    assert field.node.choices == ["off", "jsonl", "oslog"] and field.node.default == "off"
    assert field.node.description

    path = ensure_user_config(tmp_path / "config.yaml")
    written = apply_edit(path, "set", ["audit", "forward"], "jsonl")
    assert written is not None and written.audit.forward == "jsonl"
    assert build_view(path).values["audit"]["forward"] == "jsonl"
    assert load_config(path).audit.forward == "jsonl"
    before = path.read_bytes()
    with pytest.raises(ConfigEditRefused) as caught:
        apply_edit(path, "set", ["audit", "forward"], "udp")
    assert "must be one of off, jsonl, oslog" in caught.value.message
    assert path.read_bytes() == before


def test_a_managed_policy_can_pin_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from tstd.managed_guard import locked_refusal, managed_paths
    from tstd.managed_policy import parse_policy

    where = Path("/etc/tst-desk/policy.yaml")
    text = "lock:\n  audit.forward: oslog\n"
    monkeypatch.setattr(config_module, "read_policy", lambda: parse_policy(text, where))
    data = yaml.safe_load(default_config_yaml())
    data["audit"] = {"forward": "off"}
    config = config_from_data(data, Path("config.yaml"))
    assert config.audit.forward == "oslog"
    assert config.managed_overrides == ["audit.forward"]
    assert locked_refusal(config, ["audit.forward"]) is not None
    assert ["audit", "forward"] in managed_paths(config)
    bad = parse_policy("lock:\n  audit.forward: udp\n", where)
    assert bad.broken and "audit.forward" in bad.reason


async def test_the_daemon_forwards_as_config_says_and_follows_a_reload(tmp_path: Path) -> None:
    from tstd.daemon import Daemon

    daemon = Daemon(data_dir=tmp_path)
    try:
        assert daemon.config.audit.forward == "off"
        store = daemon._open_audit()
        store.append_session("s1", "/ws", started_at=1000)
        assert not (tmp_path / JSONL_NAME).exists()
        data = yaml.safe_load(daemon.config_path.read_text(encoding="utf-8"))
        data["audit"] = {"forward": "jsonl"}
        daemon.config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
        daemon._reload_user_config()
        store.append_decision("s1", "B", "after jsonl", "w", None, ts=1001)
        data["audit"] = {"forward": "off"}
        daemon.config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
        daemon._reload_user_config()
        store.append_decision("s1", "B", "after off", "w", None, ts=1002)
        store.close()
        whats = [ln["row"].get("what") for ln in _lines(tmp_path / JSONL_NAME)]
        assert whats == ["after jsonl"]
    finally:
        await daemon._shutdown()


# ── Review of TD-5422, round 1 ─────────────────────────────────────────


def _rows(n: int, size: int) -> list[Committed]:
    return [
        Committed("decisions", i, {"what": "x" * size, "prev_hash": "p", "row_hash": f"h{i}"})
        for i in range(1, n + 1)
    ]


def _promptly(work: Any, seconds: float = 20) -> None:
    import threading

    done = threading.Event()

    def run() -> None:
        work()
        done.set()

    threading.Thread(target=run, daemon=True).start()
    assert done.wait(seconds), "it blocked"


@posix_only
def test_a_log_reader_that_stops_reading_never_blocks_an_audit_write(
    folder: Path, monkeypatch: pytest.MonkeyPatch, log_socket: tuple[Path, socket.socket]
) -> None:
    path, _server = log_socket  # bound, never read: its queue fills
    monkeypatch.setattr(audit_forward_os, "syslog_socket_path", lambda: path)
    store, forward = _store(folder, "oslog")
    store.append_session("s1", "/ws", started_at=1000)

    def flood() -> None:
        forward.send(_rows(3000, 1000))
        store.append_decision("s1", "B", "after the queue filled", "w", None, ts=1001)
        forward.set_mode("off")

    _promptly(flood)
    assert forward.failed > 0, "a full queue fails those rows"
    assert ("decisions", 1) in _stored(store), "the audit write went through"
    store.close()


@posix_only
def test_a_fifo_at_audit_jsonl_is_refused_without_blocking(folder: Path) -> None:
    os.mkfifo(folder / JSONL_NAME)
    store, forward = _store(folder, "jsonl")
    _promptly(lambda: store.append_session("s1", "/ws", started_at=1000))
    assert forward.failed == 1
    assert stat.S_ISFIFO((folder / JSONL_NAME).lstat().st_mode)
    store.close()


def test_a_line_cut_short_is_ended_before_the_next_one(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, forward = _store(folder, "jsonl")
    store.append_session("s1", "/ws", started_at=1000)
    real = os.write
    calls = {"n": 0}

    def disk_fills(fd: int, data: Any) -> int:
        if not bytes(data[:9]).startswith(b'{"table"') and calls["n"] == 0:
            return real(fd, data)
        calls["n"] += 1
        if calls["n"] == 1:
            return real(fd, bytes(data[: len(data) // 2]))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "write", disk_fills)
    store.append_decision("s1", "B", "cut short", "w", None, ts=1001)
    monkeypatch.setattr(os, "write", real)
    assert forward.failed == 1
    store.append_decision("s1", "B", "whole", "w", None, ts=1002)
    lines = (folder / JSONL_NAME).read_text(encoding="utf-8").split("\n")
    assert lines[-1] == ""
    whole = json.loads(lines[-2])
    assert whole["row"]["what"] == "whole", "the next row is a line of its own"
    with pytest.raises(ValueError):
        json.loads(lines[-3])  # the cut line stays as it was, on its own line
    store.close()


def test_one_row_the_os_log_refuses_fails_alone(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class TooLong:
        def __init__(self) -> None:
            self.entries: list[str] = []

        def put(self, text: str) -> None:
            if len(text) > 5000:
                raise OSError(90, "Message too long")
            self.entries.append(text)

        def close(self) -> None:
            pass

    log = TooLong()
    monkeypatch.setattr(audit_forward, "open_os_log", lambda: log)
    forward = AuditForward(folder, "oslog")
    rows = [*_rows(1, 10), *_rows(1, 10000), *_rows(1, 10)]
    forward.send(rows)
    assert forward.failed == 1
    assert len(log.entries) == 2, "the rows after the long one still went"


@posix_only
def test_a_link_at_audit_jsonl_is_never_followed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "data"
    folder.mkdir()
    target = tmp_path / "elsewhere.txt"
    target.write_text("theirs\n")
    os.chmod(target, 0o644)
    (folder / JSONL_NAME).symlink_to(target)
    store, forward = _store(folder, "jsonl")
    with caplog.at_level(logging.WARNING, logger="tstd.audit_forward"):
        store.append_session("s1", "/ws", started_at=1000)
    assert forward.failed == 1
    assert target.read_text() == "theirs\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert (folder / JSONL_NAME).is_symlink()
    assert any(r.name == "tstd.audit_forward" for r in caplog.records)
    store.close()
