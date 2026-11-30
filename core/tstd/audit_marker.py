"""The record that a data folder's audit log was chained (TD-5420).

A genesis covers the rows written before chaining began. If every chain
marker and every row hash were simply removed, a new genesis would cover
edited rows as if they had never been chained. So before the first genesis
of a data folder, this is recorded outside the database: in the OS keychain,
account ``audit-chain-begun-<folder id>``, or, when the keychain cannot be
used, in ``audit.chain-begun`` (0600) in the data folder. Once it is there, no
genesis is made over rows that already exist; the chain is reported removed.

The file, like ``audit.key``, protects only against someone who cannot write
the data folder.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import keychain
from .audit_key import blocking, folder_id, keychain_get, publish_private
from .logging import get_logger

log = get_logger("tstd.audit_marker")

MARKER_FILE = "audit.chain-begun"


def chain_begun_account(data_dir: Path) -> str:
    return f"audit-chain-begun-{folder_id(data_dir)}"


def chain_was_begun(data_dir: Path, ask_keychain: bool = True) -> bool:
    """Whether this folder's log was chained before. Never raises.

    ``ask_keychain`` False skips a keychain this run already found locked
    or absent; only the file is read then.
    """
    if ask_keychain and keychain_get(chain_begun_account(data_dir))[0] == "found":
        return True
    # Anything at the file's path counts, even a file that cannot be read.
    return (data_dir / MARKER_FILE).exists() or (data_dir / MARKER_FILE).is_symlink()


def record_chain_begun(data_dir: Path, ask_keychain: bool = True) -> bool:
    """Record that chaining begins here, in the keychain or else the file.

    False when neither could be written: the genesis is made anyway, since
    the log never stops recording, and a warning is logged.
    """
    stamp = f"chained {int(time.time())}"
    if ask_keychain:
        try:
            blocking(lambda: keychain.store_audit_secret(chain_begun_account(data_dir), stamp))
            return True
        except Exception as exc:  # the keychain cannot be used: the file instead
            log.info(
                "audit chain marker not stored in the OS keychain",
                extra={"extra_fields": {"error": type(exc).__name__}},
            )
    try:
        publish_private(data_dir / MARKER_FILE, stamp + "\n")
    except OSError as exc:
        log.warning(
            "audit chain marker could not be recorded",
            extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
        )
        return False
    return True
