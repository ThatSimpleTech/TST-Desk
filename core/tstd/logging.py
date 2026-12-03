"""Structured JSON logging with secrets redaction.

Logs are written as newline-delimited JSON objects to a rotating file.
A logging filter redacts known credential patterns before anything is written.
"""

from __future__ import annotations

import contextlib
import json
import logging
import logging.handlers
import os
import re
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Rotating daemon log. ``--data-dir`` relocates this with the rest of that
# tree (TD-4842); the default data dir keeps today's platform path.
LOG_FILE_NAME = "tstd.log"
# Written by the host from the daemon's stderr (shell/src/daemon/log_files.rs).
STDERR_LOG_NAME = "tstd.stderr.log"

#: What each secret-shaped match becomes in every output path.
REDACTED = "[REDACTED]"

# A run after "sk-" that reads as words, not a key (TD-5160): segments
# split by "-" or "_", each a short lowercase or Title-case word with up
# to four digits after it ("v2", "api03"), a short acronym ("API") or a
# short number ("2026"), up to the end of the run. A key's random part has
# a long segment or mixed case inside one, so it never fits.
_SK_WORD = r"(?:[A-Z]?[a-z]{1,24}[0-9]{0,4}|[A-Z]{1,4}[0-9]{0,4}|[0-9]{1,8})"
_SK_WORDS = rf"{_SK_WORD}(?:[-_]+{_SK_WORD})*[-_]*(?![a-zA-Z0-9_-])"

# Patterns that must be redacted in log output (from tst-cua policy.py).
SECRET_PATTERNS: list[re.Pattern[str]] = [
    # OpenAI / OpenRouter / Anthropic key. Dashed forms (sk-or-v1-…,
    # sk-proj-…, sk-ant-…) are the shapes the shipped presets actually
    # hold. Straight after a lowercase letter (TD-5160) a match is let go
    # only when the run after "sk-" reads as words (_SK_WORDS): that is
    # "task-tool-availability" or "tst-desk-gap-audit-2026-10-14". A key
    # glued to a letter is still caught, as after an ANSI colour code
    # ("\x1b[31msk-…"), a JSON escape ("\u003esk-…") or "\nsk-…", because a
    # key's random part never reads as words. The UI belt in
    # ui/src/lib/redact.ts uses the same sk- rule (TD-5161): it also cleans
    # OS notification banners, which a person reads.
    re.compile(rf"((?:(?<![a-z])|(?!sk-{_SK_WORDS}))sk-[a-zA-Z0-9][a-zA-Z0-9_-]{{15,}})"),
    re.compile(r"(github_pat_[a-zA-Z0-9_]{36,})"),  # GitHub fine-grained PAT
    re.compile(r"(ghp_[a-zA-Z0-9]{36,})"),  # GitHub classic PAT
    re.compile(r"(ghu_[A-Za-z0-9_]{20,})"),  # GitHub user-to-server token
    re.compile(r"(ghr_[A-Za-z0-9_]{20,})"),  # GitHub refresh token
    re.compile(r"(gho_[A-Za-z0-9_]{20,})"),  # GitHub OAuth token
    re.compile(r"(ghs_[A-Za-z0-9_]{20,})"),  # GitHub server token
    re.compile(r"(AKIA[0-9A-Z]{16})"),  # AWS access key
    # SECUX-02: the whole PEM block, body and END line too; a block cut
    # short still loses everything after its BEGIN line.
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
        r"(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----|[A-Za-z0-9+/=\s]*)"
    ),
    re.compile(r"(-----BEGIN\s+(RSA |EC |DSA |OPENSSH )?PRIVATE KEY)"),  # a header alone
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe secret / restricted
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),  # Slack token
    re.compile(r"\bxapp-[0-9]-[A-Za-z0-9-]{10,}"),  # Slack app token
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),  # Google API key
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),  # GitLab personal access token
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),  # Hugging Face token
    # A JSON Web Token: three base64url parts, the first two JSON objects.
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    # The token after "Bearer " in a header (the word stays).
    re.compile(r"(?i)(?<=\bbearer )[A-Za-z0-9._~+/=-]{12,}"),
]

# SECUX-02: an env-style secret assignment, ``DB_PASSWORD=hunter2`` or
# ``API_TOKEN: "abc…"``. Only the value goes. Names must be in that shape
# (capitals, digits, underscores) so code the agent reads, such as
# ``token = get_token()``, is left alone, and a reference (``$VAR``,
# ``${VAR}``) or a call is never taken for a value.
_SECRET_ASSIGNMENT = re.compile(
    r"\b([A-Z][A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY)"
    r"[A-Z0-9_]*\s*[=:]\s*[\"']?)(?![$({\[<])([^\s\"'(){}\[\],;&]{4,})"
)

# The user info of a URL (``https://user:pass@host`` or ``https://token@host``)
# is a credential on every output path (LIVE2-01).
_URL_USERINFO = re.compile(
    # Any scheme (SECUX-02): postgres://, mongodb+srv://, redis://, amqp://
    # carry a password in a connection string just as https:// does.
    r"(?i)\b([a-z][a-z0-9+.-]{1,20}://)([^\s/?#@:\"'<>]+)(:[^\s/?#@\"'<>]*)?@"
)
# A URL's query string: search words, share links, signed parameters. Cut
# from the log only (LIVE2-01): redact_secrets also cleans what the agent
# reads, where a link without its query would be a different link.
_URL_QUERY = re.compile(r"(?i)\b((?:https?|wss?)://[^\s?#\"'<>]+)\?[^\s#\"'<>]*")
QUERY_REMOVED = "?[query removed]"


def strip_url_queries(text: str) -> str:
    """*text* with every URL's query string cut, for the log."""
    return _URL_QUERY.sub(lambda m: m.group(1) + QUERY_REMOVED, text)


# XDG leaf. The Tauri identifier is ``com.thatsimpletech.tstdesk``; a
# host that joined that name onto ``dirs::data_dir()`` split Linux GUI
# state from the CLI. Canonical name matches ``docs/configuration.md``.
LINUX_DATA_DIR_NAME = "tst-desk"
LINUX_LEGACY_DATA_DIR_NAME = "com.thatsimpletech.tstdesk"


def linux_user_data_dir(base: Path) -> Path:
    """Resolve the Linux / BSD data dir under *base*.

    If only the reverse-DNS leftover exists, rename it once. When both
    exist, the documented ``tst-desk`` tree wins and the leftover is left
    alone — do not merge two live stores.
    """
    canonical = base / LINUX_DATA_DIR_NAME
    legacy = base / LINUX_LEGACY_DATA_DIR_NAME
    if canonical.exists() or not legacy.exists():
        return canonical
    try:
        legacy.rename(canonical)
    except OSError:
        return legacy
    return canonical


def user_data_dir() -> Path:
    """Return the platform-appropriate user data directory for TST Desk."""
    system = sys.platform
    if system == "darwin":
        return Path.home() / "Library" / "Application Support" / "com.thatsimpletech.tstdesk"
    if system == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "com.thatsimpletech.tstdesk"
        return Path.home() / "AppData" / "Roaming" / "com.thatsimpletech.tstdesk"
    # Linux / BSD
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return linux_user_data_dir(base)


def log_directory(data_dir: Path) -> Path:
    """Directory that holds ``tstd.log`` for a daemon data directory."""
    return data_dir / "logs"


#: Exact secret texts this process has read or stored (TD-5110), longest
#: first. A token in an MCP server's env or header can have any shape, so
#: the patterns above may miss it; its exact text never will. Rebound as a
#: whole tuple, so a reader on another thread sees the old or the new one.
_KNOWN_SECRETS: tuple[str, ...] = ()

#: Shorter texts would also match ordinary words.
MIN_KNOWN_SECRET_CHARS = 8


def register_secret_value(value: str) -> None:
    """Scrub *value* from every output path for the life of the process.

    A header such as ``Bearer <token>`` also registers each long
    whitespace-separated part, so the bare token is caught too. Nothing is
    ever unregistered: a rotated token is still worth hiding.
    """
    global _KNOWN_SECRETS
    parts = {value.strip(), *value.split()}
    fresh = {p for p in parts if len(p) >= MIN_KNOWN_SECRET_CHARS} - set(_KNOWN_SECRETS)
    if fresh:
        _KNOWN_SECRETS = tuple(sorted({*_KNOWN_SECRETS, *fresh}, key=len, reverse=True))


def known_secrets_count() -> int:
    """How many exact secret texts are registered. It only grows (nothing is ever
    unregistered), so a cache of scrubbed text that notes it can tell when its text
    was scrubbed without a secret registered since (TD-5444)."""
    return len(_KNOWN_SECRETS)


def redact_secrets(text: str) -> str:
    """Replace known credential patterns in *text* with ``[REDACTED]``.

    This is the single redaction implementation shared by every output
    path — logs (SecretsRedactionFilter), the audit store (TD-901), and
    the event pipeline (TD-1405) — so a pattern added here protects all
    of them at once. Secrets registered with :func:`register_secret_value`
    are replaced by their exact text first.
    """
    for known in _KNOWN_SECRETS:
        if known in text:
            text = text.replace(known, REDACTED)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    text = _SECRET_ASSIGNMENT.sub(lambda m: m.group(1) + REDACTED, text)
    return _URL_USERINFO.sub(_masked_userinfo, text)


def secret_spans(text: str) -> list[tuple[int, int]]:
    """Where :func:`redact_secrets` would mask *text*, as merged (start, end) spans.

    The same patterns, found on the original text, so a caller can say how
    much each mask hides (the folder trust card, audit of 0.5.11).
    """
    found: list[tuple[int, int]] = []
    for known in _KNOWN_SECRETS:
        start = text.find(known)
        while known and start != -1:
            found.append((start, start + len(known)))
            start = text.find(known, start + len(known))
    for pattern in SECRET_PATTERNS:
        found += [m.span() for m in pattern.finditer(text)]
    found += [m.span(2) for m in _SECRET_ASSIGNMENT.finditer(text)]
    for m in _URL_USERINFO.finditer(text):
        if m.group(3) is None:
            found.append(m.span(2))
        elif len(m.group(3)) > 1:
            found.append((m.start(3) + 1, m.end(3)))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(s for s in found if s[1] > s[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _masked_userinfo(match: re.Match[str]) -> str:
    """``user:password@`` keeps the user; a bare ``token@`` is all secret."""
    scheme, user, password = match.group(1), match.group(2), match.group(3)
    if password is None:
        return f"{scheme}{REDACTED}@"
    return f"{scheme}{user}:{REDACTED}@"


# A URL, without the sentence punctuation that may follow it.
_LOG_URL = re.compile(r"(?i)\b(https?|wss?)://[^\s\"'<>]*[^\s\"'<>).,;:!?]")


def _url_class(match: re.Match[str]) -> str:
    from .net_log import host_class, named_host_labels

    try:
        host = urlsplit(match.group(0)).hostname or ""
    except ValueError:
        # Already cleaned (``http://[lan]``), or not a URL urlsplit reads.
        inner = re.match(r"(?i)[a-z]+://\[([^\]]*)\]", match.group(0))
        if inner is not None and (
            inner.group(1) in _HOST_CLASSES or inner.group(1) in named_host_labels()
        ):
            return f"{match.group(1)}://[{inner.group(1)}]"
        return f"{match.group(1)}://[internet]"
    return f"{match.group(1)}://[{host_class(host)}]"


# A host:port written without a scheme (the audit of 0.5.10, LIVE2-01): a
# dotted IPv4, a bracketed IPv6, localhost, a dotted name, or a hyphenated
# single label (``gpu-box``). A file and line (``daemon.py:605``) is not a host.
_LOG_HOST_PORT = re.compile(
    r"(?<![\w./:-])"
    r"(?P<host>(?:\d{1,3}\.){3}\d{1,3}|\[[0-9A-Fa-f:.]+\]|localhost"
    r"|[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+"
    r"|[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)"
    r":(?P<port>\d{1,5})(?![\w-]|[.:][\w\[])"
)
# An address with no port (the audit of 0.5.11): a dotted IPv4, or an IPv6
# address checked by ``ipaddress`` so a clock time is never taken for one.
_LOG_BARE_IP = re.compile(
    r"(?<![\w.:\[-])"
    r"(?P<ip>(?:[0-9A-Fa-f]{0,4}:){2,6}(?:\d{1,3}\.){3}\d{1,3}"
    r"|(?:\d{1,3}\.){3}\d{1,3}"
    r"|[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})"
    r"(?P<zone>%[\w.]+)?"
    # A full stop or colon that ends a sentence still ends the address.
    r"(?![\w\]-]|[.:][\w\[])"
)
#: Words a number follows in a log line that are never hosts.
_NOT_HOSTS = frozenset(
    {
        "pid",
        "tid",
        "port",
        "tokens",
        "token",
        "step",
        "steps",
        "size",
        "bytes",
        "count",
        "len",
        "length",
        "line",
        "offset",
        "timeout",
        "retry",
        "retries",
        "status",
        "code",
        "seq",
        "ms",
        "id",
        "n",
        "turn",
        "turns",
        "limit",
        "max",
        "min",
        "total",
        "batch",
    }
)
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_CODE_SUFFIXES = frozenset(
    {
        "py",
        "pyi",
        "rs",
        "ts",
        "js",
        "mjs",
        "svelte",
        "md",
        "json",
        "jsonl",
        "yaml",
        "yml",
        "toml",
        "txt",
        "log",
        "html",
        "css",
        "sh",
        "kt",
        "swift",
        "c",
        "h",
        "go",
        "lock",
    }
)


def _host_port_class(match: re.Match[str]) -> str:
    from .net_log import host_class

    host = match.group("host")
    port = int(match.group("port"))
    if not 0 < port < 65536:
        return match.group(0)
    if "." not in host and not (host.startswith("[") or host == "localhost"):
        # A single label is a host on a server's port (``nas:8000``, the
        # audit of 0.5.11), not a small number after a word: ``retry-after:30``.
        if port < 1024 and port not in (22, 80, 443):
            return match.group(0)
        if host.isdigit() or host.lower() in _NOT_HOSTS:
            return match.group(0)  # a clock time, ``12:30``; ``pid:12345``
    last = host.rsplit(".", 1)[-1].lower()
    if (
        "." in host
        and not _IPV4.match(host)
        and not host.startswith("[")
        and (not last.isalpha() or last in _CODE_SUFFIXES)
    ):
        # A file and line, or a version (``v0.5.10:1``): a real name ends in letters.
        return match.group(0)
    return f"[{host_class(host)}]"


def _bare_ip_class(match: re.Match[str]) -> str:
    import ipaddress

    from .net_log import host_class

    text = match.group("ip")
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return match.group(0)
    return f"[{host_class(text)}]"


def _for_log(value: Any) -> Any:
    """What a log line may hold: secrets redacted, and a URL only as its host class.

    The audit of 0.5.8: log lines and exception text still held full URLs, so
    a LAN or tailnet model server's address, or a token in a path, survived.
    """
    if isinstance(value, str):
        cleaned = _LOG_HOST_PORT.sub(
            _host_port_class, _LOG_URL.sub(_url_class, redact_secrets(value))
        )
        return _LOG_BARE_IP.sub(_bare_ip_class, cleaned)
    if isinstance(value, dict):
        return {
            _for_log(k): (
                _address_class(v) if k in _ADDRESS_FIELDS and isinstance(v, str) else _for_log(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_for_log(item) for item in value]
    return value


def redact_structure(value: Any) -> Any:
    """Recursively redact secrets in every string of a JSON-able structure.

    Keys are scrubbed as well as values — a credential used as a mapping
    key is unusual but must not reach disk either.  Shared by the audit
    store and the event-log chokepoint (TD-1405).
    """
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, Mapping):
        return {redact_structure(k): redact_structure(v) for k, v in value.items()}
    if isinstance(value, Sequence):
        return [redact_structure(item) for item in value]
    return value


class SecretsRedactionFilter(logging.Filter):
    """Redact known credential patterns from log records.

    Operates on the formatted message text so it catches secrets in any
    log field regardless of how the record was constructed.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg:
            record.msg = redact_secrets(record.msg)
        # Also redact args that are strings
        if record.args:
            args = list(record.args)
            for i, arg in enumerate(args):
                if isinstance(arg, str):
                    args[i] = redact_secrets(arg)
            record.args = tuple(args)
        return True


class JSONFormatter(logging.Formatter):
    """Format log records as JSON lines."""

    def format(self, record: logging.LogRecord) -> str:
        obj: dict[str, Any] = {
            "ts": f"{record.created:.3f}",
            "level": record.levelname,
            "logger": record.name,
            # The filter scrubs msg and string args; an arg whose str() holds
            # a secret only shows up once the message is built (TD-5110).
            "message": _for_log(record.getMessage()),
        }
        if record.exc_info and record.exc_info[0]:
            # Tracebacks can carry secrets in exception messages and local
            # variable reprs; the filter runs on msg/args before formatting,
            # so the last mile scrubs here (TD-4802).
            obj["exception"] = _for_log(self.formatException(record.exc_info))
        # Merge extra fields passed via extra={} — scrubbed for the same
        # reason: the filter never sees these values.
        for key, value in getattr(record, "extra_fields", {}).items():
            # LIVE2-01: a field naming where something was sent: its class only.
            if key in _ADDRESS_FIELDS and isinstance(value, str):
                obj[key] = _address_class(value)
            else:
                obj[key] = _for_log(value)
        return json.dumps(obj, default=str, ensure_ascii=False)


def setup_logging(
    *,
    level: str | int = "INFO",
    log_dir: Path | None = None,
    log_to_stdout: bool = True,
    max_bytes: int = 10 * 1024 * 1024,  # 10 MB
    backup_count: int = 5,
) -> logging.Logger:
    """Configure the root logger with JSON output and secrets redaction.

    Args:
        level: Log level (name or int).
        log_dir: Directory for rotating log files. Defaults to
            ``<user data dir>/logs``. The daemon passes ``<data-dir>/logs``
            so ``--data-dir`` does not leave lines in the real data dir.
        log_to_stdout: Also emit JSON lines to stdout.
        max_bytes: Max size per log file before rotation.
        backup_count: Number of rotated log files to keep.

    Returns:
        The root logger, already configured.
    """
    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)

    # TD-1102: websockets logs raw frame contents at DEBUG, and frames can
    # carry credentials (set_api_key payloads) and chat content. Redaction
    # is pattern-based, so an unusually-shaped key would survive it — cap
    # the frame logger at INFO no matter what --log-level was requested.
    logging.getLogger("websockets").setLevel(max(level, logging.INFO))
    # LIVE2-01: httpx logs every request's full URL at INFO, so the log held
    # every web search's words, every fetched address and the user's model
    # servers. Their own lines stay out; tstd.http logs host and path only.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(max(level, logging.WARNING))

    log_dir = log_dir or log_directory(user_data_dir())
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILE_NAME

    root = logging.getLogger()
    root.setLevel(level)

    # Remove any pre-existing handlers (idempotent), closing their files.
    for old in root.handlers:
        with contextlib.suppress(Exception):
            old.close()
    root.handlers.clear()

    # Rotating file handler
    file_handler = _OwnerOnlyFileHandler(
        log_file,
        maxBytes=max_bytes,
        backupCount=backup_count,
    )
    file_handler.setFormatter(JSONFormatter())
    file_handler.addFilter(SecretsRedactionFilter())
    root.addHandler(file_handler)

    # Optional stdout handler
    if log_to_stdout:
        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setFormatter(JSONFormatter())
        stdout_handler.addFilter(SecretsRedactionFilter())
        root.addHandler(stdout_handler)

    return root


# Log fields that name where something was sent: a host class only (LIVE2-01).
_ADDRESS_FIELDS = (
    "base_url",
    "endpoint",
    "host",
    "from_host",
    "to_host",
    "peer",
    "address",
    "remote",
)


_HOST_CLASSES = frozenset({"local", "lan", "tailnet", "internet"})
# A socket peer as str() wrote it: ``('100.64.1.2', 51234)``.
_PEER_TUPLE = re.compile(r"^\('(?P<host>[^']*)',\s*\d+")


def _address_class(value: str) -> str:
    from .net_log import host_class, named_host_labels

    text = value.strip()
    # Already a class, or a configured key's name: a line cleaned twice
    # (live, then at start) keeps it (review of TD-5397).
    if text in _HOST_CLASSES or text in named_host_labels():
        return text
    peer = _PEER_TUPLE.match(text)
    if peer is not None:
        return host_class(peer.group("host"))
    if "://" in text:
        return host_class(urlsplit(text).hostname or "")
    host = text.rsplit("@", 1)[-1]
    if host.startswith("["):
        host = host[1 : host.find("]")] if "]" in host else host
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host_class(host)


# Bumped when what a log line may hold gets stricter, so old files are cleaned again.
_SCRUB_VERSION = "4"
_SCRUB_MARKER = ".scrubbed"


def scrub_old_logs(log_dir: Path) -> None:
    """Make every log file owner-only, and clean what an older build wrote.

    The audit of 0.5.8: rotated files still held full request URLs and
    were not owner-only. Call it once this daemon holds the data folder's
    lock, after ``setup_logging``: the live file is rolled over (the open
    handler keeps writing to a fresh one) and every rotated file is cleaned
    in a background thread under the handler's own lock, so a rollover
    never races it. The marker is written only once every file is clean.
    """
    files = sorted(log_dir.glob(f"{LOG_FILE_NAME}*")) + sorted(log_dir.glob(f"{STDERR_LOG_NAME}*"))
    for path in files:
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    marker = log_dir / _SCRUB_MARKER
    try:
        state = marker.read_text(encoding="utf-8").strip()
    except OSError:
        state = ""
    if state == _SCRUB_VERSION:
        return
    rolled = state == f"rolled-{_SCRUB_VERSION}"
    live = log_dir / LOG_FILE_NAME
    # Only the handler writing this folder's live file (a test may hold another).
    handler = next(
        (
            h
            for h in logging.getLogger().handlers
            if isinstance(h, _OwnerOnlyFileHandler)
            and Path(h.baseFilename).resolve() == live.resolve()
        ),
        None,
    )
    # Once per version: a file that can never be cleaned must not make every
    # start roll over again and drop the oldest copy (TD-5382 review).
    if handler is not None and not rolled:
        with handler.lock or contextlib.nullcontext(), contextlib.suppress(OSError):
            if live.exists() and live.stat().st_size > 0:
                handler.doRollover()
            marker.write_text(f"rolled-{_SCRUB_VERSION}", encoding="utf-8")
            os.chmod(marker, 0o600)

    def targets() -> list[Path]:
        # The host writes tstd.stderr.log itself: only its rotated copies.
        found = [
            p
            for p in sorted(log_dir.glob(f"{LOG_FILE_NAME}.*"))
            + sorted(log_dir.glob(f"{STDERR_LOG_NAME}.*"))
            if p.suffix.lstrip(".").isdigit()
        ]
        if handler is None and live.exists():
            found.insert(0, live)
        return found

    def finish() -> None:
        clean = True
        done: set[Path] = set()
        # Listed again after each pass: a rollover meanwhile can move a
        # file to a number the first list did not have.
        for _ in range(3):
            todo = [p for p in targets() if p not in done]
            if not todo:
                break
            for path in todo:
                done.add(path)
                try:
                    with (
                        handler.lock
                        if handler is not None and handler.lock
                        else contextlib.nullcontext()
                    ):
                        _scrub_file(path)
                except (OSError, UnicodeDecodeError, ValueError):
                    # One file that cannot be cleaned never stops the rest.
                    clean = False
        if clean:
            with contextlib.suppress(OSError):
                marker.write_text(_SCRUB_VERSION, encoding="utf-8")
                os.chmod(marker, 0o600)

    threading.Thread(target=finish, name="log-scrub", daemon=True).start()


def _scrub_file(path: Path) -> None:
    from .net_log import host_class

    kept: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            kept.append(_for_log(line))
            continue
        if not isinstance(entry, dict):
            kept.append(_for_log(line))
            continue
        if entry.get("logger") in ("httpx", "httpcore"):
            continue
        if entry.get("logger") == "tstd.http" and isinstance(entry.get("url"), str):
            entry["to"] = host_class(urlsplit(entry.pop("url")).hostname or "")
        for key in _ADDRESS_FIELDS:
            if isinstance(entry.get(key), str):
                entry[key] = _address_class(entry[key])
        kept.append(json.dumps(_for_log(entry), ensure_ascii=False))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(kept) + ("\n" if kept else ""))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class _OwnerOnlyFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating log the owner alone can read (LIVE-08: it was 0664)."""

    def _open(self) -> Any:
        stream = super()._open()
        with contextlib.suppress(OSError):
            os.chmod(self.baseFilename, 0o600)
        return stream


def get_logger(name: str) -> logging.Logger:
    """Get a logger with the given name, child of the root."""
    return logging.getLogger(name)
