"""Whether the answers a chat has saved were saved by the app (TD-5592).

``asks.json`` carries the person's yes over a restart. A command in a chat that works freely
runs as the person and can write that file, so the app signs what it saves with the key of the
audit log, which the key store holds. What doesn't bear the signature lets nothing run: the
agent is asked for a yes again.

The key is ``audit.key`` in the data folder where a computer has no key store, and a program
that knows of it can read it there. A program could also copy back a file that was signed for
the same chat: it brings back a yes that the person did give, for the same call.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from .audit_hash import mac_matches, sign
from .audit_key import IntegrityKey, resolve_key
from .logging import get_logger

log = get_logger(__name__)

FIELD = "sealed"


class YesSeal:
    """Signs a chat's ``asks.json`` and judges it. Both can wait for the key store."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._lock = threading.Lock()
        self._key: IntegrityKey | None = None

    def _the_key(self) -> IntegrityKey | None:
        with self._lock:
            if self._key is None:
                self._key = resolve_key(self._data_dir).key
            return self._key

    @staticmethod
    def _message(session_id: str, row: dict[str, Any]) -> str:
        return f"asks\n{session_id}\n{json.dumps(row, sort_keys=True)}"

    def seal(self, session_id: str, row: dict[str, Any]) -> dict[str, Any]:
        """*row* with the signature in it, or as it is without a key."""
        key = self._the_key()
        if key is None:
            return row
        return {**row, FIELD: sign(key, self._message(session_id, row))}

    def judged(self, session_id: str, row: dict[str, Any]) -> dict[str, Any] | None:
        """*row* as far as it may be believed.

        None when the app didn't write it: its list could show one thing and mean another. The
        list alone when that can't be told, with the key store locked or gone since.
        """
        row = dict(row)
        mac = row.pop(FIELD, None)
        key = self._the_key()
        if key is not None and mac_matches(key, self._message(session_id, row), mac):
            return row
        log.warning(
            "what waits for the end isn't signed by the app, so no yes in it counts",
            extra={"extra_fields": {"session_id": session_id}},
        )
        if key is not None and key.source == "keychain":
            return None
        return {name: value for name, value in row.items() if name != "answered"}


__all__ = ["YesSeal"]
