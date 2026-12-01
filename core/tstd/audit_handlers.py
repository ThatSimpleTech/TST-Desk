"""The daemon's answers to ``get_audit_rows`` and ``export_audit`` (TD-5421).

Both are loopback-only (``peer_policy.LOOPBACK_VERBS``): a phone or another
computer never gets them, and they answer only the connection that asked.
The rows and the chain check are read in one turn of the audit writer, from
its own store (``read``), so writes a lock kept are shown and the check and
the rows describe the same log. The export file is written outside that turn.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol, TypeVar

from .audit import AuditStore
from .audit_conn import is_memory
from .audit_export import (
    chain_check,
    export_path,
    in_memory_check,
    integrity_line,
    write_export,
)
from .audit_integrity import of_in_memory, of_report
from .audit_rows import AuditUnreadable, Page, read_found, read_page
from .audit_spend import unreadable_files
from .audit_tamper import read_notes
from .audit_wire import AuditChainCheck, AuditFilters, AuditRow
from .logging import get_logger, redact_secrets
from .protocol import AuditExported, AuditRows, ExportAudit, GetAuditRows, build_error

log = get_logger("tstd.audit")

_T = TypeVar("_T")


class StoreRead(Protocol):
    """Runs a read on the audit store in the writer's turn (or a reader's)."""

    def __call__(self, read: Callable[[AuditStore], _T]) -> Awaitable[_T]: ...


def _check(
    store: AuditStore, folder: Path, in_memory: bool, sources: list[str]
) -> tuple[AuditChainCheck, str]:
    """The chain check, naming which of ``sources`` it covers, and the integrity line."""
    if in_memory:
        # Checking the in-memory log would vouch for a file it never read.
        unreadable, notes = unreadable_files(folder, True), read_notes(folder)
        check = in_memory_check(unreadable, sources, notes)
        return check, integrity_line(check, of_in_memory(unreadable, notes), notes)
    # The log this store records in, unless a failed set-aside left it in memory.
    checked = None if is_memory(store._live) else "audit.db"
    report = store.verify_chain()
    check = chain_check(report, sources, checked)
    return check, integrity_line(check, of_report(report), report.set_aside)


def _unreadable(kind: str, e: Exception) -> str:
    # Scrubbed here too: an error can quote a file's text (review round 1).
    text = redact_secrets(f"The audit log could not be read: {e}")
    return build_error("audit_unreadable", text, in_reply_to=kind)


def _switch_first(store: AuditStore) -> None:
    """Set the folder key's log aside first, if it is due (review round 7).

    The rows are read before the chain check runs; read first, the old log's
    rows went out under a checked audit.db, an edited one as verified.
    """
    # The structure first, as before any read: a trigger added since the store
    # opened is tampering, not a folder-key log (review round 8).
    structure = getattr(store, "_ensure_structure", None)
    if callable(structure):
        structure()
    ensure = getattr(store, "_ensure_key_store", None)
    if callable(ensure):
        ensure()


def _switches(store: AuditStore) -> int:
    return int(getattr(store, "_switch_count", 0))


def _failed(kind: str, text: str) -> str:
    return build_error("export_failed", redact_secrets(text), in_reply_to=kind)


async def get_audit_rows(msg: GetAuditRows, read: StoreRead, folder: Path, in_memory: bool) -> str:
    """One page; the first page carries the chain check."""
    filters = msg.filters

    def _page(store: AuditStore) -> tuple[Page, AuditChainCheck | None]:
        _switch_first(store)
        before = _switches(store)
        page = read_page(store, filters, msg.cursor, msg.page_size, folder)
        first = msg.cursor is None
        chain = _check(store, folder, in_memory, page.sources)[0] if first else None
        if _switches(store) != before:
            page = read_page(store, filters, msg.cursor, msg.page_size, folder)
            chain = _check(store, folder, in_memory, page.sources)[0] if first else None
        return page, chain

    try:
        found = await read(_page)
    except ValueError as e:
        return build_error("bad_request", str(e), in_reply_to=msg.type)
    except (sqlite3.Error, OSError, RuntimeError) as e:
        return _unreadable(msg.type, e)
    page, chain = found
    return AuditRows(
        rows=page.rows,
        next_cursor=page.next_cursor,
        chain=chain,
        sources=page.sources,
        cursor=msg.cursor,
    ).model_dump_json()


async def export_audit(msg: ExportAudit, read: StoreRead, folder: Path, in_memory: bool) -> str:
    """Write the filtered rows, headed by the chain check, to the exports folder.

    A broken chain still exports, marked in the header: the rows are the
    evidence. A file that cannot be read stops it, naming the file.
    """
    filters: AuditFilters = msg.filters

    def _rows(store: AuditStore) -> tuple[tuple[AuditChainCheck, str], list[AuditRow]]:
        _switch_first(store)
        before = _switches(store)
        found = read_found(store, filters, folder)
        checked = _check(store, folder, in_memory, found.sources)
        if _switches(store) != before:
            # The switch ran during the check (a lock cleared): read again, so
            # no old-log row goes out as checked audit.db (review round 8).
            found = read_found(store, filters, folder)
            checked = _check(store, folder, in_memory, found.sources)
        return checked, found.rows

    path = export_path(folder / "exports", msg.format)
    try:
        (chain, integrity), rows = await read(_rows)
        count = await asyncio.to_thread(write_export, msg.format, chain, rows, path, integrity)
    except AuditUnreadable as e:
        return _failed(msg.type, f"The audit export was not written: {e}")
    except OSError as e:
        return _failed(msg.type, f"Could not write the audit export: {e}")
    except (sqlite3.Error, RuntimeError) as e:
        return _failed(msg.type, f"The audit export was not written: {e}")
    log.info(
        "audit exported",
        extra={"extra_fields": {"format": msg.format, "rows": count, "chain": chain.status}},
    )
    return AuditExported(
        format=msg.format, path=str(path), rows=count, chain=chain
    ).model_dump_json()
