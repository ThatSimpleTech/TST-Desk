"""Doctor's words for the audit key store (TD-5420): failures, warnings and fixes.

Kept apart from :mod:`tstd.audit_doctor`, which uses them, so each stays
the size AGENTS.md asks for.
"""

from __future__ import annotations

from datetime import datetime

from .audit_report import ChainReport

KEY_NOT_IN_KEYCHAIN = "integrity key not in the OS keychain"
UNANCHORED_FIX = (
    "Unlock the OS keychain and restart TST Desk, then run Doctor again. Until then the "
    "rows of these tables cannot be vouched for."
)

#: The keychain could not answer because no secret service is running (Linux;
#: the 0.5.14 packaged check). Said instead of the unlock fixes.
NO_SERVICE_FIX = (
    "No secret service is running. Start your keyring once and restart TST Desk, "
    "or set audit.key_store: data_folder."
)

BROKEN_FIX = (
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


def _outages(report: ChainReport) -> str:
    """`` (since <time>)`` or `` (from <time> to <time>)``, each window unsigned rows fell in."""
    spans = []
    for start, end in report.outages:
        first = _when(start).removeprefix(" since ")
        if not first:
            continue
        last = _when(end).removeprefix(" since ") if end is not None else ""
        spans.append(f"from {first} to {last}" if last else f"since {first}")
    return f" ({', '.join(spans)})" if spans else ""


def _store_note(report: ChainReport) -> str | None:
    """Rule A: what Doctor says when audit.key_store: data_folder was not simply applied."""
    if report.key_store_note == "keyed":
        return (
            "audit.key_store: data_folder is ignored: the OS keychain already holds this "
            "data folder's audit key, so the key stays there. Set audit.key_store: keychain "
            "to stop this warning"
        )
    if report.key_store_note == "keyed_here":
        return (
            "this data folder records that the OS keychain keyed it (audit.keychain-keyed), "
            "so the key in the data folder is not used, whatever audit.key_store says; while "
            "the keychain cannot be used, new rows are recorded unsigned"
        )
    if report.key_store_note == "signed_elsewhere":
        return (
            "audit.key_store: data_folder is ignored: the OS keychain could not be asked "
            "whether it keyed this data folder, and this log carries signatures by a key that "
            "is not audit.key, so its key stays in the keychain"
        )
    if report.key_store_note == "unconfirmed":
        return (
            "the OS keychain could not be asked whether it already holds this data folder's "
            "key, so audit.key_store: data_folder is used; the first run that can ask it "
            "checks again"
        )
    return None


def key_failures(report: ChainReport) -> tuple[list[str], list[str]]:
    """What makes the row fail, and the fixes for it."""
    details: list[str] = []
    fixes: list[str] = []
    elsewhere = report.unchecked - report.folder_key_unchecked
    if elsewhere:
        details.append(
            f"{elsewhere} audit rows could not be checked: their integrity key is not "
            "available here, so they cannot be vouched for"
        )
        fixes.append(
            "Unlock the OS keychain and run Doctor again. Rows signed on another computer or "
            "in another data folder can only be checked there"
        )
    if report.folder_key_unchecked:
        # Round 5, defect 1: never trusted while a keychain helper is installed.
        details.append(
            f"{report.folder_key_unchecked} audit rows are signed with the key in the data "
            "folder (audit.key), and the OS keychain could not be asked whether it keyed this "
            "folder, so they cannot be vouched for"
        )
        fixes.append(
            "Unlock the OS keychain and restart TST Desk: if it never keyed this folder, the "
            "log is then checked with audit.key and set aside; if it did, those rows read as "
            "changed"
        )
    inside = report.unsigned - report.unsigned_outside
    if inside:
        # Rule C: written while the key store could not be used, inside a
        # recorded outage window. Not shown changed; still not evidence.
        details.append(
            f"{inside} audit rows carry no signature: they were written while the key store "
            f"was unavailable{_outages(report)}, so they cannot be vouched for"
        )
        fixes.append("Make the OS keychain available so new rows are signed")
    if report.unsigned_outside:
        # Nulling a MAC and rehashing the rows after it needs no key.
        details.append(
            f"{report.unsigned_outside} audit rows carry no signature"
            f"{_when(report.unsigned_since)} outside any recorded key store outage, so "
            "they were changed after they were written"
        )
        fixes.append(BROKEN_FIX.rstrip("."))
    if report.no_secret_service and fixes and not report.unsigned_outside:
        # The keychain did not answer at all: say what to do, not "unlock it".
        fixes = [NO_SERVICE_FIX.rstrip(".")]
    return details, fixes


def _ignored_text(count: int) -> str:
    """Review round 4: lines of the outages file that do not parse, named once."""
    lines = f"{count} line{'s' if count != 1 else ''}"
    return (
        f"{lines} of audit.key-store-outages in the data folder {'are' if count != 1 else 'is'} "
        "not an outage record TST Desk wrote, so ignored: no row is vouched for by them"
    )


def _side_file_text(name: str) -> str:
    """Review round 5, defect 3: a side file that is not a regular file (or too large)."""
    if name == "audit.keychain-keyed":
        then = "it does not count as the record that the OS keychain keyed this folder"
    else:
        then = "no key store outage is read from it or recorded in it"
    return (
        f"{name} in the data folder is not a regular file of the size TST Desk writes, so "
        f"it is ignored: {then}. Remove it and restart TST Desk"
    )


def key_warnings(report: ChainReport) -> list[str]:
    note = _store_note(report)
    warnings: list[str] = [note] if note is not None else []
    if report.outage_lines_ignored:
        warnings.append(_ignored_text(report.outage_lines_ignored))
    warnings += [_side_file_text(name) for name in report.side_files_ignored]
    if report.key_source == "file" and report.key_store == "data_folder":
        warnings.append(
            f"{KEY_NOT_IN_KEYCHAIN}: it is in audit.key in the data folder, as "
            "audit.key_store: data_folder chose, so anyone who can write that folder can "
            "rewrite the log unseen. Set audit.key_store: keychain and restart TST Desk to "
            "keep new rows' key in the OS keychain"
        )
    elif report.key_source == "file":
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
