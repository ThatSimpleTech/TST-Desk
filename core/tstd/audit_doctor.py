"""Doctor's ``audit`` row: what the hash chain check found (TD-5420)."""

from __future__ import annotations

from datetime import datetime

from .audit_chain import ChainReport
from .audit_tamper import NOTE_FILE, LostAtQuit, TamperNote
from .audit_verify import FOLDER_KEY_WHY, UNANCHORED_WHY
from .protocol import DiagnosticCheck

#: What the chain proves. Rows taken off its end, or the whole file, leave no gap
#: in it (audit_chain.py), so "intact" said more than was checked (TD-5581).
PROVEN = "no audit row before the newest was changed or removed"
NOT_PROVEN = "Newest rows that were deleted, or a deleted log, would not show here"

_PROVEN_LINE = f"N{PROVEN[1:]}"
KEY_NOT_IN_KEYCHAIN = "integrity key not in the OS keychain"
NOT_CHECKED_IN_MEMORY = "The audit log on disk was not checked this run"

UNANCHORED_FIX = (
    "Unlock the OS keychain and restart TST Desk, then run Doctor again. Until then the "
    "rows of these tables cannot be vouched for."
)

#: What a run without a key store leaves behind, and the same rows if none ever ran (TD-5605).
_EXPECTED = (
    "TST Desk writes such rows when it cannot use the OS keychain: on a server without a "
    "desktop, or started over ssh. If it ran like that, this is expected and there is "
    "nothing to do: the rows stay readable, and {new}. If it never did, treat these "
    "rows as changed: keep this audit.db, compare it with a backup, and find out who could "
    "write to the data folder"
)

SET_ASIDE_FIX = (
    "Keep each set-aside file as it is: it is the evidence. Find out who could write to "
    "the data folder. TST Desk records in the new audit.db. Once this is dealt with, "
    f"delete {NOTE_FILE} in the data folder and Doctor stops reporting it."
)

NEWER_FIX = (
    "Keep each file set aside as newer as it is: it holds a newer TST Desk's records, which "
    "this version reads for spend and the Audit view but cannot check. Update TST Desk to "
    "check it; if no newer TST Desk ever used this data folder, find out who could write to "
    "it. TST Desk records in the new audit.db. Once this is dealt with, delete "
    f"{NOTE_FILE} in the data folder and Doctor stops reporting it."
)

#: For a newer log set aside beside a changed one (TD-5421, review round 2).
_NEWER_TOO = (
    "A file set aside as newer is read but cannot be checked here: update TST Desk to check it."
)

UNREADABLE_FIX = (
    "Move each file named out of the data folder and keep it somewhere else: it is the "
    "evidence. Until then every chat pauses when it starts, and Resume goes on without "
    "its earlier spend. Then run Doctor again."
)

_BROKEN_FIX = (
    "Keep this audit.db as it is: it is the evidence. Compare it with a backup to see "
    "what changed, and find out who could write to the data folder. TST Desk keeps "
    "recording; new rows chain on from the newest one."
)


def _when(stamp: float | None) -> str:
    if stamp is None:
        return ""
    try:
        return " since " + datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        # A stored time no calendar holds: the row is named elsewhere.
        return ""


def _failures(report: ChainReport) -> tuple[list[str], list[str]]:
    """What makes the row fail, and the fixes for it."""
    details: list[str] = []
    fixes: list[str] = []
    if report.unchecked:
        details.append(
            f"{report.unchecked} audit rows could not be checked: their integrity key is not "
            "available here, so they cannot be vouched for"
        )
        fixes.append(
            "Unlock the OS keychain and run Doctor again. Rows signed on another computer or "
            "in another data folder can only be checked there"
        )
    if report.unsigned:
        # Unsigned rows cannot be vouched for: a run with no key store writes
        # them, and so does someone who nulls a MAC and rehashes the rows after
        # it, which needs no key. Either way they are not evidence.
        details.append(
            f"No change was found, but {report.unsigned} audit rows carry no "
            f"signature{_when(report.unsigned_since)}, so nobody can tell whether those "
            "were changed later"
        )
        signed = report.key_source != "none"
        fixes.append(
            _EXPECTED.format(
                new="new rows are signed again"
                if signed
                else "new rows are signed once the OS keychain can be used"
            )
        )
    return details, fixes


def _warnings(report: ChainReport) -> list[str]:
    warnings: list[str] = []
    if report.key_source == "file":
        warnings.append(
            f"{KEY_NOT_IN_KEYCHAIN}: it is in audit.key in the data folder, so anyone who "
            "can read that folder can rewrite the log unseen. Make the OS keychain "
            "available and restart TST Desk to keep new rows' key there"
        )
    elif report.key_file_unreadable:
        warnings.append(
            f"{KEY_NOT_IN_KEYCHAIN}, and the key file audit.key in the data folder could not "
            "be read, so new rows are recorded unsigned. It is left as it is: replacing it "
            "would leave the rows it signed unverifiable. Restore its read permission"
        )
    elif report.key_source == "none":
        warnings.append(
            f"{KEY_NOT_IN_KEYCHAIN}, nor in the data folder: neither could be used, so "
            "new rows are recorded unsigned"
        )
    return warnings


def _named(note: TamperNote) -> str:
    text = f"{note.kept_as} ({note.why})" if note.kept_as else note.why
    return f"{text} ({note.count} times, the last at {note.at})" if note.count > 1 else text


def _set_aside_lead(notes: tuple[TamperNote, ...]) -> tuple[str, str]:
    """Why the logs were set aside, and the fix: a newer TST Desk's is never "changed".

    TD-5421, review round 2: a log whose schema version this build does not
    know is set aside too, and fails Doctor like any set-aside (its rows
    cannot be vouched for here), in words that do not accuse anyone.
    """
    newer = sum(1 for n in notes if n.newer)
    if not newer:
        return (
            "The audit log was changed outside TST Desk or could not be read, so it was set "
            "aside and a new log started",
            SET_ASIDE_FIX,
        )
    if newer == len(notes):
        return (
            "The audit log was written by a newer TST Desk, which this version cannot check, "
            "so its rows cannot be vouched for here; it was set aside and a new log started",
            NEWER_FIX,
        )
    return (
        "Audit logs were set aside and a new log started: some were changed outside TST "
        "Desk or could not be read, and some were written by a newer TST Desk, which this "
        "version cannot check",
        f"{SET_ASIDE_FIX} {_NEWER_TOO}",
    )


def _set_aside_row(report: ChainReport, rows: str) -> DiagnosticCheck:
    """An audit.db was set aside (changed, unreadable or newer): fails until the note goes."""
    kept = [_named(n) for n in report.set_aside]
    lead, base = _set_aside_lead(report.set_aside)
    fix = base
    if report.first_bad is not None:
        now = f"the new log: {report.first_bad.describe()}"
    elif report.not_checked is not None:
        # Never "intact" for a log a lock kept from being read (review round 13).
        now = f"the new log {_not_checked_text(report.not_checked)}"
        fix = f"{base} {NOT_CHECKED_FIX}."
    elif (failures := _failures(report))[0]:
        # Nor for one whose rows cannot be vouched for (review round 14).
        details, fixes = failures
        now = "in the new log, " + "; ".join(details)
        fix = f"{base} " + ". ".join(fixes) + "."
    else:
        now = f"in the new log, {PROVEN}: {rows}"
    return DiagnosticCheck(
        name="audit",
        status="fail",
        detail=f"{lead}: {'; '.join(kept)}. Then {now}.",
        fix=fix,
    )


def _not_checked_text(said: str) -> str:
    return (
        f"could not be checked just now: audit.db could not be read ({said}); "
        "another program may hold it locked"
    )


def unreadable_text(unreadable: tuple[tuple[str, str], ...] | list[tuple[str, str]]) -> str:
    """The sentence naming each kept file that cannot be read (review round 5)."""
    named = "; ".join(f"{name} ({why})" for name, why in unreadable)
    return (
        "These files in the data folder cannot be read, so every chat's earlier spend is "
        f"unknown and each chat pauses when it starts: {named}."
    )


def _with_unreadable(row: DiagnosticCheck, report: ChainReport) -> DiagnosticCheck:
    """``row``, failing and naming the kept files that cannot be read, if any."""
    if not report.unreadable:
        return row
    return DiagnosticCheck(
        name="audit",
        status="fail",
        detail=f"{unreadable_text(report.unreadable)} {row.detail}",
        fix=f"{UNREADABLE_FIX} {row.fix}" if row.fix else UNREADABLE_FIX,
    )


def waiting_text(waiting: int) -> str:
    """The sentence saying write ops wait to be written (review rounds 7 and 8)."""
    return (
        f"{waiting} audit write{'s are' if waiting != 1 else ' is'} waiting to be written: "
        "audit.db was locked or could not be written, so they are kept in memory and "
        "written first once it can be. If TST Desk quits before then, they are lost."
    )


def lost_at_quit_text(lost: LostAtQuit) -> str:
    """The sentence naming writes lost at a quit (review round 8).

    It names the quit by its time, not as the last one: the note stays until it
    is deleted, so later quits that lost nothing do not make it false (round 9).
    """
    n = lost.count
    text = (
        f"{n} audit write{'s' if n != 1 else ''} could not be saved when TST Desk quit "
        f"at {lost.at} (the audit file was locked or unwritable)."
    )
    if lost.earlier:
        text += f" {lost.earlier} more could not be saved at earlier quits."
    return text


NOT_CHECKED_FIX = (
    "Close the program holding audit.db, or wait for it to finish, then run Doctor "
    "again. Writes made meanwhile are kept and retried while TST Desk runs"
)
LOST_FIX = (
    "Find out what held audit.db locked or kept it from being written (another program, "
    "a full or read-only disk). Those writes are not in the log; restart TST Desk to "
    "clear this."
)
LOST_AT_QUIT_FIX = (
    "Those writes are not in the log, and their spend is not counted. Find out what held "
    "audit.db locked or kept it from being written (another program, a full or read-only "
    f"disk), then delete {NOTE_FILE} in the data folder and Doctor stops reporting it."
)


def _failing(row: DiagnosticCheck, detail: str, fix: str) -> DiagnosticCheck:
    return DiagnosticCheck(
        name="audit",
        status="fail",
        detail=f"{detail} {row.detail}",
        fix=f"{fix} {row.fix}" if row.fix else fix,
    )


def _with_kept(row: DiagnosticCheck, report: ChainReport) -> DiagnosticCheck:
    """``row``, failing when write ops were lost, warning when some wait."""
    waiting = waiting_text(report.waiting) + " " if report.waiting else ""
    if report.lost:
        n = report.lost
        row = _failing(
            row,
            f"{n} audit write{'s' if n != 1 else ''} could not be kept or written, so "
            f"{'they are' if n != 1 else 'it is'} not in the log. {waiting}".rstrip(),
            LOST_FIX,
        )
    elif report.waiting:
        row = DiagnosticCheck(
            name="audit",
            status="warn" if row.status == "ok" else row.status,
            detail=f"{waiting}{row.detail}",
            fix=row.fix or "Close the program holding audit.db, or free the disk, then run Doctor.",
        )
    if report.lost_at_quit is not None:
        row = _failing(row, lost_at_quit_text(report.lost_at_quit), LOST_AT_QUIT_FIX)
    return row


def audit_doctor_row(report: ChainReport) -> DiagnosticCheck:
    """ok when intact and signed with a keychain key; warn or fail otherwise."""
    return _with_kept(_with_unreadable(_chain_row(report), report), report)


def _chain_row(report: ChainReport) -> DiagnosticCheck:
    # A failing row still says where the key is (review round 14).
    return _with_warnings(_bare_chain_row(report), report)


def _with_warnings(row: DiagnosticCheck, report: ChainReport) -> DiagnosticCheck:
    """``row``, failing, with the key warnings it would otherwise drop."""
    warnings = _warnings(report)
    if row.status != "fail" or not warnings:
        return row
    detail = row.detail.rstrip(".") + "; " + "; ".join(warnings) + "."
    return DiagnosticCheck(name=row.name, status=row.status, detail=detail, fix=row.fix)


def _bare_chain_row(report: ChainReport) -> DiagnosticCheck:
    rows = f"{report.rows_checked} rows checked"
    if report.set_aside:
        return _set_aside_row(report, rows)
    if report.not_checked is not None:
        # A lock, not damage (review round 12). It fails as any row Doctor
        # cannot vouch for does, and the export waits for a check.
        return DiagnosticCheck(
            name="audit",
            status="fail",
            detail=f"The audit log {_not_checked_text(report.not_checked)}",
            fix=NOT_CHECKED_FIX,
        )
    if report.first_bad is not None:
        if report.first_bad.why == FOLDER_KEY_WHY:
            return DiagnosticCheck(
                name="audit",
                status="fail",
                detail=(
                    f"No change was found ({rows}), but not every audit row can be vouched "
                    f"for. The first: {report.first_bad.describe()}."
                ),
                fix=_EXPECTED.format(new="new rows are signed with the key in the OS keychain")
                + ".",
            )
        unanchored = report.first_bad.why == UNANCHORED_WHY
        return DiagnosticCheck(
            name="audit",
            status="fail",
            detail=(
                f"The audit log {'cannot be vouched for' if unanchored else 'was changed'}: "
                f"{report.first_bad.describe()} ({rows} before it)."
            ),
            fix=UNANCHORED_FIX if unanchored else _BROKEN_FIX,
        )
    details, fixes = _failures(report)
    warnings = _warnings(report)
    if details:
        # _with_warnings adds the key warnings.
        return DiagnosticCheck(
            name="audit",
            status="fail",
            detail="; ".join(details) + ".",
            fix=". ".join(fixes) + ".",
        )
    if warnings:
        return DiagnosticCheck(
            name="audit",
            status="warn",
            detail=f"{_PROVEN_LINE}: {rows}; " + "; ".join(warnings) + f". {NOT_PROVEN}.",
        )
    return DiagnosticCheck(
        name="audit",
        status="ok",
        detail=f"{_PROVEN_LINE}: {rows}; integrity key in the OS keychain. {NOT_PROVEN}.",
    )


def audit_unreadable_row(error: Exception) -> DiagnosticCheck:
    """The chain could not be checked at all."""
    return DiagnosticCheck(
        name="audit",
        status="fail",
        detail=f"The audit log could not be checked: {error}",
        fix="Run Doctor again; if this repeats, the audit.db in the data folder is damaged.",
    )


def audit_in_memory_row(
    unreadable: list[tuple[str, str]] | None = None,
    lost_at_quit: LostAtQuit | None = None,
    set_aside: tuple[TamperNote, ...] = (),
) -> DiagnosticCheck:
    """This run's log is in memory: the file on disk was not read, so nothing is vouched for.

    It fails when a file whose spend is read cannot be (``unreadable``): every chat pauses;
    when writes could not be saved at a quit (``lost_at_quit``); and when the note names a
    set-aside (``set_aside``), as the row of a run on disk does: a folder marked newer (or
    unwritable) must not turn that failure into a warning (TD-5421, review round 2).
    """
    detail = (
        f"{NOT_CHECKED_IN_MEMORY}: this run keeps its audit records in memory, because the "
        "data folder is read-only, locked, or belongs to a newer TST Desk."
    )
    fix = "Make the data folder writable (or update TST Desk), restart, and run Doctor again."
    row = DiagnosticCheck(name="audit", status="warn", detail=detail, fix=fix)
    if set_aside:
        lead, set_aside_fix = _set_aside_lead(set_aside)
        kept = "; ".join(_named(n) for n in set_aside)
        row = _failing(row, f"{lead}: {kept}.", set_aside_fix)
    if unreadable:
        row = _failing(row, unreadable_text(unreadable), UNREADABLE_FIX)
    if lost_at_quit is not None:
        row = _failing(row, lost_at_quit_text(lost_at_quit), LOST_AT_QUIT_FIX)
    return row
