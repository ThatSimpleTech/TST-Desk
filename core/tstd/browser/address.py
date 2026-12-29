"""Addresses the model gives ``browser_navigate`` (TD-5471).

The browser opens any address. A plain local path is a convenience for a
``file:`` address, and a ``file:`` address is a read of that file, which
the file tools' folder rules govern (the owner's second guardrail).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import unquote, urlsplit

_DRIVE = re.compile(r"[A-Za-z]:[\\/]")


def local_address(url: str, *, windows: bool = sys.platform == "win32") -> str:
    """*url* as given, except a plain local path, which becomes its ``file://`` URL.

    ``//`` is left alone, since it may be a scheme-relative web address.
    """
    if windows and (_DRIVE.match(url) or url.startswith("\\\\")):
        return PureWindowsPath(url).as_uri()
    if not url.startswith(("/", "~")) or url.startswith("//"):
        return url
    path = Path(url).expanduser()
    return path.as_uri() if path.is_absolute() else url


def own_port(url: str) -> int | None:
    """The port of this computer that a web address opens, or None for any other address."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    name = parts.hostname.rstrip(".")
    here = name == "localhost" or name.endswith(".localhost") or name in ("::1", "0.0.0.0", "::")
    if not here and not re.fullmatch(r"127(?:\.\d{1,3}){3}", name):
        return None
    return port if port is not None else {"http": 80, "https": 443}[parts.scheme]


def with_port(url: str, port: int) -> str:
    """*url*, one of this computer's, at *port*."""
    parts = urlsplit(url.strip())
    who, at, host = parts.netloc.rpartition("@")
    name = host[: host.index("]") + 1] if host.startswith("[") else host.partition(":")[0]
    return parts._replace(netloc=f"{who}{at}{name}:{port}").geturl()


def local_file(url: str, *, windows: bool = sys.platform == "win32") -> str | None:
    """The file a ``file:`` address (or a plain path) opens, or None for any other."""
    parts = urlsplit(local_address(url.strip(), windows=windows))
    if parts.scheme != "file" or not parts.path:
        return None
    # A file URL's path is percent-encoded; on macOS and Linux that is all.
    path = unquote(parts.path)
    if windows:
        if _DRIVE.match(path[1:]):  # file:///C:/pages/a.html
            path = path[1:]
        elif parts.netloc not in ("", "localhost"):  # file://server/share/a.html
            path = f"//{parts.netloc}{path}"
        return path.replace("/", "\\")
    return path


def navigate_read_path(arguments: Mapping[str, Any]) -> str | None:
    """``browser_navigate``'s read: the local file its ``url`` opens, if any."""
    url = arguments.get("url")
    return local_file(url) if isinstance(url, str) else None
