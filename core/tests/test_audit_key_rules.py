"""The four key store rules (TD-5420, A-D) and the security review of f216b50f.

One test per review finding, each failing on f216b50f and passing after:

1. data_folder -> keychain, then the leftover audit.key re-signs keychain rows.
2. a data-folder writer sets data_folder on a keychain-keyed folder and re-signs.
3. one outage on a chained log no longer explains later nulled signatures.
4. an untampered outage run's first row stamped before the outage was found.
5. keychain -> data_folder -> keychain breaks nothing.
6. a locked keychain mints no audit.key.
7. a set-aside file's rows never export as "verified" once its note is gone.

The keychain is always a fake (:mod:`tests.audit_key_helpers`).
"""

from __future__ import annotations

import csv
import time
from pathlib import Path

import pytest

from tests.audit_chain_helpers import add_column, kept_files, raw
from tests.audit_key_helpers import chained, forge, jsonl, refused, switched, turns
from tstd import audit_key, audit_key_store
from tstd.audit import AuditStore
from tstd.audit_chain import ChainBroken
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_integrity import NOT_VERIFIED, VERIFIED
from tstd.audit_key import IntegrityKey
from tstd.audit_key_store import OUTAGES_FILE
from tstd.audit_queries import _COLUMNS, export_csv, export_jsonl
from tstd.audit_switch import HEADS_FILE
from tstd.audit_tamper import NOTE_FILE
from tstd.audit_verify import FOLDER_KEY_WHY, SWITCH_WHY

OUTAGE = "integrity: not verified, key store unavailable "


# ── Finding 1 and rule B: the leftover folder key cannot re-sign ─────────


def test_f1_leftover_folder_key_rewriting_keychain_rows_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A post-switch row signed with the folder key is named; nothing exports."""
    db = tmp_path / "audit.db"
    _, folder_key = switched(db, monkeypatch)
    raw(db, "UPDATE turns SET tokens = 999 WHERE id = 4")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 4, folder_key)
        report = store.verify_chain()
        assert report.first_bad is not None, "f216b50f called this verified"
        assert (report.first_bad.table, report.first_bad.rowid) == ("turns", 4)
        assert report.first_bad.why == FOLDER_KEY_WHY
        assert "was changed" in audit_doctor_row(report).detail
        refused(store, tmp_path, "turns row 4")
    finally:
        store.close()


def test_rule_b_an_old_folder_signed_row_edited_and_resigned_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows up to the pinned head cannot be rewritten, even with the folder key."""
    db = tmp_path / "audit.db"
    _, folder_key = switched(db, monkeypatch)
    raw(db, "UPDATE turns SET tokens = 999 WHERE id = 2")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 2, folder_key)
        report = store.verify_chain()
        assert report.first_bad is not None
        assert (report.first_bad.table, report.first_bad.rowid) == ("turns", 3)
        assert report.first_bad.why == SWITCH_WHY
        refused(store, tmp_path, "turns row 3")
    finally:
        store.close()


def test_rule_b_the_heads_file_changed_vouches_for_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    switched(db, monkeypatch)
    heads = tmp_path / HEADS_FILE
    heads.write_text(heads.read_text() + " ")
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and "audit.key-switch-heads" in report.first_bad.why
    finally:
        store.close()


def test_rule_b_the_switch_mints_a_new_keychain_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring, folder_key = switched(db, monkeypatch)
    minted = ring.items[audit_key.integrity_key_account(tmp_path)]
    assert minted != folder_key.secret.hex()
    kept = audit_key.parse_kept(ring.items[audit_key.folder_key_account(tmp_path)])
    assert kept is not None and kept.key.key_id == folder_key.key_id


# ── Finding 2 and rule A: data_folder on a folder the keychain keyed ─────


def test_f2_data_folder_on_a_keychain_keyed_folder_is_ignored_and_a_resign_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    planted = IntegrityKey(bytes.fromhex("ab" * 32), "file")
    (tmp_path / audit_key.KEY_FILE).write_text("ab" * 32 + "\n")
    (tmp_path / audit_key.KEY_FILE).chmod(0o600)
    store = AuditStore(db, "data_folder")
    try:
        forge(db, store, "turns", 2, planted)
        refused(store, tmp_path, "turns row 2")
        report = store.verify_chain()
        assert report.key_store == "keychain" and report.key_store_note == "keyed"
        assert report.first_bad is not None and report.first_bad.why == FOLDER_KEY_WHY
        assert "data_folder is ignored" in audit_doctor_row(report).detail
    finally:
        store.close()


def test_rule_a_data_folder_ignored_on_a_keyed_folder_and_doctor_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 5)
        report = store.verify_chain()
        assert report.ok and report.key_source == "keychain"
        row = audit_doctor_row(report)
        assert row.status == "warn"
        assert row.detail.endswith(
            "audit.key_store: data_folder is ignored: the OS keychain already holds this "
            "data folder's audit key, so the key stays there. Set audit.key_store: keychain "
            "to stop this warning."
        )
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    assert not (tmp_path / audit_key.KEY_FILE).exists()
    assert jsonl(tmp_path / "u.jsonl")[0]["integrity"] == VERIFIED


# ── Findings 3 and 4, rule C: outage windows ─────────────────────────────


def test_f3_an_old_outage_does_not_explain_later_nulled_signatures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    store = AuditStore(db)  # one outage on a chained log
    try:
        turns(store, 5)
    finally:
        store.close()
    ring.gone = False
    store = AuditStore(db)  # healthy again: rows signed, the window closed
    try:
        turns(store, 6, 7)
        assert export_jsonl(store, tmp_path / "ok.jsonl") == 1
        assert jsonl(tmp_path / "ok.jsonl")[0]["integrity"].startswith(OUTAGE)
    finally:
        store.close()
    raw(db, "UPDATE turns SET tokens = 999 WHERE id = 6")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 6, None)
        with pytest.raises(ChainBroken):
            export_jsonl(store, tmp_path / "refused.jsonl")  # f216b50f: "not verified since"
        report = store.verify_chain()
        assert report.first_bad is None and report.unsigned_outside == 2
        assert "outside any recorded key store outage" in audit_doctor_row(report).detail
        refused(store, tmp_path, "outside any recorded key store outage")
    finally:
        store.close()


def test_f4_a_row_stamped_before_the_outage_was_found_still_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window starts when the run started, in full precision, not at a whole second."""
    db = tmp_path / "audit.db"
    chained(db, monkeypatch)
    started = time.time() - 10.0
    monkeypatch.setattr(audit_key_store, "RUN_STARTED", started, raising=False)
    store = AuditStore(db)
    try:
        # A model call this run stamped before its first write found the outage.
        store.append_model_call("s1", 1, "brain", "m", 5, 0, 5, 0.25, ts=started + 5.0)
        assert export_jsonl(store, tmp_path / "u.jsonl") == 2  # f216b50f refused it
        report = store.verify_chain()
        assert report.unsigned and not report.unsigned_outside
        assert report.unavailable_since == started
    finally:
        store.close()
    (line,) = (tmp_path / OUTAGES_FILE).read_text().splitlines()
    assert line.startswith(f"start {started!r} ") and ",turns=4" in line
    assert all(r["integrity"].startswith(OUTAGE + "since ") for r in jsonl(tmp_path / "u.jsonl"))


def test_rule_c_a_forged_window_vouches_for_nothing_once_the_keychain_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window line no trusted key signed is passed over: nulled rows stay a break."""
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    with (tmp_path / OUTAGES_FILE).open("a") as f:
        f.write(f"window 0.0 {time.time() + 1e6!r} turns=-1:1000000 - {'0' * 16} {'0' * 64}\n")
    raw(db, "UPDATE turns SET tokens = 999 WHERE id = 3")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 3, None)
        refused(store, tmp_path, "outside any recorded key store outage")
    finally:
        store.close()


def test_rule_c_a_moved_start_is_raised_to_the_last_keychain_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An open start moved before the last healthy run cannot reach back over its rows.

    Neither its time nor its rows: with every table's top dropped (``-``), each
    low end is raised to the newest rowid the last keychain read recorded.
    """
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    seen = audit_key_store._time(ring.items[audit_key.seen_account(tmp_path)].split(" ")[1])
    assert seen is not None
    with (tmp_path / OUTAGES_FILE).open("a") as f:
        f.write("start 1.0 - -\n")
    ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.ok
    finally:
        store.close()
    window = (tmp_path / OUTAGES_FILE).read_text().splitlines()[-1].split(" ")
    assert float(window[1]) == seen
    assert window[3] == "-", "no row the last healthy run saw is inside"


# ── Findings 5 and 6, rule D ─────────────────────────────────────────────


def test_f5_keychain_then_data_folder_then_keychain_breaks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 5, 6)
    finally:
        store.close()
    store = AuditStore(db)
    try:
        turns(store, 7)
        report = store.verify_chain()
        assert report.ok and (report.unsigned, report.unchecked) == (0, 0), report.first_bad
        assert audit_doctor_row(report).status == "ok"
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    assert jsonl(tmp_path / "u.jsonl")[0]["integrity"] == VERIFIED


def test_f5_data_folder_during_an_outage_on_a_keyed_folder_stays_unsigned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no secret service, Doctor's other fix: the log's signatures decide (rule A)."""
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 5)
        report = store.verify_chain()
    finally:
        store.close()
    assert not (tmp_path / audit_key.KEY_FILE).exists(), "f216b50f signed with a new audit.key"
    assert report.key_store_note == "signed_elsewhere"
    ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is None and report.unsigned == 1 and not report.unsigned_outside
        assert "was changed" not in audit_doctor_row(report).detail
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()


def test_f6_a_locked_keychain_mints_nothing_and_writes_inside_a_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    ring.locked = True
    store = AuditStore(db)
    try:
        turns(store, 5)
        row = store._conn.execute("SELECT mac, key_id FROM turns WHERE id = 5").fetchone()
        assert row == (None, None)
    finally:
        store.close()
    assert not (tmp_path / audit_key.KEY_FILE).exists(), "f216b50f minted audit.key here"
    assert (tmp_path / OUTAGES_FILE).read_text().startswith("start ")
    ring.locked = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is None and report.unsigned == 1 and not report.unsigned_outside
        assert "was changed" not in audit_doctor_row(report).detail
        assert export_csv(store, tmp_path / "u.csv") == 1
    finally:
        store.close()
    with (tmp_path / "u.csv").open(newline="") as f:
        assert next(csv.DictReader(f))["integrity"].startswith(OUTAGE + "from ")


# ── Finding 7: a set-aside file's rows are not chain-checked ─────────────


def test_f7_a_set_aside_files_rows_never_export_as_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    add_column(db, "turns", "extra TEXT")
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", time.time())
        store.append_model_call("s1", None, "brain", "m", 5, 0, 5, 0.25, ts=time.time())
    finally:
        store.close()
    (kept,) = kept_files(db)
    (tmp_path / NOTE_FILE).unlink()
    raw(kept, "UPDATE model_calls SET cost = 0.01")
    store = AuditStore(db)
    try:
        assert export_csv(store, tmp_path / "u.csv") == 2
    finally:
        store.close()
    with (tmp_path / "u.csv").open(newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = [dict(zip(header, r, strict=True)) for r in reader]
    assert header[-1] == "integrity" and tuple(header) == _COLUMNS
    by_source = {r["source"]: r["integrity"] for r in rows}
    assert by_source["audit.db"] == VERIFIED
    assert by_source[kept.name] == (
        f"{NOT_VERIFIED}, the rows read from {kept.name} are not chain-checked"
    )


def test_the_integrity_column_is_last_in_the_usage_csv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    chained(db, monkeypatch).gone = False
    store = AuditStore(db)
    try:
        export_csv(store, tmp_path / "u.csv")
    finally:
        store.close()
    with (tmp_path / "u.csv").open(newline="") as f:
        header = next(csv.reader(f))
    assert header[-2:] == ["source", "integrity"]
    assert header[:-2] == [
        "session_id", "turn_id", "tier", "model", "prompt_tokens", "cached_prompt_tokens",
        "completion_tokens", "cost", "is_classifier", "ts", "worker_id", "parent_call_id",
    ]  # fmt: skip
