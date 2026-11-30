"""How each audit table reads as Audit view rows, and how the filters apply (TD-5421).

One spec per kind: its table, which of its columns are the shared fields
(:data:`SHARED`), its summary line, and the tables its rows also read from.
A tool call reads its allow list entry (``allowed_calls``, by its rowid)
and its approval (``approvals``, by its ``tool_call``, the row id of the
call it decided, written with that call; the newest when it waited on more
than one). Never by the call id: models repeat ``call_0`` across turns, and
a later approval then showed on an earlier call nobody asked about (review
round 2). An approval is a row of its own too, so one no call row was
written with (a worker's call, a Grok permission) is still shown.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .audit_schema import DATA_COLUMNS
from .audit_wire import AuditFilters, AuditKind


@dataclass(frozen=True)
class Kind:
    """How one table reads as audit rows."""

    kind: AuditKind
    table: str
    #: The shared fields this table has, as a column of it; absent ones are NULL.
    fields: Mapping[str, str]
    summary: Callable[[Mapping[str, Any]], str]
    #: Other tables this kind's rows read from.
    joined: tuple[str, ...] = ()

    @property
    def detail(self) -> tuple[str, ...]:
        """The table's other columns, shown in ``detail``; a new column shows up there."""
        shared = {"session_id", "ts", *self.fields.values()}
        return tuple(c for c in DATA_COLUMNS[self.table] if c not in shared)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _approval(r: Mapping[str, Any]) -> str:
    who = _text(r["approver_kind"]).replace("_", " ")
    named = f" {_text(r['approver'])}" if r["approver"] else ""
    return f"{_text(r['approval_outcome']).replace('_', ' ')} from {who}{named}"


#: A child's run and the call that started it (TD-5423), on the kinds a child writes.
_WORKER = {"worker_id": "worker_id", "parent_call_id": "parent_call_id"}

KINDS: dict[AuditKind, Kind] = {
    k.kind: k
    for k in (
        Kind(
            "tool_call",
            "tool_calls",
            {
                "tool": "name",
                "decision_class": "decision_class",
                "decision": "status",
                "tool_call_id": "tool_call_id",
                **_WORKER,
                "spawned_runs": "spawned_runs",
            },
            lambda r: f"{_text(r['tool'])} ({_text(r['decision'])})",
            ("allowed_calls", "approvals"),
        ),
        Kind(
            "approval",
            "approvals",
            {
                "decision": "outcome",
                "tool_call_id": "tool_call_id",
                "approval_outcome": "outcome",
                "approver_kind": "approver_kind",
                "approver": "approver",
                "approval_ts": "ts",
            },
            _approval,
        ),
        Kind(
            "decision",
            "decisions",
            {"decision_class": "decision_class", **_WORKER},
            lambda r: _text(r["what"]),
        ),
        Kind(
            "judgment",
            "judgments",
            {"tool": "connector", "decision_class": "decision_class", "decision": "label"},
            lambda r: f"{_text(r['tool'])}: {_text(r['decision']) or 'no label'}",
        ),
        Kind(
            "hook_run",
            "hook_runs",
            {"decision": "result", "tool_call_id": "tool_call_id"},
            lambda r: f"{_text(r['event'])} hook {_text(r['hook_id'])}: {_text(r['decision'])}",
        ),
        Kind(
            "network_egress",
            "network_egress",
            {"decision": "verdict", "tool_call_id": "tool_call_id"},
            lambda r: f"{_text(r['host'])}:{_text(r['port'])} {_text(r['decision'])}",
        ),
        Kind(
            "model_call",
            "model_calls",
            _WORKER,
            lambda r: f"{_text(r['model'])} ({_text(r['tier'])})",
        ),
    )
}
#: Every row's shared fields, in the order they are selected.
SHARED = (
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
)
#: Shared fields that are numbers, not text.
NUMERIC = frozenset({"approval_ts"})
#: Joined tables, and their columns a filter matches as text (checked first).
JOINED: dict[str, tuple[str, ...]] = {
    "allowed_calls": ("allowed_by",),
    "approvals": ("tool_call_id", "outcome", "approver_kind", "approver"),
}
#: A tool call's approval column for each approval field.
_APPROVAL_COLUMN = {
    "approval_outcome": "outcome",
    "approver_kind": "approver_kind",
    "approver": "approver",
    "approval_ts": "ts",
}


def _joined_sql(spec: Kind, name: str, tables: set[str]) -> str | None:
    """A tool call's field read from a joined table; None when not a joined field."""
    if spec.kind != "tool_call":
        return None
    if name == "allowed_by":
        # allowed_calls came in schema v4: an older kept file has none.
        if "allowed_calls" not in tables:
            return "NULL"
        return "(SELECT allowed_by FROM allowed_calls WHERE tool_call = t.rowid)"
    column = _APPROVAL_COLUMN.get(name)
    if column is None:
        return None
    if "approvals" not in tables:  # schema v10
        return "NULL"
    return (
        f"(SELECT a.{column} FROM approvals AS a WHERE a.tool_call = t.rowid"
        " ORDER BY a.rowid DESC LIMIT 1)"
    )


def field_sql(spec: Kind, name: str, tables: set[str], absent: frozenset[str] = frozenset()) -> str:
    """The SQL for one shared field of ``spec``'s rows; ``NULL`` when it has none.

    ``absent`` are the table's columns an older file does not have yet.
    """
    joined = _joined_sql(spec, name, tables)
    if joined is not None:
        return joined
    column = spec.fields.get(name)
    return f"t.{column}" if column is not None and column not in absent else "NULL"


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def where(
    spec: Kind, filters: AuditFilters, tables: set[str]
) -> tuple[list[str], list[Any]] | None:
    """The filter's clauses on this table; None when this kind cannot match.

    ``approver`` matches part of the approver's device kind or name;
    ``allowed_by`` part of the allow list entry that let a tool call run.
    """
    clauses: list[str] = []
    params: list[Any] = []
    exact = {
        "session_id": filters.session_id,
        "tool": filters.tool,
        "decision_class": filters.decision_class,
        "decision": filters.decision,
    }
    for name, value in exact.items():
        if value is None:
            continue
        sql = "t.session_id" if name == "session_id" else field_sql(spec, name, tables)
        if sql == "NULL":
            return None
        clauses.append(f"{sql} = ?")
        params.append(value)
    if filters.approver:
        kind, named = (field_sql(spec, n, tables) for n in ("approver_kind", "approver"))
        if kind == "NULL":
            return None
        clauses.append(f"({kind} LIKE ? ESCAPE '\\' OR {named} LIKE ? ESCAPE '\\')")
        # "OS notification" finds os_notification: the kind is matched as words.
        params.extend([_like(filters.approver.replace(" ", "_")), _like(filters.approver)])
    if filters.allowed_by:
        sql = field_sql(spec, "allowed_by", tables)
        if sql == "NULL":
            return None
        clauses.append(f"{sql} LIKE ? ESCAPE '\\'")
        params.append(_like(filters.allowed_by))
    if filters.since is not None:
        clauses.append("t.ts >= ?")
        params.append(filters.since)
    if filters.until is not None:
        clauses.append("t.ts < ?")
        params.append(filters.until)
    return clauses, params
