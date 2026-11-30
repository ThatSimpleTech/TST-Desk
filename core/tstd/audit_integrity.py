"""What an export says about its rows' integrity, and when it refuses (TD-5420).

By the manager's decision (the 0.5.14 packaged check): a chain that has not
begun because the key store is unavailable is not tampering. An export is
refused only when the chain is actually broken; when verification was not
possible, both exports work and say so: ``integrity: not verified, key
store unavailable since <time>``.

- Broken, refused: a row that fails its link, hash or signature, a genesis
  that does not hold, a chain marker removed (``REMOVED``), a table whose
  columns changed, or a set-aside log that was changed (``tampered``) or
  could not be opened (``damaged``; kept as before: a damaged file cannot be
  told from a deliberately damaged one). A kept file whose spend cannot be
  read is refused as before, since a short export would understate spend.
- Not checked just now (another program held audit.db): refused as before.
  Nothing was read, so a break could hide; the next try checks it.
- Not verified, handed out: the chain could not begin over the old rows
  because the keychain could not say whether it was chained (``UNANCHORED``);
  a log a newer TST Desk wrote, set aside; a run that records in memory.
- Rows whose key is not here (``unchecked``) are not verified when this
  folder recorded its key store unavailable, or ``audit.key_store`` is
  ``data_folder`` (the keychain's key is then not asked for); otherwise the
  key store answered and holds no such key: a break. With the keychain
  unreadable, a made-up key id cannot be told from the keychain's own.
- Unsigned rows are not verified only when this folder recorded its key
  store unavailable at or before the first of them
  (:mod:`tstd.audit_key_store`). Without such a record they are treated as
  a break: nulling a MAC and rehashing the rows after it needs no key.
  With one, a MAC nulled on a row written after that time cannot be told
  from a row written unsigned, nor can a record written by someone who can
  write the data folder.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from .audit_report import ChainReport
from .audit_tamper import TamperNote
from .audit_verify import UNANCHORED_WHY

VERIFIED = "integrity: verified"
#: The key that verified the rows is in the data folder (``audit.key``).
VERIFIED_FOLDER_KEY = "integrity: verified, with the key in the data folder"
NOT_VERIFIED = "integrity: not verified"
BROKEN = "integrity: broken"
_KEY_STORE = "key store unavailable"
_NEWER = "a log written by a newer TST Desk is read but cannot be checked here"
_IN_MEMORY = "this run keeps its audit records in memory, so the log on disk was not checked"
_NOT_CHECKED = "audit.db could not be read for the check just now"


@dataclass(frozen=True)
class Integrity:
    """The header line, and whether the usage export refuses."""

    text: str
    refuse: bool = False


def since_text(stamp: float | None) -> str:
    """``key store unavailable since <ISO-8601 UTC>``, or without a time it cannot show."""
    if stamp is None:
        return _KEY_STORE
    try:
        when = datetime.fromtimestamp(stamp, tz=UTC).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return _KEY_STORE
    return f"{_KEY_STORE} since {when}"


def _tampered(notes: Sequence[TamperNote]) -> bool:
    return any(not n.newer for n in notes)


def _not_verified(reasons: list[str]) -> Integrity:
    return Integrity(f"{NOT_VERIFIED}, {'; '.join(reasons)}")


def _unchecked_explained(report: ChainReport) -> bool:
    return report.unavailable_since is not None or report.key_store == "data_folder"


def _unsigned_explained(report: ChainReport) -> bool:
    since, first = report.unavailable_since, report.unsigned_since
    return since is not None and first is not None and first >= since


def of_report(report: ChainReport) -> Integrity:
    """The verdict on a chain check of the log TST Desk records in."""
    bad = report.first_bad
    unanchored = bad is not None and bad.why == UNANCHORED_WHY
    if (bad is not None and not unanchored) or _tampered(report.set_aside) or report.unreadable:
        return Integrity(BROKEN, refuse=True)
    if report.not_checked is not None:
        return Integrity(f"{NOT_VERIFIED}, {_NOT_CHECKED}", refuse=True)
    if report.unsigned and not _unsigned_explained(report):
        return Integrity(BROKEN, refuse=True)
    if report.unchecked and not _unchecked_explained(report):
        return Integrity(BROKEN, refuse=True)
    reasons: list[str] = []
    if unanchored or report.unchecked or report.unsigned:
        reasons.append(since_text(report.unavailable_since))
    if report.set_aside:
        reasons.append(_NEWER)
    if reasons:
        return _not_verified(reasons)
    return Integrity(VERIFIED_FOLDER_KEY if report.key_source == "file" else VERIFIED)


def of_in_memory(unreadable: Sequence[object], notes: Sequence[TamperNote]) -> Integrity:
    """A run in memory has no chain on disk to check: refused as Doctor's row fails."""
    if unreadable or _tampered(notes):
        return Integrity(BROKEN, refuse=True)
    return _not_verified([_IN_MEMORY, *([_NEWER] if notes else [])])
