"""TD-5569: the words of a deleted chat leave the search file beside the work.

TD-5568 rewrote the file before a deletion was answered, and every other
chat waited for it; a file of an earlier version kept its deleted words until
the next deletion. Read from outside: the bytes of every file of the folder.
"""

from __future__ import annotations

import asyncio
import errno
import os
import random
import shutil
import sqlite3
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, ask, eventually, window
from tstd import daemon as daemon_module
from tstd import deletion_note, session_index
from tstd.protocol import AssistantDelta, AssistantRetract, DaemonEvent, UserTurn
from tstd.session_index import INDEX_FILE, SessionIndex


def _user(sid: str, seq: int, text: str) -> DaemonEvent:
    return UserTurn(session_id=sid, turn_id=f"t{seq}", content=text, seq=seq)


def _holding(folder: Path, word: str) -> list[str]:
    found = []
    for path in folder.rglob("*"):
        try:
            if path.is_file() and word.encode() in path.read_bytes().lower():
                found.append(path.name)
        except FileNotFoundError:
            continue  # the new file took the old one's place just now
    return sorted(found)


def _hits(index: SessionIndex, word: str) -> set[tuple[str, int]]:
    return {(h.session_id, h.turn) for h in index.search(word, limit=500, per_session=500)}


def _fill(index: SessionIndex) -> None:
    for n in range(1, 41):  # enough that the word lists are merged and pages split
        index.observe(_user("gone", n, f"the shed key is zebrafinch{n}"))
        index.observe(_user("kept", n, f"the gate is shut hedgehog{n}"))


def _as_before(folder: Path) -> None:
    """A deletion the way versions before TD-5568 did it, in a file as they made it."""
    conn = sqlite3.connect(folder / INDEX_FILE)
    with conn:
        conn.execute("DELETE FROM messages WHERE session_id = 'gone'")
        conn.execute("DELETE FROM indexed_sessions WHERE session_id = 'gone'")
        conn.execute("DELETE FROM meta WHERE key != 'schema_version'")
    conn.close()


class Held:
    """Stops the cleaning at one of its steps until :meth:`go`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
        self.reached, self._go = threading.Event(), threading.Event()
        owner: Any = SessionIndex if hasattr(SessionIndex, step) else session_index
        real = getattr(owner, step)

        def held(*args: Any) -> Any:
            if not self.reached.is_set():
                self.reached.set()
                assert self._go.wait(20)
            return real(*args)

        monkeypatch.setattr(owner, step, held)

    def go(self) -> None:
        self._go.set()


def test_a_file_of_an_earlier_version_is_cleaned_once(tmp_path: Path) -> None:
    first = SessionIndex(tmp_path)
    _fill(first)
    first.close()
    _as_before(tmp_path)
    assert _holding(tmp_path, "zebrafinch") == [INDEX_FILE]

    index = SessionIndex(tmp_path)
    try:
        index.clear_words()
        assert _holding(tmp_path, "zebrafinch") == []
        assert _hits(index, "hedgehog39") == {("kept", 39)}
        assert index.indexed_seq("kept") == 40
        cleaned = (tmp_path / INDEX_FILE).stat().st_ino
        index.clear_words()
        assert (tmp_path / INDEX_FILE).stat().st_ino == cleaned, "written anew for nothing"
    finally:
        index.close()


def test_a_new_file_has_nothing_to_clean(tmp_path: Path) -> None:
    index = SessionIndex(tmp_path)
    try:
        assert not index.words_left() and not (tmp_path / INDEX_FILE).exists()
        _fill(index)
        assert not index.words_left()
    finally:
        index.close()


def test_chats_of_any_size_deleted_in_any_order_leave_no_word(tmp_path: Path) -> None:
    rng = random.Random(5)
    index = SessionIndex(tmp_path)
    alive: dict[str, int] = {}
    gone: list[str] = []
    try:
        for step in range(60):
            if alive and rng.random() < 0.3:
                sid = rng.choice(sorted(alive))
                del alive[sid]
                gone.append(f"{sid}word")
                index.forget(sid)
                index.clear_words()
                assert [w for w in gone if _holding(tmp_path, w)] == []
                assert _hits(index, "every") == {
                    (s, turn) for s, n in alive.items() for turn in range(1, n + 1)
                }
                continue
            sid = rng.choice(sorted(alive)) if alive and rng.random() < 0.5 else f"c{step}x"
            for _ in range(rng.choice((1, 3, 20))):
                seq = alive[sid] = alive.get(sid, 0) + 1
                words = " ".join(
                    f"{sid}word{rng.randrange(400)}" for _ in range(rng.choice((2, 90)))
                )
                index.observe(_user(sid, seq, f"every {words}"))
        assert len(gone) > 8
    finally:
        index.close()


@pytest.mark.parametrize("seed", [0, 5, 6, 8])
def test_no_word_stays_in_a_small_file(tmp_path: Path, seed: int) -> None:
    """TD-5606: merging the word lists left the marks of deleted words in some small files."""
    rng = random.Random(seed)
    index = SessionIndex(tmp_path)
    seqs = dict.fromkeys(("k0", "k1", "k2"), 0)

    def write(sid: str, messages: int) -> None:
        for _ in range(messages):
            seqs[sid] = seq = seqs.get(sid, 0) + 1
            words = [f"{sid}w{rng.randrange(10**6)}" for _ in range(rng.randint(3, 25))]
            index.observe(_user(sid, seq, " ".join(words)))

    for sid in list(seqs):
        write(sid, rng.randint(1, 10))
    for n in range(3):
        write(f"gone{n}", rng.randint(1, 20))
        index.remove(f"gone{n}")
        assert _holding(tmp_path, "gone") == [], n
    index.close()


def test_a_deletion_by_an_earlier_version_is_noted_in_the_file(tmp_path: Path) -> None:
    """TD-5606: it deletes the rows and knows no note; the note went on saying "none"."""
    index = SessionIndex(tmp_path)
    _fill(index)
    index.remove("another")
    index.close()
    conn = sqlite3.connect(tmp_path / INDEX_FILE)
    with conn:
        conn.execute("DELETE FROM messages WHERE session_id = 'gone'")
        conn.execute("DELETE FROM indexed_sessions WHERE session_id = 'gone'")
    conn.close()
    assert _holding(tmp_path, "zebrafinch")

    after = SessionIndex(tmp_path)
    assert after.words_left()
    after.clear_words()
    assert not after.words_left()
    assert _holding(tmp_path, "zebrafinch") == []
    assert _hits(after, "hedgehog7") == {("kept", 7)}
    after.close()


@pytest.mark.parametrize("another_deleted", [False, True])
@pytest.mark.parametrize("step", ["_drop_words", "_bring_up"])
def test_chats_write_and_search_while_the_words_are_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, another_deleted: bool
) -> None:
    index = SessionIndex(tmp_path)
    _fill(index)
    index.observe(
        AssistantDelta(session_id="kept", delta="a wrong start", response_id="r1", seq=41)
    )
    index.flush()
    index.forget("gone")
    held = Held(monkeypatch, step)
    clearing = threading.Thread(target=index.clear_words)
    clearing.start()
    try:
        assert held.reached.wait(20)
        # None of these waits for it, or this test would stand still here.
        index.observe(
            AssistantRetract(session_id="kept", response_id="r1", reason="stream_stalled", seq=42)
        )
        index.observe(_user("kept", 43, "written meanwhile"))  # it may get the retracted row's id
        index.observe(_user("new", 1, "a new chat meanwhile"))
        assert _hits(index, "hedgehog7") == {("kept", 7)}
        if another_deleted:
            index.observe(_user("later", 1, "deleted meanwhile too, oystercatcher"))
            index.forget("later")
            index.clear_words()  # another one is at it: no wait
    finally:
        held.go()
        clearing.join(20)
    assert not clearing.is_alive()
    assert _holding(tmp_path, "zebrafinch") == _holding(tmp_path, "oystercatcher") == []
    assert _hits(index, "meanwhile") == {("kept", 41), ("new", 1)}
    assert _hits(index, "wrong") == set()
    index.observe(_user("kept", 44, "and after it"))
    assert _hits(index, "after") == {("kept", 42)}
    index.close()
    check = sqlite3.connect(tmp_path / INDEX_FILE)
    assert check.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    check.execute("INSERT INTO messages_fts(messages_fts, rank) VALUES ('integrity-check', 1)")
    check.close()


@pytest.mark.parametrize("step", ["_drop_words", "_bring_up", "_swap"])
def test_a_hard_stop_in_the_middle_is_made_good_by_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    data, stopped = tmp_path / "data", tmp_path / "stopped"
    data.mkdir()
    index = SessionIndex(data)
    _fill(index)
    index.forget("gone")
    held = Held(monkeypatch, step)
    clearing = threading.Thread(target=index.clear_words)
    clearing.start()
    assert held.reached.wait(20)
    shutil.copytree(data, stopped)  # the files as a power cut would leave them
    held.go()
    clearing.join(20)
    index.close()
    assert _holding(stopped, "zebrafinch")

    after = SessionIndex(stopped)
    after.clear_words()
    assert _holding(stopped, "zebrafinch") == []
    assert _hits(after, "hedgehog39") == {("kept", 39)}
    after.close()
    assert [path.name for path in stopped.iterdir()] == [INDEX_FILE]


def test_the_words_go_although_another_program_has_the_file_open(tmp_path: Path) -> None:
    index = SessionIndex(tmp_path)
    _fill(index)
    other = sqlite3.connect(tmp_path / INDEX_FILE)
    assert other.execute("SELECT count(*) FROM messages").fetchone() == (80,)
    index.forget("gone")
    index.clear_words()
    assert _holding(tmp_path, "zebrafinch") == []
    assert other.execute("SELECT count(*) FROM messages").fetchone() == (40,)
    other.close()
    index.close()


def test_closing_the_file_clears_first(tmp_path: Path) -> None:
    index = SessionIndex(tmp_path)
    _fill(index)
    index.forget("gone")
    index.close()
    assert _holding(tmp_path, "zebrafinch") == []
    assert [path.name for path in tmp_path.iterdir()] == [INDEX_FILE]


@pytest.mark.parametrize("open_elsewhere", [False, True])
def test_a_close_that_has_no_time_leaves_the_words_to_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_elsewhere: bool
) -> None:
    """TD-5606: with many chats it takes seconds, and a quit has five for everything."""
    index = SessionIndex(tmp_path)
    _fill(index)
    other = sqlite3.connect(tmp_path / INDEX_FILE)  # then the file itself is written anew
    if open_elsewhere:
        other.execute("SELECT count(*) FROM messages").fetchone()
        monkeypatch.setattr(SessionIndex, "_write_anew", SessionIndex._rewrite_in_place)
    index.forget("gone")
    monkeypatch.setattr(session_index, "_LATE_EVERY", 1)
    index.close(within=0)
    other.close()
    assert not (tmp_path / f"{INDEX_FILE}.new").exists()

    monkeypatch.undo()
    again = SessionIndex(tmp_path)
    try:
        assert again.words_left()
        assert _hits(again, "hedgehog39") == {("kept", 39)}
        again.clear_words()
        assert _holding(tmp_path, "zebrafinch") == []
        assert len(_hits(again, "gate")) == 40
    finally:
        again.close()


@pytest.mark.parametrize("late_after", ["_bring_up", None])
def test_the_words_go_with_one_wait_for_the_disk_and_none_when_it_is_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_after: str | None
) -> None:
    """TD-5603: SQLite waited after each step, and a quit with a busy disk was cut off."""
    waits: list[Path] = []
    to_disk = session_index._to_disk

    def waited(new: Path) -> None:
        waits.append(new)
        to_disk(new)

    monkeypatch.setattr(session_index, "_to_disk", waited)
    index = SessionIndex(tmp_path)
    _fill(index)
    index.forget("gone")
    if late_after is not None:
        step = getattr(session_index, late_after)

        def slow(*args: object) -> None:
            step(*args)
            index._clear_until = 0.0  # the disk took all the time there was

        monkeypatch.setattr(session_index, late_after, slow)
    index.close(within=60, until=0.0)
    assert len(waits) == (1 if late_after is None else 0)
    again = SessionIndex(tmp_path)
    try:
        assert again.words_left() is (late_after is not None)
        assert _hits(again, "hedgehog39") == {("kept", 39)}
    finally:
        again.close()


# ── The engine ───────────────────────────────────────────────────────


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


async def _open_chat(ws: Any, work: Path) -> str:
    os.makedirs(work, exist_ok=True)
    opened = await ask(ws, {"type": "open_workspace", "path": str(work)}, "session_state")
    return str(opened["session_id"])


async def test_a_deletion_is_answered_before_the_words_are_cleared(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    held = Held(monkeypatch, "_drop_words")
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        sid = await _open_chat(ws, tmp_path / "ws")
        daemon._session_index.observe(_user(sid, 900, "the shed key is zebrafinch"))
        listing = await ask(ws, {"type": "delete_session", "session_id": sid}, "session_list")
        assert listing["sessions"] == []
        await eventually(held.reached.is_set)
        held.go()
        await eventually(lambda: not _holding(data, "zebrafinch"))


async def test_the_words_go_once_there_is_room_again(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5606: with the disk full they stayed until the next deletion, quit or start."""
    data = tmp_path / "data"
    monkeypatch.setattr(daemon_module, "_WORDS_AGAIN_S", 0.05, raising=False)
    monkeypatch.setattr(daemon_module, "_WORDS_AGAIN_MAX_S", 0.1, raising=False)
    tries, room = [], threading.Event()
    real = session_index._drop_words

    def full(conn: sqlite3.Connection) -> None:
        tries.append(1)
        if not room.is_set():
            raise OSError(errno.ENOSPC, "No space left on device")
        real(conn)

    monkeypatch.setattr(session_index, "_drop_words", full)
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        sid = await _open_chat(ws, tmp_path / "ws")
        daemon._session_index.observe(_user(sid, 900, "the shed key is zebrafinch"))
        await ask(ws, {"type": "delete_session", "session_id": sid}, "session_list")
        await eventually(lambda: len(tries) > 1)
        assert _holding(data, "zebrafinch")
        room.set()
        await eventually(lambda: not _holding(data, "zebrafinch"))
        assert daemon._words_clearing is not None
        await asyncio.wait_for(daemon._words_clearing, 20)  # and no try after that
        assert not list(data.glob(f"{INDEX_FILE}.*"))


async def test_the_first_start_after_the_update_clears_what_was_deleted_before_it(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    before = SessionIndex(data)
    _fill(before)
    before.close()
    _as_before(data)
    (data / "sessions" / "kept").mkdir(parents=True)
    daemon = await fleet.start(data)
    await eventually(lambda: not _holding(data, "zebrafinch"))
    assert _hits(daemon._session_index, "hedgehog7") == {("kept", 7)}


async def test_a_chat_that_a_hard_stop_left_only_in_the_search_file_goes_at_the_next_start(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    before = SessionIndex(data)
    before.observe(_user("gone", 1, "the shed key is zebrafinch"))
    before.observe(_user("unlisted", 1, "the gate is shut hedgehog"))
    before.close()
    # A chat whose row is lost (a damaged list) still has its folder: not deleted.
    (data / "sessions" / "unlisted").mkdir(parents=True)
    daemon = await fleet.start(data)
    await eventually(lambda: not _holding(data, "zebrafinch"))
    assert _hits(daemon._session_index, "hedgehog") == {("unlisted", 1)}


async def test_a_chat_is_listed_until_its_folder_is_gone(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    daemon = await fleet.start(data)

    async def cut_off(_session_id: str) -> None:
        raise RuntimeError("the power went")

    async with window(daemon) as ws:
        sid = await _open_chat(ws, tmp_path / "ws")
        folder = data / "sessions" / sid
        await eventually(folder.is_dir)
        with monkeypatch.context() as broken:
            broken.setattr(daemon._session_store, "remove", cut_off)
            await ask(ws, {"type": "delete_session", "session_id": sid}, "error")
        assert not folder.exists()
    await fleet.stop(daemon)

    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        listed = await ask(ws, {"type": "list_sessions"}, "session_list")
        assert [row["session_id"] for row in listed["sessions"]] == [sid]
        listed = await ask(ws, {"type": "delete_session", "session_id": sid}, "session_list")
        assert listed["sessions"] == []


@pytest.mark.parametrize("step", ["noted", "folder", "row"])
async def test_a_start_finishes_a_deletion_that_a_hard_stop_cut_off(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """TD-5606: the chat was still listed and could not be opened, or its title stayed."""
    data, stopped = tmp_path / "data", tmp_path / "stopped"
    daemon = await fleet.start(data)
    store, persist = daemon._session_store, daemon._session_persist
    copied: list[str] = []

    def hard_stop(at: str) -> None:
        if at == step and not copied:
            copied.append(at)
            shutil.copytree(data, stopped)  # the files as a power cut would leave them

    remove, write = persist.remove, store._persist_sync

    def folder(session_id: str) -> None:
        hard_stop("noted")
        remove(session_id)
        hard_stop("folder")

    def row(payload: list[dict[str, object]]) -> None:
        write(payload)
        if not payload:
            hard_stop("row")

    async with window(daemon) as ws:
        sid = await _open_chat(ws, tmp_path / "ws")
        await eventually((data / "sessions" / sid).is_dir)
        rename = {"type": "rename_session", "session_id": sid, "title": "the shed zebrafinch"}
        await ask(ws, rename, "session_list")
        monkeypatch.setattr(persist, "remove", folder)
        monkeypatch.setattr(store, "_persist_sync", row)
        await ask(ws, {"type": "delete_session", "session_id": sid}, "session_list")
    await fleet.stop(daemon)
    assert copied and _holding(stopped, "zebrafinch")
    assert _holding(data, "zebrafinch") == [] and not (data / "deleting.json").exists()

    after = await fleet.start(stopped)
    async with window(after) as ws:
        listed = await ask(ws, {"type": "list_sessions"}, "session_list")
        assert listed["sessions"] == []
    assert _holding(stopped, "zebrafinch") == []
    assert not (stopped / "sessions" / sid).exists() and not (stopped / "deleting.json").exists()


async def test_a_deletion_that_failed_is_not_done_later_by_itself(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    daemon = await fleet.start(data)

    def stuck(_session_id: str) -> None:
        raise PermissionError("the folder is in use")

    async with window(daemon) as ws:
        sid = await _open_chat(ws, tmp_path / "ws")
        await eventually((data / "sessions" / sid).is_dir)
        monkeypatch.setattr(daemon._session_persist, "remove", stuck)
        await ask(ws, {"type": "delete_session", "session_id": sid}, "error")
    await fleet.stop(daemon)
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        listed = await ask(ws, {"type": "list_sessions"}, "session_list")
        assert [row["session_id"] for row in listed["sessions"]] == [sid]


def test_only_a_plain_name_is_taken_for_a_chat_being_deleted(tmp_path: Path) -> None:
    file = tmp_path / deletion_note.DELETING_FILE
    file.write_text('["a1", "", ".", "..", "../b", "/etc", 7, null]')
    assert deletion_note.being_deleted(tmp_path) == ["a1"]
    for damaged in ("", "{", '{"a": 1}', "7"):
        file.write_text(damaged)
        assert deletion_note.being_deleted(tmp_path) == []
    deletion_note.note(tmp_path, "a2")
    deletion_note.note(tmp_path, "a3")
    deletion_note.drop(tmp_path, "a2")
    assert deletion_note.being_deleted(tmp_path) == ["a3"]
    deletion_note.drop(tmp_path, "a3")
    assert list(tmp_path.iterdir()) == []


async def test_a_quit_gives_the_cleaning_no_more_than_its_own_time(
    fleet: Fleet, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = await fleet.start(tmp_path)
    given: list[float | None] = []
    close = SessionIndex.close

    def closing(
        self: SessionIndex, within: float | None = None, *, until: float | None = None
    ) -> None:
        given.append(within)
        close(self, within, until=until)

    monkeypatch.setattr(SessionIndex, "close", closing)
    daemon._shutdown_budget.arm(tmp_path)
    daemon._close_session_index()
    daemon._shutdown_budget.finish()
    (within,) = given
    assert within is not None and within < 4
