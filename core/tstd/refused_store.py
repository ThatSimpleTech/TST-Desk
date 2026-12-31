"""What model servers refused, kept over a restart (TD-5579).

``request_adapt.RefusedSettings`` learned it from each server's own words, and
every start of the engine learned it again at the price of a refused request per
model. The file is a cache beside ``token-calibration.json`` and goes stale the
same way: an entry is left out 30 days after it was learned, so a server that takes
the setting by now is asked again.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.refused_store")

REFUSED_FILE = "refused-settings.json"
FILE_VERSION = 1
#: As long as a learned token ratio lasts (context/calibration.py).
MAX_ENTRY_AGE = timedelta(days=30)

Entry = dict[str, Any]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load(path: Path) -> list[Entry]:
    """The entries of *path* that are not too old, [] when it cannot be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [entry for entry in data["entries"] if _fresh(entry)]
    except FileNotFoundError:
        return []
    except Exception as e:
        # A cache never keeps the engine from starting: what it held is learned again.
        log.warning(
            "refused settings file could not be read; they are learned again",
            extra={"extra_fields": {"path": str(path), "error": repr(e)}},
        )
        return []


def save(path: Path, entries: list[Entry]) -> None:
    """Write *entries*. A failed write is logged; they stay in memory."""
    try:
        text = json.dumps({"version": FILE_VERSION, "entries": entries}, indent=2) + "\n"
        _atomic_write(path, text)
    except Exception as e:
        log.warning(
            "refused settings not saved; they stay in memory",
            extra={"extra_fields": {"path": str(path), "error": repr(e)}},
        )


def _atomic_write(path: Path, text: str) -> None:
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _fresh(entry: Entry) -> bool:
    return datetime.now(UTC) - datetime.fromisoformat(entry["learned"]) <= MAX_ENTRY_AGE
