"""Addresses the model gives ``browser_navigate`` (TD-5471).

The browser opens any address. A plain local path is a convenience for a
``file:`` address, and a ``file:`` address is a read of that file, which
the file tools' folder rules govern (the owner's second guardrail).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


def local_address(url: str) -> str:
    """*url* as given, except a plain local path, which becomes its ``file://`` URL.

    ``//`` is left alone, since it may be a scheme-relative web address.
    """
    if not url.startswith(("/", "~")) or url.startswith("//"):
        return url
    path = Path(url).expanduser()
    return path.as_uri() if path.is_absolute() else url


def local_file(url: str) -> str | None:
    """The file a ``file:`` address (or a plain path) opens, or None for any other."""
    parts = urlsplit(local_address(url.strip()))
    if parts.scheme != "file" or not parts.path:
        return None
    # A file URL's path is percent-encoded; on macOS and Linux that is all.
    return unquote(parts.path)


def navigate_read_path(arguments: Mapping[str, Any]) -> str | None:
    """``browser_navigate``'s read: the local file its ``url`` opens, if any."""
    url = arguments.get("url")
    return local_file(url) if isinstance(url, str) else None
