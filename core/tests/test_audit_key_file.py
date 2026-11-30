"""audit.key must be a regular file (TD-5420, review round 2, item 5).

A FIFO at audit.key made verify_chain block forever in open(), even with a
working keychain, and Doctor runs it in the writer's drain turn, so
recording stalled too. Anything but a regular file is now "the key file
could not be read", and is never replaced.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain
from tstd.audit import AuditStore
from tstd.audit_chain import ChainReport
from tstd.audit_key import KEY_FILE, read_key_file

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX special files")


def _verify_within(store: AuditStore, seconds: float) -> ChainReport:
    found: list[ChainReport] = []
    worker = threading.Thread(target=lambda: found.append(store.verify_chain()), daemon=True)
    worker.start()
    worker.join(seconds)
    if not found:
        # Release each blocked open() and let the thread finish before the
        # store is closed under it, then fail.
        while worker.is_alive():
            fd = os.open(store.db_path.parent / KEY_FILE, os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
            worker.join(0.5)
        pytest.fail("verify_chain blocked on the key file")
    return found[0]


@pytest.mark.parametrize("keychain_works", [True, False])
def test_a_fifo_at_the_key_file_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keychain_works: bool
) -> None:
    if keychain_works:
        FakeKeychain(monkeypatch)
    os.mkfifo(tmp_path / KEY_FILE)
    store = AuditStore(tmp_path / "audit.db")
    try:
        if keychain_works:
            store.append_session("s1", "/ws", 1.0)
        report = _verify_within(store, 10)
        assert report.key_file_unreadable
        assert (tmp_path / KEY_FILE).is_fifo()  # never replaced
    finally:
        store.close()


def test_a_symlink_or_folder_is_not_a_key_file(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.write_text("a" * 64 + "\n", encoding="utf-8")
    (tmp_path / "link").symlink_to(real)
    (tmp_path / "folder").mkdir()
    assert read_key_file(tmp_path / "link") == ("unreadable", None)
    assert read_key_file(tmp_path / "folder") == ("unreadable", None)
    assert read_key_file(real)[0] == "ok"
    assert read_key_file(tmp_path / "absent") == ("absent", None)
