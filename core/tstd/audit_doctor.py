"""Doctor's ``audit`` row: what the hash chain check found (TD-5420)."""

from __future__ import annotations

from .audit_chain import ChainReport
from .audit_doctor_key import (
    BROKEN_FIX,
    KEY_NOT_IN_KEYCHAIN,
    NO_SERVICE_FIX,
    UNANCHORED_FIX,
    key_failures,
    key_warnings,
)
from .audit_tamper import NOTE_FILE, LostAtQuit, TamperNote
from .audit_verify import UNANCHORED_WHY
from .protocol import DiagnosticCheck

# Doctor's key-store words live in audit_doctor_key; callers import them from here.
__all__ = [
    "KEY_NOT_IN_KEYCHAIN",
    "NO_SERVICE_FIX",
    "UNANCHORED_FIX",
    "audit_doctor_row",
    "audit_in_memory_row",
    "audit_unreadable_row",
]

NOT_CHECKED_IN_MEMORY = "The audit log on disk was not checked this run"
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


#: For the log the data-folder key signed, set aside when the key moved (TD-5420,
#: review round 4): an honest switch, so Doctor warns and does not fail.
FOLDER_KEY_FIX = (
    "Nothing was changed: this is the record of moving the audit key to the OS keychain. "
    "Keep the set-aside file, which holds the rows the data-folder key signed. Once you "
    f"no longer need Doctor to mention it, delete {NOTE_FILE} in the data folder."
)
#: The lead when the only set-aside is a folder-key log whose check found a break.
_FOLDER_KEY_BROKEN_LEAD = (
    "The audit log the data-folder key signed was set aside when the audit key moved to "
    "the OS keychain, and the check made then found it broken"
)


def folder_key_text(notes: tuple[TamperNote, ...]) -> str:
    """The sentence naming each folder-key log and its check's result; "" when there is none."""
    named = "; ".join(f"{n.kept_as} ({n.result})" for n in notes if n.folder_key)
    if not named:
        return ""
    return (
        "Set aside when the audit key moved from the data folder to the OS keychain: "
        f"{named}. Its rows are read for spend and both exports, but are not chain-checked here."
    )


def _blocking(notes: tuple[TamperNote, ...]) -> tuple[TamperNote, ...]:
    """The notes that make the row fail: all but an honest switch's folder-key logs."""
    return tuple(n for n in notes if not n.folder_key or n.breaks)


def _with_folder_key(row: DiagnosticCheck, notes: tuple[TamperNote, ...]) -> DiagnosticCheck:
    """``row``, at least warning, naming the folder-key logs and what their check found."""
    text = folder_key_text(notes)
    if not text:
        return row
    return DiagnosticCheck(
        name="audit",
        status="warn" if row.status == "ok" else row.status,
        detail=f"{row.detail.rstrip('.')}. {text}",
        fix=f"{row.fix} {FOLDER_KEY_FIX}" if row.fix else FOLDER_KEY_FIX,
    )


def _named(note: TamperNote) -> str:
    text = f"{note.kept_as} ({note.why})" if note.kept_as else note.why
    return f"{text} ({note.count} times, the last at {note.at})" if note.count > 1 else text


def _set_aside_lead(notes: tuple[TamperNote, ...]) -> tuple[str, str]:
    """Why the logs were set aside, and the fix: a newer TST Desk's is never "changed".

    TD-5421, review round 2: a log whose schema version this build does not
    know is set aside too, and fails Doctor like any set-aside (its rows
    cannot be vouched for here), in words that do not accuse anyone.
    """
    if not notes:
        return _FOLDER_KEY_BROKEN_LEAD, SET_ASIDE_FIX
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
    lead, base = _set_aside_lead(tuple(n for n in report.set_aside if not n.folder_key))
    fix = base
    if report.first_bad is not None:
        now = f"the new log: {report.first_bad.describe()}"
    elif report.not_checked is not None:
        # Never "intact" for a log a lock kept from being read (review round 13).
        now = f"the new log {_not_checked_text(report.not_checked)}"
        fix = f"{base} {NOT_CHECKED_FIX}."
    elif (failures := key_failures(report))[0]:
        # Nor for one whose rows cannot be vouched for (review round 14).
        details, fixes = failures
        now = "in the new log, " + "; ".join(details)
        fix = f"{base} " + ". ".join(fixes) + "."
    else:
        now = f"the new log is intact: {rows}"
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
    row = _with_warnings(_bare_chain_row(report), report)
    if _blocking(report.set_aside):
        return row
    return _with_folder_key(row, report.set_aside)


def _with_warnings(row: DiagnosticCheck, report: ChainReport) -> DiagnosticCheck:
    """``row``, failing, with the key warnings it would otherwise drop."""
    warnings = key_warnings(report)
    if row.status != "fail" or not warnings:
        return row
    detail = row.detail.rstrip(".") + "; " + "; ".join(warnings) + "."
    return DiagnosticCheck(name=row.name, status=row.status, detail=detail, fix=row.fix)


def _unanchored_fix(report: ChainReport) -> str:
    return NO_SERVICE_FIX if report.no_secret_service else UNANCHORED_FIX


def _bare_chain_row(report: ChainReport) -> DiagnosticCheck:
    rows = f"{report.rows_checked} rows checked"
    if _blocking(report.set_aside):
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
        unanchored = report.first_bad.why == UNANCHORED_WHY
        return DiagnosticCheck(
            name="audit",
            status="fail",
            detail=(
                f"The audit log {'cannot be vouched for' if unanchored else 'was changed'}: "
                f"{report.first_bad.describe()} ({rows} before it)."
            ),
            fix=_unanchored_fix(report) if unanchored else BROKEN_FIX,
        )
    details, fixes = key_failures(report)
    warnings = key_warnings(report)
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
    if _blocking(set_aside):
        lead, set_aside_fix = _set_aside_lead(tuple(n for n in set_aside if not n.folder_key))
        kept = "; ".join(_named(n) for n in set_aside)
        row = _failing(row, f"{lead}: {kept}.", set_aside_fix)
    else:
        row = _with_folder_key(row, set_aside)
    if unreadable:
        row = _failing(row, unreadable_text(unreadable), UNREADABLE_FIX)
    if lost_at_quit is not None:
        row = _failing(row, lost_at_quit_text(lost_at_quit), LOST_AT_QUIT_FIX)
    return row
