"""The Audit view's wire shapes (TD-5421): filters, one row, and the chain check.

Kept apart from ``protocol.py`` so the query module and the exporter use the
same models the wire carries. Every row kind shares one flat shape, so a
table, a CSV header and a filter all read the same fields; what only one
kind has goes in ``detail``. TD-5423 adds a worker's ``worker_id`` and
``parent_call_id`` as two more optional fields (and to :data:`ROW_COLUMNS`).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

AuditKind = Literal["tool_call", "decision", "judgment", "hook_run", "network_egress", "model_call"]
#: Every kind, in the order the filter lists them.
AUDIT_KINDS: tuple[AuditKind, ...] = (
    "tool_call",
    "decision",
    "judgment",
    "hook_run",
    "network_egress",
    "model_call",
)
ChainStatus = Literal["ok", "broken", "unsigned", "unchecked"]
#: A detail value: what an audit column can hold.
DetailValue = str | int | float | None

#: The most rows one page carries.
MAX_PAGE_SIZE = 200


class AuditFilters(BaseModel):
    """What to show. Every field is optional; set fields all have to match.

    A field a kind does not have (a model call has no tool) leaves that
    kind out when it is set. ``approver`` matches part of the text;
    ``since`` is inclusive and ``until`` exclusive, both in Unix seconds.
    """

    kinds: list[AuditKind] = Field(default_factory=list, max_length=len(AUDIT_KINDS))
    session_id: str | None = Field(default=None, max_length=200)
    tool: str | None = Field(default=None, max_length=200)
    decision_class: Literal["A", "B", "C"] | None = None
    decision: str | None = Field(default=None, max_length=64)
    approver: str | None = Field(default=None, max_length=200)
    since: float | None = None
    until: float | None = None


class AuditRow(BaseModel):
    """One audit record, of any kind, and the file it was read from."""

    #: ``audit.db``, a kept ``audit.db.tampered-*`` or ``audit.db.damaged-*``,
    #: the kept writes, or this run's in-memory log.
    source: str
    kind: AuditKind
    #: The row's id in its source file.
    id: int
    ts: float
    session_id: str
    tool: str | None = None
    decision_class: Literal["A", "B", "C"] | None = None
    #: What happened: a tool call's status, a judgment's label, a hook's
    #: result, an egress verdict.
    decision: str | None = None
    #: What let a tool call run without asking (the shell allow list entries).
    approver: str | None = None
    tool_call_id: str | None = None
    summary: str
    detail: dict[str, DetailValue] = Field(default_factory=dict)


#: The export's columns, in order (``detail`` last, as JSON in a CSV).
ROW_COLUMNS: tuple[str, ...] = (
    "ts",
    "kind",
    "session_id",
    "tool",
    "decision_class",
    "decision",
    "approver",
    "tool_call_id",
    "summary",
    "source",
    "id",
    "detail",
)


class AuditChainCheck(BaseModel):
    """What the hash chain check (TD-5420) found, for the view and an export's header.

    ``broken``: a row was changed, or a log was set aside; ``first_bad`` names
    the first bad row. ``unsigned``: rows carry no signature. ``unchecked``:
    rows could not be checked (their key is not here, the file was locked,
    this run keeps its log in memory, or rows came from a file no check
    covers: ``unchecked_sources``). ``detail`` is Doctor's own wording.
    """

    status: ChainStatus
    detail: str
    first_bad: str | None = None
    rows_checked: int = Field(default=0, ge=0)
    unsigned: int = Field(default=0, ge=0)
    unchecked: int = Field(default=0, ge=0)
    #: Kept files (set aside) whose rows are read with audit.db's.
    set_aside: list[str] = Field(default_factory=list)
    #: The files the rows came from that this check covered (audit.db).
    checked_sources: list[str] = Field(default_factory=list)
    #: The files the rows came from that no check covers: a kept file, the
    #: writes kept in memory, audit.db read from disk by a run in memory.
    #: With any, ``status`` is never ``ok``.
    unchecked_sources: list[str] = Field(default_factory=list)
    #: When the check ran, ISO-8601 UTC.
    checked_at: str
