"""The daemon log holds no URL query, no URL credential, and is owner-only (LIVE2-01, LIVE-08).

On the real install the log held 3,245 httpx lines: every web search's
words, fetched page addresses with their parameters, and the LAN and tailnet
addresses of the user's model servers. httpx and httpcore are capped at
WARNING, the app logs a request as method, host and path, query strings are
cut from every log line, user info is redacted on every output path, and the
log file is 0600.
"""

from __future__ import annotations

import json
import logging
import stat
from pathlib import Path

import httpx
import pytest

from tstd.audit import AuditStore
from tstd.logging import (
    _SCRUB_VERSION,
    LOG_FILE_NAME,
    QUERY_REMOVED,
    REDACTED,
    redact_secrets,
    setup_logging,
    strip_url_queries,
)
from tstd.net_log import REQUEST_HOOKS, request_line


@pytest.fixture
def log_file(tmp_path: Path) -> Path:
    setup_logging(level="INFO", log_dir=tmp_path)
    yield tmp_path / LOG_FILE_NAME
    root = logging.getLogger()
    for handler in list(root.handlers):
        handler.close()
        root.removeHandler(handler)


def _lines(path: Path) -> list[dict[str, object]]:
    for handler in logging.getLogger().handlers:
        handler.flush()
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_httpx_and_httpcore_say_nothing_below_warning(log_file: Path) -> None:
    logging.getLogger("httpx").info("HTTP Request: GET https://search.example/?q=my+words")
    logging.getLogger("httpcore.http11").debug("send_request_headers")
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    assert not any("my+words" in json.dumps(line) for line in _lines(log_file))


async def test_a_request_is_logged_by_its_host_class(log_file: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), event_hooks=REQUEST_HOOKS
    ) as client:
        await client.get("https://me:hunter2@search.example:8443/find?q=private+words#frag")
    assert seen  # the request itself is unchanged
    [line] = [x for x in _lines(log_file) if x["message"] == "http request"]
    assert line["method"] == "GET"
    assert line["to"] == "internet"
    text = json.dumps(_lines(log_file))
    assert "private" not in text and "hunter2" not in text
    assert "search.example" not in text and "/find" not in text


def test_any_log_line_loses_its_url_queries(log_file: Path) -> None:
    log = logging.getLogger("tstd.example")
    log.info(
        "fetched https://docs.example/share?token=abc&u=1 then http://10.0.0.5:8000/v1?x=2",
        extra={"extra_fields": {"url": "https://a.example/p?q=secret", "n": 3}},
    )
    [line] = [x for x in _lines(log_file) if x["logger"] == "tstd.example"]
    # The audit of 0.5.8: a URL in a log line keeps only its host class.
    assert line["message"] == "fetched https://[internet] then http://[lan]"
    assert line["url"] == "https://[internet]" and line["n"] == 3


def test_user_info_is_redacted_everywhere_but_queries_only_in_the_log() -> None:
    assert redact_secrets("clone https://user:pass@git.example/r.git") == (
        f"clone https://user:{REDACTED}@git.example/r.git"
    )
    assert redact_secrets("https://tok123@host.example/") == f"https://{REDACTED}@host.example/"
    # What the agent reads keeps its links whole.
    assert redact_secrets("https://www.example.com/watch?v=abc") == (
        "https://www.example.com/watch?v=abc"
    )
    assert strip_url_queries("see https://x.example/a?b=c.") == (
        f"see https://x.example/a{QUERY_REMOVED}"
    )
    assert strip_url_queries("no url here?q=1") == "no url here?q=1"


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("http://127.0.0.1:11434/v1/chat?x=1", "local"),
        ("http://localhost:8080/v1", "local"),
        ("http://192.168.1.20:8000/v1/chat", "lan"),
        ("http://10.0.0.5/v1", "lan"),
        ("http://gpu-box.local:8000/v1", "lan"),
        ("http://100.86.1.2:8000/v1/share/SECRET-TOKEN/chat", "tailnet"),
        ("https://box.tail1234.ts.net/v1", "tailnet"),
        ("https://search.example.com/q?query=private+words", "internet"),
    ],
)
def test_a_request_is_logged_by_host_class_only(url: str, kind: str) -> None:
    # The audit of 0.5.8: the line held host, port and path.
    assert request_line(httpx.URL(url)) == kind


def test_a_configured_keys_host_is_logged_by_the_keys_name() -> None:
    from tstd.net_log import name_hosts

    name_hosts({"models.example.com": "Example AI"})
    try:
        assert request_line(httpx.URL("https://models.example.com/v1/chat")) == "Example AI"
        assert request_line(httpx.URL("https://other.example.com/v1")) == "internet"
    finally:
        name_hosts({})


def test_an_older_builds_logs_are_cleaned_once_and_made_owner_only(tmp_path: Path) -> None:
    import json as _json
    import os
    import time

    from tstd.logging import scrub_old_logs

    old_http = _json.dumps(
        {
            "logger": "tstd.http",
            "message": "http request",
            "method": "POST",
            "url": "http://192.168.1.20:8000/v1/share/SECRET-TOKEN/chat",
        }
    )
    httpx_line = _json.dumps(
        {"logger": "httpx", "message": "HTTP Request: GET https://x.example/?q=words"}
    )
    other = _json.dumps({"logger": "tstd.loop", "message": "fetched https://x.example/a?q=private"})
    for name in ("tstd.log", "tstd.log.1", "tstd.log.2"):
        path = tmp_path / name
        path.write_text("\n".join([old_http, httpx_line, other]) + "\n", encoding="utf-8")
        os.chmod(path, 0o644)
    scrub_old_logs(tmp_path)
    for _ in range(100):
        marker = tmp_path / ".scrubbed"
        if marker.exists() and marker.read_text(encoding="utf-8") == _SCRUB_VERSION:
            break
        time.sleep(0.05)
    for name in ("tstd.log", "tstd.log.1", "tstd.log.2"):
        path = tmp_path / name
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        text = path.read_text(encoding="utf-8")
        assert "192.168.1.20" not in text and "SECRET-TOKEN" not in text
        assert '"logger": "httpx"' not in text
        assert "q=private" not in text
        lines = [_json.loads(line) for line in text.splitlines()]
        assert lines[0]["to"] == "lan"


def test_the_log_and_the_audit_database_are_owner_only(log_file: Path, tmp_path: Path) -> None:
    logging.getLogger("tstd.example").info("hello")
    _lines(log_file)
    assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
    store = AuditStore(tmp_path / "audit.db")
    try:
        assert stat.S_IMODE((tmp_path / "audit.db").stat().st_mode) == 0o600
    finally:
        store.close()


@pytest.mark.parametrize(
    ("field", "value", "kind"),
    [
        ("base_url", "http://192.168.1.20:8000/v1", "lan"),
        ("endpoint", "http://100.86.1.2:8000/v1", "tailnet"),
        ("host", "gpu-box:8000", "lan"),
        ("from_host", "[fd7a:115c:a1e0::5]:8000", "tailnet"),
        ("to_host", "models.example.com", "internet"),
    ],
)
def test_an_address_field_is_logged_by_class(
    log_file: Path, field: str, value: str, kind: str
) -> None:
    logging.getLogger("tstd.example").info("sent", extra={"extra_fields": {field: value}})
    [line] = [x for x in _lines(log_file) if x["logger"] == "tstd.example"]
    assert line[field] == kind


def test_an_exception_carrying_a_url_is_logged_without_it(log_file: Path) -> None:
    try:
        raise RuntimeError("Server error for url 'http://192.168.1.20:8000/v1/share/TOKEN/x'")
    except RuntimeError:
        logging.getLogger("tstd.example").exception("embed failed")
    text = json.dumps(_lines(log_file))
    assert "192.168.1.20" not in text and "TOKEN" not in text


def test_the_live_log_is_rolled_over_and_cleaned_once_the_daemon_owns_the_folder(
    tmp_path: Path,
) -> None:
    import json as _json
    import time

    from tstd.logging import scrub_old_logs, setup_logging

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    old = _json.dumps(
        {
            "logger": "tstd.http",
            "message": "http request",
            "method": "POST",
            "url": "http://192.168.1.20:8000/v1/share/OLD-TOKEN/chat",
        }
    )
    (log_dir / "tstd.log").write_text(old + "\n", encoding="utf-8")
    (log_dir / "tstd.stderr.log.1").write_text(
        "GET http://10.0.0.9/p?k=v SECRET-PATH\n", encoding="utf-8"
    )
    setup_logging(log_dir=log_dir, log_to_stdout=False)
    scrub_old_logs(log_dir)
    logging.getLogger("tstd.example").info("after")
    marker = log_dir / ".scrubbed"
    for _ in range(100):
        if marker.exists() and marker.read_text(encoding="utf-8") == _SCRUB_VERSION:
            break
        time.sleep(0.05)
    assert marker.read_text(encoding="utf-8") == _SCRUB_VERSION
    everything = "".join(p.read_text(encoding="utf-8") for p in log_dir.glob("tstd*"))
    assert "OLD-TOKEN" not in everything and "192.168.1.20" not in everything
    assert "10.0.0.9" not in everything
    assert "after" in (log_dir / "tstd.log").read_text(encoding="utf-8")


def test_a_file_that_cannot_be_cleaned_does_not_roll_the_log_over_every_start(
    tmp_path: Path,
) -> None:
    from tstd.logging import scrub_old_logs, setup_logging

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "tstd.log").write_text('{"logger": "x", "message": "old"}\n', encoding="utf-8")
    setup_logging(log_dir=log_dir, log_to_stdout=False)
    (log_dir / ".scrubbed").write_text(f"rolled-{_SCRUB_VERSION}", encoding="utf-8")
    logging.getLogger("tstd.example").info("live line")
    scrub_old_logs(log_dir)
    # Already rolled for this version: the live file is left alone.
    assert "live line" in (log_dir / "tstd.log").read_text(encoding="utf-8")
