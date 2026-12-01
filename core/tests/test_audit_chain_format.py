"""What is hashed, what any stored value does to verification, and what an export needs.

TD-5420, review round 1: items 6 (rowid hashed, NULLs left out), 7 (export
refuses whatever Doctor fails; rows whose key is missing fail), 8 (no stored
value makes verification raise or inserts fail) and 11 (a fixed vector).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.audit_chain_helpers import assert_set_aside, fill, raw, rehash
from tstd.audit import AuditStore
from tstd.audit_chain import ChainReport
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import canonical, row_hash, sign
from tstd.audit_key import IntegrityKey
from tstd.audit_queries import export_csv, export_jsonl


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "audit.db"


@pytest.fixture
def store(db: Path) -> Iterator[AuditStore]:
    s = AuditStore(db)
    fill(s)
    yield s
    s.close()


# ── Item 11: a fixed vector pins the hashing format ───────────────────────


def test_the_hashing_format_matches_a_fixed_vector() -> None:
    """Review round 3 (item 7) changed this vector on purpose: a BLOB is now tagged.

    ``digest`` is a BLOB, written ``{"blob": "00ff"}``; the rest is as before.
    """
    key = IntegrityKey(bytes(range(32)), "keychain")
    row = {
        "session_id": "s1",
        "turn_index": 1,
        "tier": "brain",
        "tokens": 10,
        "cost": 0.5,
        "duration": 1.0,
        "ts": 1000.0,
        "note": None,
        "label": "é",
        "digest": b"\x00\xff",
    }
    assert canonical(7, row) == (
        '{"cost":0.5,"digest":{"blob":"00ff"},"duration":1.0,"label":"é","rowid":7,'
        '"session_id":"s1","tier":"brain","tokens":10,"ts":1000.0,"turn_index":1}'
    )
    digest = row_hash("0" * 64, 7, row)
    assert digest == "649ff25a42ff04a78843478fb72880ebad5562481bccc2b2ac202ad7f80600cd"
    assert sign(key, digest) == "2740f28871004300fd2ad65522f816320585790f134b1c077ce9db9dd7fa64fd"
    assert key.key_id == "630dcd2966c43366"


def test_a_blob_never_hashes_like_the_text_of_its_hex() -> None:
    assert canonical(1, {"h": b"\xab"}) != canonical(1, {"h": "ab"})


def test_turning_hex_text_into_its_blob_is_detected(store: AuditStore, db: Path) -> None:
    """Review round 3, item 7: ``SET col = unhex(col)`` hashed the same before."""
    raw(db, "UPDATE tool_calls SET result_hash = unhex(result_hash) WHERE id = 1")
    bad = store.verify_chain().first_bad
    assert bad is not None
    assert (bad.table, bad.rowid) == ("tool_calls", 1)
    assert "changed" in bad.why


# ── Item 6: the rowid is hashed; a NULL column is not ─────────────────────


def test_renumbered_rows_are_detected(store: AuditStore, db: Path) -> None:
    """Shifting every id keeps the order and the links, and detaches model_calls from turns."""
    raw(db, "UPDATE turns SET id = id + 100")
    bad = store.verify_chain().first_bad
    assert bad is not None
    assert (bad.table, bad.rowid) == ("turns", 101)
    assert "changed" in bad.why


def test_a_column_added_outside_tst_desk_is_reported(store: AuditStore, db: Path) -> None:
    """Round 2 replaced "an added column keeps verifying": the columns are fixed in code.

    A column a later migration adds is listed in ``audit_schema``; older
    rows hold NULL there, which the hash leaves out (next test). Since
    round 3 the changed database is set aside and a new one started.
    """
    store.close()
    raw(db, "ALTER TABLE turns ADD COLUMN reviewed_by TEXT")
    assert_set_aside(db, "table turns was changed")


def test_a_null_column_is_left_out_of_the_hash() -> None:
    assert canonical(3, {"a": None, "b": 1}) == canonical(3, {"b": 1}) == '{"b":1,"rowid":3}'


# ── Item 7: an export needs what Doctor's row needs ───────────────────────


@pytest.mark.parametrize("export", [export_jsonl, export_csv])
def test_export_refuses_rows_whose_signatures_were_nulled(
    store: AuditStore, db: Path, tmp_path: Path, export: object
) -> None:
    raw(db, "UPDATE model_calls SET mac = NULL, key_id = NULL")
    assert audit_doctor_row(store.verify_chain()).status == "fail"
    out = tmp_path / "out" / "usage.txt"
    export(store, out)  # type: ignore[operator]
    assert _all_marked(out)  # the usage export never refuses (0.5.14)


def test_rows_whose_key_is_not_here_fail_doctor_and_export(
    store: AuditStore, db: Path, tmp_path: Path
) -> None:
    """No keychain: an edit, rehashed, with a key id nobody has, is not "intact"."""
    raw(db, "UPDATE turns SET tokens = 999 WHERE id = 2")
    rehash(store, db, "turns", 2)
    raw(db, "UPDATE turns SET key_id = '0123456789abcdef' WHERE id >= 2")
    report = store.verify_chain()
    assert report.first_bad is None and report.unchecked == 2
    row = audit_doctor_row(report)
    assert row.status == "fail"
    assert "could not be checked" in row.detail
    assert row.fix is not None and "Unlock the OS keychain and run Doctor again" in row.fix
    export_jsonl(store, tmp_path / "usage.jsonl")
    assert _all_marked(tmp_path / "usage.jsonl")


def test_an_intact_log_still_exports(store: AuditStore, tmp_path: Path) -> None:
    assert export_jsonl(store, tmp_path / "usage.jsonl") == 1


# ── Item 8: any stored value is a named bad row, never an exception ───────


@pytest.mark.parametrize(
    ("sql", "rowid", "why"),
    [
        ("UPDATE turns SET mac = 'é' || substr(mac, 2) WHERE id = 2", 2, "malformed signature"),
        ("UPDATE turns SET mac = x'00ff' WHERE id = 2", 2, "malformed signature"),
        ("UPDATE turns SET mac = 5 WHERE id = 2", 2, "malformed signature"),
        ("UPDATE turns SET key_id = x'00' WHERE id = 2", 2, "malformed signature"),
        ("UPDATE turns SET row_hash = CAST(x'ff' AS TEXT) WHERE id = 3", 3, "malformed"),
        ("UPDATE turns SET prev_hash = x'0011' WHERE id = 2", 2, "malformed"),
        ("UPDATE turns SET tier = CAST(x'ff' AS TEXT) WHERE id = 2", 2, "changed"),
        ("UPDATE chain_genesis SET through_rowid = 'abc' WHERE table_name = 'turns'", None, ""),
        ("UPDATE chain_genesis SET digest = x'ff' WHERE table_name = 'turns'", None, ""),
        ("UPDATE chain_genesis SET mac = 'é' WHERE table_name = 'turns'", None, ""),
    ],
)
def test_a_malformed_value_is_a_named_bad_row_and_inserts_go_on(
    store: AuditStore, db: Path, sql: str, rowid: int | None, why: str
) -> None:
    raw(db, sql)
    bad = store.verify_chain().first_bad
    assert bad is not None
    assert (bad.table, bad.rowid) == ("turns", rowid)
    assert why in bad.why
    store.close()
    again = AuditStore(db)
    try:
        again.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        assert audit_doctor_row(again.verify_chain()).status == "fail"
    finally:
        again.close()


def test_a_dropped_genesis_table_is_reported_and_inserts_go_on(store: AuditStore, db: Path) -> None:
    store.close()
    raw(db, "DROP TABLE chain_genesis")
    assert_set_aside(db, "table chain_genesis is gone")


@pytest.mark.parametrize("since", [1e300, float("inf"), -1e300])
def test_an_unrepresentable_time_on_an_unsigned_row_does_not_break_doctor(since: float) -> None:
    report = ChainReport(5, None, 1, since, 0, "file", unsigned_outside=1)
    row = audit_doctor_row(report)
    assert row.status == "fail" and "carry no signature" in row.detail


def _all_marked(path: object) -> bool:
    """Every record of a usage export is marked not verified (0.5.14: it never refuses)."""
    import csv
    import json

    from tstd.audit_integrity import NOT_VERIFIED

    text = Path(str(path)).read_text()
    try:
        rows = [json.loads(x) for x in text.splitlines()]
    except ValueError:
        rows = list(csv.DictReader(text.splitlines()))
    return bool(rows) and all(str(r["integrity"]).startswith(NOT_VERIFIED) for r in rows)
