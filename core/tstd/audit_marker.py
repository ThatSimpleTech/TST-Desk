"""The record that a data folder's audit log was chained (TD-5420).

A genesis covers the rows written before chaining began. If every chain
marker and every row hash were simply removed, a new genesis would cover
edited rows as if they had never been chained. So once the first genesis of
a data folder is committed (review round 17; recorded before it, a failed
commit left a false "chain removed"), this is recorded outside the database:
in the OS keychain,
account ``audit-chain-begun-<folder id>``, or, when the keychain cannot be
used, in ``audit.chain-begun`` (0600) in the data folder. Once it is there, no
genesis is made over rows that already exist; the chain is reported removed.

Only the keychain answering "not found" (with no file) means the log was
never chained. A locked, timed-out or failing keychain leaves it unknown,
and an unknown answer never lets a genesis cover rows that exist. Whenever
the keychain can be used and the log shows any sign of chaining, the
keychain record is made if it is missing, so a log begun while the
keychain was locked does not rely on the file for long.

The file, like ``audit.key``, protects only against someone who cannot write
the data folder; so does a log that has never run with a usable keychain.

When the record goes to the keychain, the folder also records that the
keychain keyed it (``audit.keychain-keyed``, :mod:`tstd.audit_key_file`).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Literal

from . import keychain
from .audit_files import publish_private
from .audit_key import Answer, blocking, chain_begun_account, keychain_get
from .audit_key_file import note_keychain_keyed
from .logging import get_logger

log = get_logger("tstd.audit_marker")

MARKER_FILE = "audit.chain-begun"


AnchorState = Literal["begun", "never", "unknown"]


def file_anchor_exists(data_dir: Path) -> bool:
    # Anything at the file's path counts, even a file that cannot be read.
    return (data_dir / MARKER_FILE).exists() or (data_dir / MARKER_FILE).is_symlink()


def chain_begun_state(data_dir: Path, key_answer: Answer) -> AnchorState:
    """Whether this folder's log was chained before. Never raises.

    ``key_answer`` is what the keychain said when this run read the key. A
    locked keychain is not asked again (each call would wait out the same
    timeout); one that does not exist on this computer cannot hold the
    record, so the file decides. Otherwise only "not found" means never.
    """
    if file_anchor_exists(data_dir):
        return "begun"
    if key_answer == "unavailable":
        return "never"
    if key_answer == "locked":
        return "unknown"
    answer = keychain_get(chain_begun_account(data_dir))[0]
    if answer == "found":
        return "begun"
    return "never" if answer == "missing" else "unknown"


def ensure_keychain_anchor(data_dir: Path) -> bool:
    """Store the keychain record if the keychain answers it holds none. Never raises.

    True only when the keychain holds the record now. False when it refused
    the store, or could not say (locked, failing), so the caller keeps the
    record in the file instead (review rounds 18 and 19).
    """
    account = chain_begun_account(data_dir)
    answer = keychain_get(account)[0]
    if answer != "missing":
        if answer == "found":
            note_keychain_keyed(data_dir)
        return answer == "found"
    try:
        blocking(lambda: keychain.store_audit_secret(account, f"chained {int(time.time())}"))
    except Exception as exc:  # recording goes on; the next start tries again
        log.info(
            "audit chain marker not copied to the OS keychain",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return False
    note_keychain_keyed(data_dir)
    return True


def record_chain_begun(data_dir: Path, ask_keychain: bool = True) -> bool:
    """Record that chaining begins here, in the keychain or else the file.

    False when neither could be written: the genesis is made anyway, since
    the log never stops recording, and a warning is logged.
    """
    stamp = f"chained {int(time.time())}"
    if ask_keychain:
        try:
            blocking(lambda: keychain.store_audit_secret(chain_begun_account(data_dir), stamp))
            note_keychain_keyed(data_dir)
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
