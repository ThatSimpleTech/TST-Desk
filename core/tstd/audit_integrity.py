"""What an export says about its rows' integrity (TD-5420).

By the manager's decisions (0.5.14): neither export refuses for integrity.
The audit export names any break in its header; the usage export marks each
record. A chain that has not begun because the key store is unavailable is
not tampering: ``integrity: not verified, key store unavailable since
<time>``. A real break reads ``integrity: broken`` (Doctor, the audit
export) and :data:`CHECK_FAILED` on each usage record.

- Broken: a row that fails its link, hash or signature, a genesis
  that does not hold, a chain marker removed (``REMOVED``), a table whose
  columns changed, or a set-aside log that was changed (``tampered``) or
  could not be opened (``damaged``; a damaged file cannot be told from a
  deliberately damaged one). A kept file whose rows cannot be read at all
  still stops the usage export (a short export would understate spend):
  that is a read error, not an integrity verdict.
- Not checked just now (another program held audit.db): not verified.
  Nothing was read, so a break could hide; the next try checks it.
- Not verified: the chain could not begin over the old rows
  because the keychain could not say whether it was chained (``UNANCHORED``);
  a log a newer TST Desk wrote, set aside; a run that records in memory.
- Rows whose key is not here (``unchecked``) are not verified when this run
  is in a key store outage; otherwise the key store answered and holds no
  such key: a break. With the keychain unreadable, a made-up key id cannot be
  told from the keychain's own.
- Unsigned rows are not verified only inside a trusted outage window
  (rule C, :mod:`tstd.audit_key_store`): one a key the run trusts signed,
  or, during an outage, any the data folder holds. An unsigned row outside
  every window is a break: nulling a MAC and rehashing the rows after it
  needs no key.

A row read from a file the check did not cover (a kept file, writes kept in
memory) is never "verified": :func:`downgraded` says so, record by record in
the usage export and once in the audit export's header.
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
#: The usage export's word for a real break, on each record of the checked
#: log: it never refuses (the manager, 0.5.14), and Doctor names the cause,
#: which is not always an edit (a removed marker, a damaged set-aside file).
CHECK_FAILED = "integrity: not verified, the chain check failed"
_KEY_STORE = "key store unavailable"
_NEWER = "a log written by a newer TST Desk is read but cannot be checked here"
_IN_MEMORY = "this run keeps its audit records in memory, so the log on disk was not checked"
_NOT_CHECKED = "audit.db could not be read for the check just now"


@dataclass(frozen=True)
class Integrity:
    """The header line."""

    text: str


def _iso(stamp: float) -> str | None:
    try:
        return datetime.fromtimestamp(stamp, tz=UTC).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return None


def since_text(stamp: float | None) -> str:
    """``key store unavailable since <ISO-8601 UTC>``, or without a time it cannot show."""
    when = _iso(stamp) if stamp is not None else None
    return f"{_KEY_STORE} since {when}" if when is not None else _KEY_STORE


def window_text(start: float, end: float | None) -> str:
    """One outage window: ``since <start>`` while open, ``from <start> to <end>`` after."""
    if end is None:
        return since_text(start)
    first, last = _iso(start), _iso(end)
    if first is None or last is None:
        return _KEY_STORE
    return f"{_KEY_STORE} from {first} to {last}"


def downgraded(text: str, names: Sequence[str]) -> str:
    """``text``, never "verified" for rows read from ``names``, files no check covered."""
    if not names:
        return text
    why = f"the rows read from {', '.join(names)} are not chain-checked"
    if text in (VERIFIED, VERIFIED_FOLDER_KEY):
        return f"{NOT_VERIFIED}, {why}"
    if text.startswith(NOT_VERIFIED):
        return f"{text}; {why}"
    return text


def _tampered(notes: Sequence[TamperNote]) -> bool:
    """A real break: a log set aside as changed or damaged, not a newer TST Desk's."""
    return any(not n.newer for n in notes)


def _not_verified(reasons: list[str]) -> Integrity:
    return Integrity(f"{NOT_VERIFIED}, {'; '.join(reasons)}")


def of_report(report: ChainReport) -> Integrity:
    """The verdict on a chain check of the log TST Desk records in."""
    bad = report.first_bad
    unanchored = bad is not None and bad.why == UNANCHORED_WHY
    if (bad is not None and not unanchored) or _tampered(report.set_aside) or report.unreadable:
        return Integrity(BROKEN)
    if report.not_checked is not None:
        return Integrity(f"{NOT_VERIFIED}, {_NOT_CHECKED}")
    if report.unsigned_outside:
        return Integrity(BROKEN)
    if report.unchecked and report.unavailable_since is None:
        return Integrity(BROKEN)
    reasons: list[str] = []
    if unanchored or report.unchecked:
        reasons.append(since_text(report.unavailable_since))
    for start, end in report.outages if report.unsigned else ():
        text = window_text(start, end)
        if text not in reasons:
            reasons.append(text)
    if any(n.newer for n in report.set_aside):
        reasons.append(_NEWER)
    if reasons:
        return _not_verified(reasons)
    return Integrity(VERIFIED_FOLDER_KEY if report.key_source == "file" else VERIFIED)


def of_in_memory(unreadable: Sequence[object], notes: Sequence[TamperNote]) -> Integrity:
    """A run in memory has no chain on disk to check: broken where Doctor's row fails."""
    if unreadable or _tampered(notes):
        return Integrity(BROKEN)
    return _not_verified([_IN_MEMORY, *([_NEWER] if any(n.newer for n in notes) else [])])
