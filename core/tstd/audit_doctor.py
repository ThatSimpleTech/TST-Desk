"""Doctor's ``audit`` row: what the hash chain check found (TD-5420)."""

from __future__ import annotations

from datetime import datetime

from .audit_chain import ChainReport
from .protocol import DiagnosticCheck

KEY_NOT_IN_KEYCHAIN = "integrity key not in the OS keychain"

_BROKEN_FIX = (
    "Keep this audit.db as it is: it is the evidence. Compare it with a backup to see "
    "what changed, and find out who could write to the data folder. TST Desk keeps "
    "recording; new rows chain on from the newest one."
)


def _when(stamp: float | None) -> str:
    if stamp is None:
        return ""
    return " since " + datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def audit_doctor_row(report: ChainReport) -> DiagnosticCheck:
    """ok when intact and signed with a keychain key; warn or fail otherwise."""
    rows = f"{report.rows_checked} rows checked"
    if report.first_bad is not None:
        return DiagnosticCheck(
            name="audit",
            status="fail",
            detail=(
                f"The audit log was changed: {report.first_bad.describe()} ({rows} before it)."
            ),
            fix=_BROKEN_FIX,
        )
    if report.unsigned:
        # Unsigned rows cannot be vouched for: a run with no key store writes
        # them, and so does someone who nulls a MAC and rehashes the rows after
        # it, which needs no key. Either way they are not evidence.
        return DiagnosticCheck(
            name="audit",
            status="fail",
            detail=(
                f"{report.unsigned} audit rows carry no signature{_when(report.unsigned_since)}, "
                "so they cannot be vouched for: no integrity key could be kept when they "
                "were written, or they were changed after"
            ),
            fix=(
                "If no key store was available then, this is expected; otherwise treat these "
                "rows as changed. Make the OS keychain available so new rows are signed."
            ),
        )
    warnings: list[str] = []
    if report.key_source == "file":
        warnings.append(
            f"{KEY_NOT_IN_KEYCHAIN}: it is in audit.key in the data folder, so anyone who "
            "can read that folder can rewrite the log unseen. Make the OS keychain "
            "available and restart TST Desk to keep new rows' key there"
        )
    elif report.key_source == "none":
        warnings.append(
            f"{KEY_NOT_IN_KEYCHAIN}, nor in the data folder: neither could be used, so "
            "new rows are recorded unsigned"
        )
    if report.unchecked:
        warnings.append(
            f"{report.unchecked} rows could not be checked: their integrity key was not "
            "found. If the OS keychain is locked, unlock it and run Doctor again"
        )
    if warnings:
        return DiagnosticCheck(
            name="audit",
            status="warn",
            detail=f"Audit log intact: {rows}; " + "; ".join(warnings) + ".",
        )
    return DiagnosticCheck(
        name="audit",
        status="ok",
        detail=f"Audit log intact: {rows}; integrity key in the OS keychain",
    )


def audit_unreadable_row(error: Exception) -> DiagnosticCheck:
    """The chain could not be checked at all."""
    return DiagnosticCheck(
        name="audit",
        status="fail",
        detail=f"The audit log could not be checked: {error}",
        fix="Run Doctor again; if this repeats, the audit.db in the data folder is damaged.",
    )
