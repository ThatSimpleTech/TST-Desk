"""What a chain check found (TD-5420): the first bad row, and the report Doctor reads.

Kept apart from :mod:`tstd.audit_chain`, which re-exports them, so the
chain's own module stays the size AGENTS.md asks for.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .audit_key import KeyStore, StoreNote
from .audit_tamper import LostAtQuit, TamperNote

KeyState = Literal["keychain", "file", "none"]


@dataclass(frozen=True)
class BadRow:
    """The first place the chain does not hold. ``rowid`` None is the genesis.

    ``whole_table``: the table itself cannot be trusted (its columns changed).
    """

    table: str
    rowid: int | None
    why: str
    whole_table: bool = False

    def describe(self) -> str:
        if self.whole_table:
            return f"{self.table}: {self.why}"
        where = f"row {self.rowid}" if self.rowid is not None else "its rows before the chain"
        return f"{self.table} {where}: {self.why}"


class ChainBroken(Exception):
    """An export was refused because Doctor's audit row fails (TD-5420)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class ChainReport:
    """What :meth:`AuditStore.verify_chain` found."""

    rows_checked: int
    first_bad: BadRow | None
    unsigned: int
    unsigned_since: float | None
    unchecked: int
    key_source: KeyState
    key_file_unreadable: bool = False
    #: Every audit.db of this folder set aside because its structure changed.
    set_aside: tuple[TamperNote, ...] = ()
    #: Each kept file whose spend cannot be read, and why: every chat pauses.
    unreadable: tuple[tuple[str, str], ...] = ()
    #: Write ops kept in memory through a lock, not yet written.
    waiting: int = 0
    #: Write ops that could not be kept, or never written, this run: Doctor fails.
    lost: int = 0
    #: Write ops noted as lost at a quit, until the note is deleted (review round 8).
    lost_at_quit: LostAtQuit | None = None
    #: What SQLite said when audit.db could not be read for the check just now
    #: (another program holding it locked; review round 12): nothing was checked.
    not_checked: str | None = None
    #: ``audit.key_store``: the keychain, or the data folder by choice.
    key_store: KeyStore = "keychain"
    #: The keychain could not answer because no secret service is running (Linux).
    no_secret_service: bool = False
    #: The start of the key store outage this run is in, if it is in one.
    unavailable_since: float | None = None
    #: Unsigned rows outside every trusted outage window: a break (rule C).
    unsigned_outside: int = 0
    #: The trusted outage windows unsigned rows fell in; ``None`` end: still open.
    outages: tuple[tuple[float, float | None], ...] = ()
    #: Why ``audit.key_store: data_folder`` was not simply applied (rule A).
    key_store_note: StoreNote | None = None
    #: Lines of ``audit.key-store-outages`` that do not parse, so are ignored (round 4).
    outage_lines_ignored: int = 0
    #: Of ``unchecked``: rows ``audit.key`` signed in a log waiting to be set
    #: aside, while the keychain could not say whether it keyed this folder.
    folder_key_unchecked: int = 0
    #: Audit side files in the data folder that are not regular files (or too
    #: large to read), so are neither read nor written (review round 5, defect 3).
    side_files_ignored: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return (
            self.first_bad is None
            and not self.set_aside
            and not self.unreadable
            and self.not_checked is None
        )
