"""The Audit view's wire shapes (TD-5421): filters, one row, and the chain check.

Kept apart from ``protocol.py`` so the query module and the exporter use the
same models the wire carries. Every row kind shares one flat shape, so a
table, a CSV header and a filter all read the same fields; what only one
kind has goes in ``detail``. TD-5423 adds a worker's ``worker_id`` and
``parent_call_id`` as two more optional fields, and a ``delegate`` or
``workflow`` call's ``spawned_runs``, and to :data:`ROW_COLUMNS`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .late_model import BaseModel

#: TD-5421: the Audit view. Every row kind in one flat shape; what only one kind has is
#: in ``detail``. TD-5423 adds ``worker_id`` and ``parent_call_id``.
AuditKind = Literal[
    "tool_call", "approval", "decision", "judgment", "hook_run", "network_egress", "model_call"
]
#: Every kind, in the order the filter lists them.
AUDIT_KINDS: tuple[AuditKind, ...] = (
    "tool_call",
    "approval",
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
    kind out when it is set. ``approver`` matches part of the approver's
    device kind or name (a tool call by its approval, or an approval row);
    ``allowed_by`` part of the allow list entry that let a tool call run;
    ``since`` is inclusive and ``until`` exclusive, both in Unix seconds.
    """

    kinds: list[AuditKind] = Field(default_factory=list, max_length=len(AUDIT_KINDS))
    session_id: str | None = Field(default=None, max_length=200)
    tool: str | None = Field(default=None, max_length=200)
    decision_class: Literal["A", "B", "C"] | None = None
    decision: str | None = Field(default=None, max_length=64)
    approver: str | None = Field(default=None, max_length=200)
    allowed_by: str | None = Field(default=None, max_length=200)
    since: float | None = None
    until: float | None = None


#: @always tool, decision_class, decision, allowed_by, approval_outcome, approver_kind,
#: approver, approval_ts, tool_call_id, detail
class AuditRow(BaseModel):
    """One audit record, of any kind, and the file it was read from."""

    #: ``audit.db``, a kept ``audit.db.tampered-*``, ``audit.db.damaged-*`` or
    #: ``audit.db.newer-*``, the kept writes, or this run's in-memory log.
    source: str
    kind: AuditKind
    #: The row's id in its source file.
    id: int
    ts: float
    session_id: str
    tool: str | None = None
    decision_class: Literal["A", "B", "C"] | None = None
    #: What happened: a tool call's status, an approval's outcome, a
    #: judgment's label, a hook's result, an egress verdict.
    decision: str | None = None
    #: What let a tool call run without asking (the shell allow list entries).
    allowed_by: str | None = None
    #: A tool call's approval (the newest in its file), or an approval row's
    #: own: approved, denied, always_allowed, skip_all, stopped, timed_out.
    approval_outcome: str | None = None
    #: The approver's device kind: window, os_notification, cli, phone,
    #: paired_computer, remote_token, tst_desk, telegram.
    approver_kind: str | None = None
    #: The device's display name or id, where the kind does not say it all.
    approver: str | None = None
    #: When the approval was decided, Unix seconds.
    approval_ts: float | None = None
    tool_call_id: str | None = None
    #: A delegate, workflow task or checker child's run, on its tool calls,
    #: decisions and model calls (TD-5423); None for the session's own.
    worker_id: str | None = None
    #: The ``delegate`` or ``workflow`` call that started that child.
    parent_call_id: str | None = None
    #: On a ``delegate`` or ``workflow`` call's own row: the runs it started,
    #: their ``worker_id`` values separated by spaces (TD-5423).
    spawned_runs: str | None = None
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
    "allowed_by",
    "approval_outcome",
    "approver_kind",
    "approver",
    "approval_ts",
    "tool_call_id",
    "worker_id",
    "parent_call_id",
    "spawned_runs",
    "summary",
    "source",
    "id",
    "detail",
)


#: @always first_bad, rows_checked, unsigned, unchecked, set_aside, checked_sources,
#: unchecked_sources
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
