"""TD-5440: the Code feed — reading the folder, following it, and the wire.

Table-driven over fixture folders written the way an outside tool would:
cards by temp file and rename, events appended a line at a time.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tstd import code_feed
from tstd.code_feed import (
    CODE_FEED_EVENTS,
    EVENT_LINE_BYTES,
    EVENT_TEXT_CHARS,
    LONG_FIELD_CHARS,
    MAX_CARDS,
    MAX_PROBLEMS,
    FeedWatcher,
    fingerprint,
    read_feed,
    resolve_folder,
    tail_lines,
    wire_frame,
)
from tstd.config import CodeFeedConfig
from tstd.daemon import Daemon
from tstd.peer_policy import PeerView
from tstd.protocol import CodeFeed, parse_client_message, parse_daemon_event


def _card(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"format": 1, "id": "api-speed", "title": "API speed"}
    base.update(fields)
    return base


def write_card(folder: Path, card: dict[str, Any], name: str | None = None) -> Path:
    """Replace a card the way the format asks: temp file, then rename."""
    cards = folder / "cards"
    cards.mkdir(parents=True, exist_ok=True)
    target = cards / f"{name or card['id']}.json"
    tmp = cards / f".{target.name}.tmp"
    tmp.write_text(json.dumps(card), encoding="utf-8")
    os.replace(tmp, target)
    return target


def append_event(folder: Path, **fields: Any) -> None:
    line = {"ts": "2026-12-02T13:04:42Z", "card": "api-speed", "text": "done", **fields}
    with (folder / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


# ── the folder ───────────────────────────────────────────────────────


def test_a_missing_folder_is_an_empty_unavailable_feed(tmp_path: Path) -> None:
    feed = read_feed(tmp_path / "nope")
    assert feed.available is False
    assert feed.cards == [] and feed.events == [] and feed.problems == []
    assert feed.folder == str(tmp_path / "nope")
    assert feed.seq == 1


def test_a_full_card_and_its_events_are_read(tmp_path: Path) -> None:
    write_card(
        tmp_path,
        _card(
            order=5,
            state="running",
            owner="Build agent",
            where="Live at 6.8 requests per second.",
            now="A test run.",
            next="Turn it on.",
            needs_you="Pick a day.",
            updated="2026-12-02T07:40:00-06:00",
            extra_key="kept by the writer, ignored here",
        ),
    )
    append_event(tmp_path, kind="milestone", text="first", source="lab")
    append_event(tmp_path, ts="2026-12-02T13:05:00Z", kind="window", text="second")
    feed = read_feed(tmp_path)
    assert feed.available is True
    assert feed.problems == []
    (card,) = feed.cards
    assert card.id == "api-speed" and card.title == "API speed" and card.order == 5
    assert card.state == "running" and card.owner == "Build agent"
    assert card.where.startswith("Live") and card.needs_you == "Pick a day."
    # Any zone in the file reaches the wire as UTC.
    assert card.updated == "2026-12-02T13:40:00Z"
    # Newest first.
    assert [e.text for e in feed.events] == ["second", "first"]
    assert feed.events[1].source == "lab" and feed.events[0].kind == "window"


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("bad.json", "{not json", "Expecting property name"),
        ("old.json", json.dumps(_card(id="old", format=2)), "format"),
        ("no-title.json", json.dumps({"format": 1, "id": "no-title"}), "title"),
        ("BAD_ID.json", json.dumps(_card(id="BAD_ID")), "id: must be"),
        ("other.json", json.dumps(_card(id="api-speed")), "does not match the file name"),
        ("naive.json", json.dumps(_card(id="naive", updated="2026-12-02T13:40:00")), "no zone"),
        ("state.json", json.dumps(_card(id="state", state="exploded")), "state"),
    ],
)
def test_a_card_that_cannot_be_read_is_reported_not_dropped(
    tmp_path: Path, name: str, content: str, reason: str
) -> None:
    write_card(tmp_path, _card(id="good", title="Good"))
    (tmp_path / "cards" / name).write_text(content, encoding="utf-8")
    feed = read_feed(tmp_path)
    assert [c.id for c in feed.cards] == ["good"]
    (problem,) = feed.problems
    assert problem.file == f"cards/{name}"
    assert reason in problem.reason


def test_bad_event_lines_are_counted_and_the_good_ones_kept(tmp_path: Path) -> None:
    append_event(tmp_path, text="good")
    with (tmp_path / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
        handle.write(json.dumps({"ts": "2026-12-02T13:00:00", "card": "x", "text": "t"}) + "\n")
        handle.write(json.dumps({"ts": "2026-12-02T13:00:00Z", "card": "x", "kind": "x"}) + "\n")
    feed = read_feed(tmp_path)
    assert [e.text for e in feed.events] == ["good"]
    (problem,) = feed.problems
    assert problem.file == "events.jsonl" and problem.reason.startswith("3 lines:")


def test_cards_sort_by_order_then_title(tmp_path: Path) -> None:
    write_card(tmp_path, _card(id="b", title="Bravo", order=1))
    write_card(tmp_path, _card(id="a", title="alpha", order=1))
    write_card(tmp_path, _card(id="z", title="Zulu", order=0))
    assert [c.id for c in read_feed(tmp_path).cards] == ["z", "a", "b"]


def test_only_the_newest_events_are_sent_and_the_file_is_untouched(tmp_path: Path) -> None:
    total = CODE_FEED_EVENTS + 37
    with (tmp_path / "events.jsonl").open("w", encoding="utf-8") as handle:
        for n in range(total):
            line = {"ts": "2026-12-02T13:00:00Z", "card": "c", "text": f"e{n}"}
            handle.write(json.dumps(line) + "\n")
    before = (tmp_path / "events.jsonl").read_bytes()
    feed = read_feed(tmp_path)
    assert len(feed.events) == CODE_FEED_EVENTS
    assert feed.events[0].text == f"e{total - 1}"
    assert feed.events[-1].text == f"e{total - CODE_FEED_EVENTS}"
    assert (tmp_path / "events.jsonl").read_bytes() == before


def test_tail_reads_across_blocks_and_leaves_a_half_written_line(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    lines = [f"{n}" + "x" * 15_000 for n in range(6)]  # 90 KB: more than one read block
    path.write_text("\n".join(["first", *lines, "last"]) + "\npartial-no-newline", encoding="utf-8")
    assert tail_lines(path, 2) == [lines[-1], "last"]
    assert tail_lines(path, 10) == ["first", *lines, "last"]
    path.write_text("only-partial", encoding="utf-8")
    assert tail_lines(path, 5) == []


def test_one_huge_line_is_read_in_bounded_time_and_left_out(tmp_path: Path) -> None:
    # Review 2: one 32 MB line took 10.9 s (the tail was quadratic).
    path = tmp_path / "events.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        handle.write(
            json.dumps({"ts": "2026-12-02T13:00:00Z", "card": "a", "text": "y" * 32_000_000})
        )
        handle.write("\n")
    append_event(tmp_path, text="after the huge one")
    started = time.monotonic()
    feed = read_feed(tmp_path)
    assert time.monotonic() - started < 2.0
    assert [e.text for e in feed.events] == ["after the huge one"]
    # Review 2: the cut is listed, not silent.
    (problem,) = feed.problems
    # TD-5443: was "... 3 MiB inside a long line; that line and anything older left out".
    assert problem.reason == "read stopped after its last 3.125 MiB; older lines left out"
    # The read stops at its byte budget, so the huge line is never even whole.
    assert len(path.read_bytes()) > CODE_FEED_EVENTS * EVENT_LINE_BYTES


def test_a_long_event_line_is_left_out_and_counted(tmp_path: Path) -> None:
    append_event(tmp_path, text="z" * (EVENT_LINE_BYTES + 10))
    append_event(tmp_path, text="kept")
    feed = read_feed(tmp_path)
    assert [e.text for e in feed.events] == ["kept"]
    assert [p.reason for p in feed.problems] == ["1 line over 16 KiB left out"]


def test_long_fields_and_event_text_are_cut_and_said_so(tmp_path: Path) -> None:
    write_card(tmp_path, _card(where="w" * (LONG_FIELD_CHARS + 50), title="t" * 500))
    append_event(tmp_path, text="e" * (EVENT_TEXT_CHARS + 50))
    feed = read_feed(tmp_path)
    (card,) = feed.cards
    assert len(card.where) == LONG_FIELD_CHARS and card.where.endswith("…")
    assert len(card.title) == 200
    assert len(feed.events[0].text) == EVENT_TEXT_CHARS
    reasons = {(p.file, p.reason) for p in feed.problems}
    assert ("cards/api-speed.json", "cut to fit: title, where") in reasons
    assert ("events.jsonl", "1 line cut to 2,000 characters") in reasons


def test_a_card_file_over_its_cap_is_not_read(tmp_path: Path) -> None:
    write_card(tmp_path, _card(where="w" * (64 * 1024)))
    feed = read_feed(tmp_path)
    assert feed.cards == []
    (problem,) = feed.problems
    assert problem.reason == "larger than 64 KiB"


def test_cards_past_the_cap_and_problems_past_theirs_are_counted(tmp_path: Path) -> None:
    for n in range(MAX_CARDS + 5):
        write_card(tmp_path, _card(id=f"c{n:03d}", title=f"Card {n}"))
    assert len(read_feed(tmp_path).cards) == MAX_CARDS
    assert read_feed(tmp_path).problems[-1].reason == "5 cards past the first 100 left out"
    bad = tmp_path / "bad"
    for n in range(MAX_PROBLEMS + 3):
        write_card(bad, _card(id=f"b{n:03d}"), name=f"x{n:03d}")  # id != file name
    problems = read_feed(bad).problems
    assert len(problems) == MAX_PROBLEMS + 1
    assert problems[-1].reason == "and 3 more problems"


def test_the_frame_cap_counts_bytes_not_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review 2: 4-byte emoji made an 8 MB frame under a 4 MiB cap counted in characters.
    monkeypatch.setattr(code_feed, "FRAME_BYTES", 40_000)
    write_card(tmp_path, _card())
    emoji = "\U0001f600"
    with (tmp_path / "events.jsonl").open("w", encoding="utf-8") as handle:
        for n in range(40):
            line = {
                "ts": "2026-12-02T13:00:00Z",
                "card": "api-speed",
                "text": f"{n:02d}" + emoji * 500,
            }
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    feed = read_feed(tmp_path)
    assert len(feed.model_dump_json().encode("utf-8")) <= 40_000
    assert feed.events and feed.events[0].text.startswith("39")


def test_the_frame_is_kept_under_its_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(code_feed, "FRAME_BYTES", 40_000)
    write_card(tmp_path, _card())
    for n in range(100):
        append_event(tmp_path, text=f"{n:03d} " + "m" * 1_000)
    feed = read_feed(tmp_path)
    assert len(feed.model_dump_json()) <= 40_000
    assert feed.cards and feed.events and feed.events[0].text.startswith("099")
    assert feed.problems[-1].reason.endswith("oldest milestones left out to keep it under 0 MiB")


def test_the_folder_setting(tmp_path: Path) -> None:
    assert resolve_folder("", tmp_path) == tmp_path / "code-feed"
    assert resolve_folder("  ", tmp_path) == tmp_path / "code-feed"
    assert resolve_folder("~/feed", tmp_path) == Path("~/feed").expanduser()
    assert resolve_folder("/srv/feed", tmp_path) == Path("/srv/feed")
    with pytest.raises(ValueError, match="absolute path"):
        CodeFeedConfig(folder="relative/feed")


def test_the_fingerprint_moves_on_replace_and_on_append(tmp_path: Path) -> None:
    first = fingerprint(tmp_path)
    write_card(tmp_path, _card())
    second = fingerprint(tmp_path)
    assert second != first
    write_card(tmp_path, _card(where="moved on, same length?"))
    third = fingerprint(tmp_path)
    assert third != second
    append_event(tmp_path)
    assert fingerprint(tmp_path) != third


# ── following the folder ─────────────────────────────────────────────


async def test_the_watcher_pushes_each_change_once(tmp_path: Path) -> None:
    pushed: list[CodeFeed] = []

    async def record(feed: CodeFeed) -> None:
        pushed.append(feed)

    watcher = FeedWatcher(lambda: tmp_path, record, interval=0.01)
    stop = asyncio.Event()
    task = asyncio.create_task(watcher.run(stop))
    try:
        await asyncio.sleep(0.05)
        assert pushed == []  # priming read: nothing changed yet
        write_card(tmp_path, _card(where="one"))
        await _until(lambda: len(pushed) == 1)
        await asyncio.sleep(0.05)
        assert len(pushed) == 1  # no change, no push
        append_event(tmp_path, text="hello")
        await _until(lambda: len(pushed) == 2)
        assert pushed[-1].events[0].text == "hello"
        assert pushed[-1].cards[0].where == "one"
    finally:
        stop.set()
        await asyncio.wait_for(task, 1)


async def test_a_get_between_a_change_and_the_tick_still_pushes(tmp_path: Path) -> None:
    # Review 1: snapshot() (get_code_feed) used to share run()'s mark, so a
    # request between a change and the next tick hid that change from the push.
    pushed: list[CodeFeed] = []

    async def record(feed: CodeFeed) -> None:
        pushed.append(feed)

    watcher = FeedWatcher(lambda: tmp_path, record, interval=0.3)
    stop = asyncio.Event()
    task = asyncio.create_task(watcher.run(stop))
    try:
        await asyncio.sleep(0.05)  # primed
        write_card(tmp_path, _card(where="changed"))
        asked = await watcher.snapshot()  # a window opening Code, a phone reconnecting
        assert asked.cards[0].where == "changed"
        assert pushed == []
        await _until(lambda: len(pushed) == 1)
        assert pushed[0].cards[0].where == "changed"
    finally:
        stop.set()
        await asyncio.wait_for(task, 2)


async def test_a_change_and_a_get_during_a_slow_push_are_still_pushed(tmp_path: Path) -> None:
    # Review 2, item 1: v2 starts a slow push; v3 plus a get_code_feed during
    # that push used to leave v3 unpushed until some later change.
    pushed: list[str] = []
    gate = asyncio.Event()
    inside = asyncio.Event()
    slow = {"on": False}

    async def record(feed: CodeFeed) -> None:
        if slow["on"]:
            inside.set()
            await gate.wait()
        pushed.append(feed.cards[0].where)

    write_card(tmp_path, _card(where="v1"))
    watcher = FeedWatcher(lambda: tmp_path, record, interval=0.05)
    stop = asyncio.Event()
    task = asyncio.create_task(watcher.run(stop))
    try:
        await asyncio.sleep(0.1)  # primed on v1
        slow["on"] = True
        write_card(tmp_path, _card(where="v2"))
        await asyncio.wait_for(inside.wait(), 3)  # the tick is inside the slow push of v2
        await asyncio.sleep(0.01)  # a distinct mtime for v3
        write_card(tmp_path, _card(where="v3"))
        asked = await watcher.snapshot()
        assert asked.cards[0].where == "v3"
        slow["on"] = False
        gate.set()
        await _until(lambda: pushed == ["v2", "v3"])
    finally:
        stop.set()
        gate.set()
        await asyncio.wait_for(task, 2)


async def test_the_watcher_follows_a_moved_folder(tmp_path: Path) -> None:
    where = {"folder": tmp_path / "a"}
    write_card(tmp_path / "b", _card(title="In B"))
    watcher = FeedWatcher(lambda: where["folder"], _ignore, interval=0.01)
    assert (await watcher.snapshot()).available is False
    where["folder"] = tmp_path / "b"
    feed = await watcher.snapshot()
    assert feed.available is True and feed.cards[0].title == "In B"


async def _ignore(_feed: CodeFeed) -> None:
    return None


async def _until(check: Any, within: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    while not check():
        assert loop.time() < deadline, "condition never held"
        await asyncio.sleep(0.01)


# ── the daemon ───────────────────────────────────────────────────────


class _Conn:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)


def test_get_code_feed_parses() -> None:
    assert parse_client_message('{"type": "get_code_feed"}').type == "get_code_feed"


async def test_get_code_feed_answers_with_this_computers_feed(tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    try:
        empty = parse_daemon_event(await _ask(daemon, None))
        assert isinstance(empty, CodeFeed)
        assert empty.available is False and empty.machine is None
        assert empty.folder == str(tmp_path / "data" / "code-feed")
        write_card(tmp_path / "data" / "code-feed", _card(needs_you="Look at it"))
        filled = parse_daemon_event(await _ask(daemon, None))
        assert isinstance(filled, CodeFeed)
        assert filled.cards[0].needs_you == "Look at it"
    finally:
        await daemon._shutdown()


async def test_a_secret_in_the_folder_is_redacted_on_the_wire(tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    secret = "sk-or-v1-" + "a1b2c3d4" * 8
    write_card(tmp_path / "data" / "code-feed", _card(where=f"key is {secret}"))
    try:
        raw = await _ask(daemon, None)
        assert secret not in raw
        assert "key is [REDACTED]" in raw
    finally:
        await daemon._shutdown()


async def test_a_viewer_also_gets_each_paired_computers_copy(tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    other = CodeFeed(machine="mch_0123456789abcdef", machine_name="Tower", available=True)
    daemon.hub.bridge.cached_feeds = lambda: [other.model_dump_json()]  # type: ignore[method-assign]
    viewer, plain = _Conn(), _Conn()
    daemon.ws_server._peers[viewer] = PeerView(remote=False, machine=False, viewer=True)  # type: ignore[index]
    try:
        own = parse_daemon_event(await _ask(daemon, viewer))
        assert isinstance(own, CodeFeed) and own.machine is None
        (copied,) = [parse_daemon_event(p) for p in viewer.sent]
        assert isinstance(copied, CodeFeed) and copied.machine_name == "Tower"
        # Not a viewer (the CLI, another computer's hub): its own feed only.
        await _ask(daemon, plain)
        assert plain.sent == []
    finally:
        await daemon._shutdown()


async def test_a_change_is_pushed_to_viewers_only(tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    calls: list[tuple[str, str]] = []

    remotes: list[str | None] = []

    async def broadcast(
        payload: str,
        *,
        audience: str = "all",
        loopback_only: bool = False,
        remote_payload: str | None = None,
    ) -> int:
        calls.append((payload, audience))
        remotes.append(remote_payload)
        return 1

    daemon.ws_server.broadcast = broadcast  # type: ignore[method-assign]
    folder = tmp_path / "data" / "code-feed"
    daemon._code_feed = FeedWatcher(lambda: folder, daemon._push_code_feed, interval=0.01)
    stop = asyncio.Event()
    task = asyncio.create_task(daemon._code_feed.run(stop))
    try:
        await asyncio.sleep(0.05)
        write_card(folder, _card(now="pushed"))
        await _until(lambda: bool(calls))
        payload, audience = calls[-1]
        assert audience == "viewers"
        event = parse_daemon_event(payload)
        assert isinstance(event, CodeFeed) and event.cards[0].now == "pushed"
        assert event.folder == str(folder)  # a window here sees where to write
        remote = parse_daemon_event(remotes[-1] or "")
        assert isinstance(remote, CodeFeed) and remote.folder == ""  # a phone doesn't
        assert remote.cards[0].now == "pushed"
    finally:
        stop.set()
        await asyncio.wait_for(task, 1)
        await daemon._shutdown()


async def _ask(daemon: Daemon, connection: Any) -> str:
    raw = await daemon._handle_message(json.dumps({"type": "get_code_feed"}), connection)
    assert raw is not None
    return raw


async def test_a_phone_or_another_computer_gets_no_folder_path(tmp_path: Path) -> None:
    # Review 4: no absolute path to phones or paired computers.
    daemon = Daemon(data_dir=tmp_path / "data")
    phone, computer, window = _Conn(), _Conn(), _Conn()
    peers = daemon.ws_server._peers
    peers[phone] = PeerView(remote=True, machine=False, viewer=True, phone=True)  # type: ignore[index]
    peers[computer] = PeerView(remote=True, machine=True, viewer=False)  # type: ignore[index]
    peers[window] = PeerView(remote=False, machine=False, viewer=True)  # type: ignore[index]
    try:
        for conn in (phone, computer):
            feed = parse_daemon_event(await _ask(daemon, conn))
            assert isinstance(feed, CodeFeed) and feed.folder == ""
            assert str(tmp_path) not in await _ask(daemon, conn)
        own = parse_daemon_event(await _ask(daemon, window))
        assert isinstance(own, CodeFeed) and own.folder.endswith("code-feed")
    finally:
        await daemon._shutdown()


def test_an_os_error_reason_carries_no_path(tmp_path: Path) -> None:
    write_card(tmp_path, _card())
    card = tmp_path / "cards" / "api-speed.json"
    card.chmod(0o000)
    try:
        if os.access(card, os.R_OK):
            pytest.skip("running as a user who can read anything")
        (problem,) = read_feed(tmp_path).problems
        assert problem.reason == "Permission denied"
        assert str(tmp_path) not in problem.reason
    finally:
        card.chmod(0o644)


@pytest.mark.skipif(sys.platform == "win32", reason="no FIFOs on Windows")
def test_a_fifo_named_like_a_card_is_refused_without_hanging(tmp_path: Path) -> None:
    # Review 3: a FIFO named cards/x.json hung read_feed.
    write_card(tmp_path, _card())
    os.mkfifo(tmp_path / "cards" / "pipe.json")
    started = time.monotonic()
    feed = read_feed(tmp_path)
    assert time.monotonic() - started < 1.0
    assert [c.id for c in feed.cards] == ["api-speed"]
    assert [(p.file, p.reason) for p in feed.problems] == [
        ("cards/pipe.json", "not a regular file")
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_symlink_out_of_the_folder_is_refused_and_one_inside_is_read(tmp_path: Path) -> None:
    feed_dir, outside = tmp_path / "feed", tmp_path / "outside"
    write_card(outside, _card(id="secret", title="Outside"))
    write_card(feed_dir, _card(id="real", title="Real"))
    (feed_dir / "cards" / "secret.json").symlink_to(outside / "cards" / "secret.json")
    (feed_dir / "cards" / "alias.json").symlink_to(feed_dir / "cards" / "real.json")
    (outside / "events.jsonl").write_text("", encoding="utf-8")
    (feed_dir / "events.jsonl").symlink_to(outside / "events.jsonl")
    feed = read_feed(feed_dir)
    assert [c.title for c in feed.cards] == ["Real"]  # alias: id "real" != file name "alias"
    reasons = {p.file: p.reason for p in feed.problems}
    assert reasons["cards/secret.json"] == "points outside the feed folder"
    assert reasons["events.jsonl"] == "points outside the feed folder"
    assert "does not match the file name" in reasons["cards/alias.json"]


async def test_the_push_serializes_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review 2: scrub_wire_json on a 15 MB feed stalled the loop 2.6 s.
    # The frames are scrubbed in code_feed.wire_frame since TD-5444.
    from tstd import code_feed as code_feed_module

    def slow_scrub(text: str) -> str:
        time.sleep(0.3)
        return text

    monkeypatch.setattr(code_feed_module, "scrub_wire_json", slow_scrub)
    daemon = Daemon(data_dir=tmp_path / "data")

    async def broadcast(payload: str, **_: Any) -> int:
        return 1

    daemon.ws_server.broadcast = broadcast  # type: ignore[method-assign]
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    running = asyncio.create_task(ticker())
    try:
        await daemon._push_code_feed(CodeFeed(available=True))
        assert ticks >= 20  # the loop kept running through 0.6 s of scrubbing
    finally:
        running.cancel()
        await daemon._shutdown()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_symlink_loop_is_listed_as_a_problem(tmp_path: Path) -> None:
    # Review 2, item 2: Path.resolve() raises RuntimeError on a loop (3.11).
    write_card(tmp_path, _card())
    (tmp_path / "cards" / "lp.json").symlink_to(tmp_path / "cards" / "lp.json")
    (tmp_path / "events.jsonl").symlink_to(tmp_path / "events.jsonl")
    feed = read_feed(tmp_path)
    assert [c.id for c in feed.cards] == ["api-speed"]
    reasons = {p.file: p.reason for p in feed.problems}
    assert reasons == {"cards/lp.json": "a symlink loop", "events.jsonl": "a symlink loop"}


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
async def test_a_symlink_loop_still_answers_and_pushes(tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    folder = tmp_path / "data" / "code-feed"
    write_card(folder, _card(where="before"))
    phone = _Conn()
    daemon.ws_server._peers[phone] = PeerView(remote=True, machine=False, viewer=True, phone=True)  # type: ignore[index]
    pushed: list[CodeFeed] = []

    async def record(feed: CodeFeed) -> None:
        pushed.append(feed)

    daemon._code_feed = FeedWatcher(lambda: folder, record, interval=0.02)
    stop = asyncio.Event()
    task = asyncio.create_task(daemon._code_feed.run(stop))
    try:
        await asyncio.sleep(0.1)
        (folder / "cards" / "lp.json").symlink_to(folder / "cards" / "lp.json")
        write_card(folder, _card(where="after the loop"))
        await _until(lambda: bool(pushed) and pushed[-1].cards[0].where == "after the loop")
        reply = parse_daemon_event(await _ask(daemon, phone))
        assert isinstance(reply, CodeFeed) and reply.cards[0].where == "after the loop"
        assert [(p.file, p.reason) for p in reply.problems] == [("cards/lp.json", "a symlink loop")]
    finally:
        stop.set()
        await asyncio.wait_for(task, 2)
        await daemon._shutdown()


# ---- TD-5443: the three TD-5440 follow-ups


def test_full_length_lines_fill_the_tail(tmp_path: Path) -> None:
    # 400 valid lines of exactly EVENT_LINE_BYTES gave 199 events and a "long line" problem.
    head = json.dumps({"ts": "2026-12-02T13:00:00Z", "card": "a", "kind": "milestone", "text": ""})
    text = "a" * (EVENT_LINE_BYTES - len(head.encode()))
    line = json.dumps(
        {"ts": "2026-12-02T13:00:00Z", "card": "a", "kind": "milestone", "text": text}
    )
    assert len(line.encode()) == EVENT_LINE_BYTES
    (tmp_path / "events.jsonl").write_text((line + "\n") * 400, encoding="utf-8")
    feed = read_feed(tmp_path)
    assert len(feed.events) == CODE_FEED_EVENTS
    assert [p.reason for p in feed.problems] == [
        f"{CODE_FEED_EVENTS} lines cut to 2,000 characters"
    ]


def test_a_tail_of_blank_lines_is_read_in_two_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #303: each pass read one more block and re-decoded everything read so
    far, so a tail of blank lines was quadratic (3 MiB of newlines took 5-7 s). It
    now reads the rest of the budget in one go: at most two passes."""
    monkeypatch.setattr(code_feed, "_TAIL_BLOCK", 4096)
    good = json.dumps({"ts": "2026-12-02T13:00:00Z", "card": "a", "kind": "note", "text": "x"})
    path = tmp_path / "events.jsonl"
    path.write_bytes(((good + "\n") * 10).encode() + b"\n" * (2 * 1024 * 1024))
    started = time.monotonic()
    lines = code_feed.tail_lines(path, CODE_FEED_EVENTS)
    elapsed = time.monotonic() - started
    assert len(lines) == 10
    assert elapsed < 2.0, elapsed


def test_the_budget_message_gives_the_exact_size() -> None:
    assert code_feed._mib(code_feed._tail_budget(CODE_FEED_EVENTS)) == "3.125 MiB"
    assert code_feed._mib(4 * 1024 * 1024) == "4 MiB"


def test_the_frame_fits_as_it_goes_on_the_wire(monkeypatch: pytest.MonkeyPatch) -> None:
    # The size check measured compact JSON with no problems list: 8.8 KB over at 4 MiB.
    from tstd.daemon import _code_feed_wire
    from tstd.protocol import CodeFeedEntry

    cap = 60_000
    monkeypatch.setattr(code_feed, "FRAME_BYTES", cap)

    def build(pad: int) -> tuple[CodeFeed, Any]:
        events = [
            CodeFeedEntry(ts="2026-12-02T13:00:00Z", card="a", kind="milestone", text="")
            for _ in range(CODE_FEED_EVENTS)
        ]
        events[0].text = "x" * pad
        feed = CodeFeed(folder="f", read_at="2026-12-02T13:00:00Z", available=True, events=events)
        problems = code_feed._Problems()
        for n in range(code_feed.MAX_PROBLEMS + 5):
            problems.add(f"cards/p{n:02d}.json", "r" * code_feed.PROBLEM_CHARS)
        return feed, problems

    empty, _ = build(0)
    feed, problems = build(cap - 100 - len(empty.model_dump_json().encode()))
    assert len(feed.model_dump_json().encode()) <= cap  # the old check saw nothing to drop
    code_feed._fit_frame(feed, problems)
    feed.problems = problems.done()
    assert len(_code_feed_wire(feed).encode("utf-8")) <= cap
    # The list was full (25 for 20 places), so the "left out" line is counted in the last one.
    assert feed.problems[-1].reason == "and 6 more problems"
    assert len(feed.events) < CODE_FEED_EVENTS


@pytest.mark.parametrize("where", ["resolve", "open"])
def test_a_symlink_loop_reads_the_same_on_every_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    # Python 3.13+ raise OSError ELOOP ("Too many levels of symbolic links"), not RuntimeError.
    import errno

    write_card(tmp_path, _card())
    target = (tmp_path / "cards" / "api-speed.json").resolve()
    loop = OSError(errno.ELOOP, "Too many levels of symbolic links")
    if where == "resolve":
        real_resolve = Path.resolve

        def resolve(self: Path, strict: bool = False) -> Path:
            if self.name == "api-speed.json":
                raise loop
            return real_resolve(self, strict)

        monkeypatch.setattr(Path, "resolve", resolve)
    else:
        real_open = os.open

        def fake_open(path: Any, flags: int, *args: Any) -> int:
            if Path(path) == target:
                raise loop
            return real_open(path, flags, *args)

        monkeypatch.setattr(code_feed.os, "open", fake_open)
    feed = read_feed(tmp_path)
    assert [(p.file, p.reason) for p in feed.problems] == [
        ("cards/api-speed.json", "a symlink loop")
    ]


def test_other_open_errors_keep_their_own_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    write_card(tmp_path, _card())
    real_open = os.open

    def fake_open(path: Any, flags: int, *args: Any) -> int:
        if Path(path).name == "api-speed.json":
            raise OSError(errno.EACCES, "Permission denied")
        return real_open(path, flags, *args)

    monkeypatch.setattr(code_feed.os, "open", fake_open)
    feed = read_feed(tmp_path)
    assert [(p.file, p.reason) for p in feed.problems] == [
        ("cards/api-speed.json", "Permission denied")
    ]


def _full_line(text_bytes: int = EVENT_LINE_BYTES) -> str:
    """A valid events line of exactly *text_bytes* bytes."""
    head = json.dumps({"ts": "2026-12-02T13:00:00Z", "card": "a", "kind": "milestone", "text": ""})
    line = json.dumps(
        {
            "ts": "2026-12-02T13:00:00Z",
            "card": "a",
            "kind": "milestone",
            "text": "a" * (text_bytes - len(head.encode())),
        }
    )
    assert len(line.encode()) == text_bytes
    return line


def test_a_real_loop_that_leads_outside_is_still_a_loop(tmp_path: Path) -> None:
    # Review of TD-5443: on 3.13+ resolve() left this loop half resolved, outside the folder.
    feed_dir, out = tmp_path / "feed", tmp_path / "out"
    (feed_dir / "cards").mkdir(parents=True)
    out.mkdir()
    os.symlink(out / "b", out / "a")
    os.symlink(out / "a", out / "b")
    os.symlink(out / "a", feed_dir / "cards" / "outloop.json")
    os.symlink(out / "a", feed_dir / "events.jsonl")
    feed = read_feed(feed_dir)
    reasons = {p.file: p.reason for p in feed.problems}
    assert reasons == {"cards/outloop.json": "a symlink loop", "events.jsonl": "a symlink loop"}


def test_a_frame_that_redaction_lengthens_still_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review of TD-5443: "https://u:pw@h" redacts to a longer string,
    # pushing the wire frame past a cap measured before redaction.
    from tstd.daemon import _code_feed_wire

    cap = 60_000
    monkeypatch.setattr(code_feed, "FRAME_BYTES", cap)
    grows = ("https://u:pw@h " * 500)[:4000]
    for n in range(4):
        write_card(tmp_path, _card(id=f"c{n}", where=grows, now=grows, next=grows))
    for _ in range(40):
        append_event(tmp_path, text=grows[:2000])
    feed = read_feed(tmp_path)
    wire = _code_feed_wire(feed)
    assert len(wire.encode("utf-8")) <= cap
    assert "[REDACTED]" in wire and any("left out" in p.reason for p in feed.problems)


def test_a_line_being_written_does_not_cost_a_milestone(tmp_path: Path) -> None:
    # A guard, not a repro: the read's 64 KiB blocks already leave room for a line in progress.
    path = tmp_path / "events.jsonl"
    path.write_text(
        (_full_line() + "\n") * 200 + '{"ts": "2026-12-02T13:00:00Z", "te' + "x" * 10_000
    )
    feed = read_feed(tmp_path)
    assert len(feed.events) == CODE_FEED_EVENTS
    assert [p.reason for p in feed.problems] == [
        f"{CODE_FEED_EVENTS} lines cut to 2,000 characters"
    ]


def test_a_long_line_being_written_is_named_for_what_happened(tmp_path: Path) -> None:
    # Review of TD-5443: the cut is at the oldest end, not inside a long line.
    path = tmp_path / "events.jsonl"
    path.write_text((_full_line() + "\n") * 400 + '{"ts": "' + "x" * 70_000)
    feed = read_feed(tmp_path)
    assert 0 < len(feed.events) < CODE_FEED_EVENTS
    assert feed.problems[0].reason == "read stopped after its last 3.125 MiB; older lines left out"


def test_blank_lines_take_no_place(tmp_path: Path) -> None:
    # Review of TD-5443 (older than it): line, blank line, x 400 gave 103 milestones.
    (tmp_path / "events.jsonl").write_text((_full_line(16_000) + "\n\n") * 400)
    feed = read_feed(tmp_path)
    assert len(feed.events) == CODE_FEED_EVENTS
    assert [p.reason for p in feed.problems] == [
        f"{CODE_FEED_EVENTS} lines cut to 2,000 characters"
    ]


def test_a_line_is_measured_as_written_spaces_included(tmp_path: Path) -> None:
    # Review of TD-5443: 16,384 B of JSON plus 330 spaces was kept as a 16 KiB line.
    (tmp_path / "events.jsonl").write_text(_full_line() + " " * 330 + "\n" + _full_line(300) + "\n")
    feed = read_feed(tmp_path)
    assert len(feed.events) == 1
    assert [p.reason for p in feed.problems] == ["1 line over 16 KiB left out"]


# ── TD-5445: a problem reason never echoes a value ────────────────────────

# Each secret carries a marker; no reason or frame may show a marker anywhere. The
# first PEM block is the shape the scrubber misses (escaped newlines, no END line).
SECRETS: dict[str, str] = {
    "pem_escaped": "-----BEGIN RSA PRIVATE KEY-----\\nMIIEpemBODYmarkerA0b1C2d3E4\\nf5G6h7",
    "pem": "-----BEGIN RSA PRIVATE KEY-----\nMIIEpemBODYmarkerA0b1C2d3E4\nf5G6h7",
    "api_key": "sk-ant-api03-APIKEYmarker" + "Q7r8S9t0" * 5,
    "bearer": "Bearer BEARERmarker0123456789abcdef",
}
MARKERS = ("pemBODYmarker", "APIKEYmarker", "BEARERmarker")
_GOOD_LINE = {"ts": "2026-12-02T13:04:42Z", "card": "c-1", "text": "fine"}

# Every way a card or an events line can fail, each holding the secret where it can,
# and the reason it must give: which field and what's wrong, nothing from the file.
CARD_CASES: dict[str, tuple[Callable[[str], str], str]] = {
    "format": (
        lambda s: json.dumps(_card(id="c", format=s)),
        "format: isn't one of the allowed values",
    ),
    "id": (
        lambda s: json.dumps(_card(id=s)),
        "id: must be 1-64 of a-z, 0-9 and '-', starting with a letter or digit",
    ),
    "id_vs_name": (
        lambda s: json.dumps(_card(id="other", now=s)),
        "id does not match the file name",
    ),
    "title_missing": (
        lambda s: json.dumps({"format": 1, "id": "c", "now": s}),
        "title: is missing",
    ),
    "title_empty": (lambda s: json.dumps(_card(id="c", title="", now=s)), "title: is empty"),
    "title_not_text": (lambda s: json.dumps(_card(id="c", title={s: s})), "title: isn't text"),
    "order": (lambda s: json.dumps(_card(id="c", order=s)), "order: isn't a whole number"),
    "order_too_long": (
        lambda s: json.dumps(_card(id="c", now=s))[:-1] + ', "order": ' + "9" * 5000 + "}",
        "holds a number too long to read",
    ),
    "state": (
        lambda s: json.dumps(_card(id="c", state=s)),
        "state: isn't one of the allowed values",
    ),
    "updated": (lambda s: json.dumps(_card(id="c", updated=s)), "updated: isn't an ISO-8601 time"),
    "not_json": (
        lambda s: "{" + s,
        "Expecting property name enclosed in double quotes: line 1 column 2",
    ),
    "not_an_object": (lambda s: json.dumps([s]), "isn't a JSON object"),
}
LINE_CASES: dict[str, tuple[Callable[[str], str], str]] = {
    "ts": (lambda s: json.dumps({**_GOOD_LINE, "ts": s}), "ts: isn't an ISO-8601 time"),
    "kind": (
        lambda s: json.dumps({**_GOOD_LINE, "kind": s}),
        "kind: isn't one of the allowed values",
    ),
    "card": (lambda s: json.dumps({**_GOOD_LINE, "card": {s: s}}), "card: isn't text"),
    "source": (lambda s: json.dumps({**_GOOD_LINE, "source": [s]}), "source: isn't text"),
    "text_empty": (lambda s: json.dumps({**_GOOD_LINE, "text": "", "source": s}), "text: is empty"),
    "text_missing": (lambda s: json.dumps({"ts": _GOOD_LINE["ts"], "card": s}), "text: is missing"),
    "not_json": (lambda s: "{" + json.dumps(s), "isn't valid JSON"),
    "not_an_object": (lambda s: json.dumps(s), "isn't a JSON object"),
}


def _clean(text: str) -> bool:
    """Nothing of a secret, and nothing echoed for the scrubber to have caught."""
    return not any(m in text for m in MARKERS) and "[REDACTED]" not in text


@pytest.mark.parametrize("secret", sorted(SECRETS))
@pytest.mark.parametrize("case", sorted(CARD_CASES))
def test_a_card_problem_names_the_field_never_the_value(
    tmp_path: Path, case: str, secret: str
) -> None:
    make, reason = CARD_CASES[case]
    (tmp_path / "cards").mkdir()
    (tmp_path / "cards" / "c.json").write_text(make(SECRETS[secret]), encoding="utf-8")
    (problem,) = read_feed(tmp_path).problems
    assert (problem.file, problem.reason) == ("cards/c.json", reason)
    assert _clean(problem.reason)


@pytest.mark.parametrize("secret", sorted(SECRETS))
def test_a_card_that_isnt_utf8_shows_no_byte_of_it(tmp_path: Path, secret: str) -> None:
    (tmp_path / "cards").mkdir()
    text = json.dumps(_card(id="c", now=SECRETS[secret])).encode("utf-8")
    (tmp_path / "cards" / "c.json").write_bytes(text[:-1] + b', "x": "\xff"}')
    (problem,) = read_feed(tmp_path).problems
    assert (problem.file, problem.reason) == ("cards/c.json", "isn't UTF-8 text")


@pytest.mark.parametrize("secret", sorted(SECRETS))
@pytest.mark.parametrize("case", sorted(LINE_CASES))
def test_an_events_problem_names_the_field_never_the_value(
    tmp_path: Path, case: str, secret: str
) -> None:
    make, reason = LINE_CASES[case]
    (tmp_path / "events.jsonl").write_text(make(SECRETS[secret]) + "\n", encoding="utf-8")
    (problem,) = read_feed(tmp_path).problems
    assert (problem.file, problem.reason) == ("events.jsonl", f"1 line: {reason}")
    assert _clean(problem.reason)


def secret_folder(folder: Path, secret: str) -> int:
    """Every failing card and events line, each holding *secret*; returns how many
    problems the feed lists (one per card, one for all the events lines)."""
    (folder / "cards").mkdir(parents=True, exist_ok=True)
    for case, (make, _reason) in CARD_CASES.items():
        name = "c" if case == "id_vs_name" else f"c-{case.replace('_', '-')}"
        text = make(secret)
        if case not in ("id", "id_vs_name", "not_json", "not_an_object", "order_too_long"):
            text = text.replace('"id": "c"', f'"id": "{name}"')
        (folder / "cards" / f"{name}.json").write_text(text, encoding="utf-8")
    lines = [make(secret) for make, _reason in LINE_CASES.values()]
    (folder / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(CARD_CASES) + 1


@pytest.mark.parametrize("secret", sorted(SECRETS))
async def test_no_frame_shows_a_value_from_a_problem(tmp_path: Path, secret: str) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    count = secret_folder(tmp_path / "data" / "code-feed", SECRETS[secret])
    phone, window = _Conn(), _Conn()
    peers = daemon.ws_server._peers
    peers[phone] = PeerView(remote=True, machine=False, viewer=True, phone=True)  # type: ignore[index]
    peers[window] = PeerView(remote=False, machine=False, viewer=True)  # type: ignore[index]
    try:
        for conn in (window, phone):
            frame = await _ask(daemon, conn)
            feed = parse_daemon_event(frame)
            assert isinstance(feed, CodeFeed) and len(feed.problems) == count
            assert not feed.cards and not feed.events  # every card and line was bad
            assert _clean(frame)
    finally:
        await daemon._shutdown()


# ── TD-5444: text is cut after it is scrubbed ────────────────────────────

# A GitHub classic token is ghp_ plus 36 or more characters; cut short, the
# scrubber no longer knows it, so the cut must come after the scrub.
_TOKEN_TAIL = "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7cDe"
_TOKEN = "ghp_" + _TOKEN_TAIL


@pytest.mark.parametrize("field", ["where", "now", "next", "needs_you"])
def test_a_token_straddling_the_card_cut_is_scrubbed_whole(tmp_path: Path, field: str) -> None:
    # The cut keeps 3,999 characters: the token starts 24 before it, so a cut
    # before the scrub left "ghp_" and 20 of its characters on show.
    text = "x" * (3999 - 24) + _TOKEN + " and more after it" * 10
    write_card(tmp_path, _card(**{field: text}))
    card = read_feed(tmp_path).cards[0]
    shown = getattr(card, field)
    assert "ghp_" not in shown and _TOKEN_TAIL[:8] not in shown
    assert "[REDACTED]" in shown


def test_a_token_straddling_the_event_cut_is_scrubbed_whole(tmp_path: Path) -> None:
    append_event(tmp_path, text="y" * (1999 - 24) + _TOKEN + " and more after it" * 10)
    shown = read_feed(tmp_path).events[0].text
    assert "ghp_" not in shown and _TOKEN_TAIL[:8] not in shown
    assert "[REDACTED]" in shown


# A whole private key in a 200-character field (title, owner, an event's source):
# cut first, it lost its END line and its body showed; scrubbed first, it goes.
_KEY_LINE = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7SHORTmarker00"


@pytest.mark.parametrize("newline", ["\\n", "\n"], ids=["escaped", "real"])
def test_a_key_in_a_200_character_field_is_scrubbed_whole(tmp_path: Path, newline: str) -> None:
    key = newline.join(
        ["-----BEGIN RSA PRIVATE KEY-----", *[_KEY_LINE] * 25, "-----END RSA PRIVATE KEY-----"]
    )
    write_card(tmp_path, _card(title=key, owner=key))
    append_event(tmp_path, source=key)
    feed = read_feed(tmp_path)
    for shown in (feed.cards[0].title, feed.cards[0].owner, feed.events[0].source):
        assert "SHORTmarker" not in shown and "MIIEvQIB" not in shown
        assert shown == "[REDACTED]"
    assert "SHORTmarker" not in wire_frame(feed)


# ── TD-5444: the scrubbed frames are made once per change ─────────────────


def _count_scrubs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from tstd import code_feed

    seen: list[str] = []
    real = code_feed.scrub_wire_json

    def counting(payload: str) -> str:
        seen.append(payload)
        return real(payload)

    monkeypatch.setattr(code_feed, "scrub_wire_json", counting)
    return seen


async def test_each_change_is_scrubbed_once_per_kind_of_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scrubs = _count_scrubs(monkeypatch)
    write_card(tmp_path, _card(now="first"))
    watcher = FeedWatcher(lambda: tmp_path, _ignore)
    feed = await watcher.snapshot()
    window = [await watcher.wire(feed, peer=False) for _ in range(3)]
    phone = [await watcher.wire(feed, peer=True) for _ in range(3)]
    assert len(scrubs) == 2  # one window frame, one phone frame
    assert len(set(window)) == 1 and len(set(phone)) == 1
    own, peer = parse_daemon_event(window[0]), parse_daemon_event(phone[0])
    assert isinstance(own, CodeFeed) and own.folder == str(tmp_path)
    assert isinstance(peer, CodeFeed) and peer.folder == ""  # kept apart: no path to a phone
    assert await watcher.snapshot() is feed  # nothing changed: same feed, same frames
    assert await watcher.wire(feed, peer=True) == phone[0] and len(scrubs) == 2

    write_card(tmp_path, _card(now="second"))  # the fingerprint changes
    changed = await watcher.snapshot()
    assert changed is not feed
    fresh = parse_daemon_event(await watcher.wire(changed, peer=True))
    assert isinstance(fresh, CodeFeed) and fresh.cards[0].now == "second"
    assert len(scrubs) == 3


# A secret registered at run time (register_secret_value, e.g. an MCP server's
# token) after the frames were made: the next push must not send it raw.
_RUNTIME_SECRET = "plain-runtime-value-7Hq2xW9k"


def _fresh_known_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from tstd import logging as tstd_logging

    monkeypatch.setattr(tstd_logging, "_KNOWN_SECRETS", tstd_logging._KNOWN_SECRETS)


async def test_a_secret_registered_after_caching_never_reaches_a_push_or_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.logging import register_secret_value

    _fresh_known_secrets(monkeypatch)
    daemon = Daemon(data_dir=tmp_path / "data")
    sent: list[str] = []

    async def broadcast(payload: str, **kwargs: Any) -> int:
        sent.extend([payload, kwargs.get("remote_payload") or ""])
        return 1

    daemon.ws_server.broadcast = broadcast  # type: ignore[method-assign]
    folder = tmp_path / "data" / "code-feed"
    write_card(folder, _card(now=f"the deploy token is {_RUNTIME_SECRET}"))
    daemon._code_feed = FeedWatcher(lambda: folder, daemon._push_code_feed)
    phone, window = _Conn(), _Conn()
    peers = daemon.ws_server._peers
    peers[phone] = PeerView(remote=True, machine=False, viewer=False, phone=True)  # type: ignore[index]
    peers[window] = PeerView(remote=False, machine=False, viewer=False)  # type: ignore[index]
    try:
        feed = await daemon._code_feed.snapshot()
        await daemon._push_code_feed(feed)
        assert all(_RUNTIME_SECRET in frame for frame in sent)  # not a secret yet: cached as is
        register_secret_value(_RUNTIME_SECRET)
        sent.clear()
        await daemon._push_code_feed(feed)
        replies = [await _ask(daemon, window), await _ask(daemon, phone)]
        assert len(sent) == 2
        for frame in sent + replies:
            assert _RUNTIME_SECRET not in frame and "[REDACTED]" in frame
    finally:
        await daemon._shutdown()


async def test_a_frame_scrubbed_while_a_secret_was_registered_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import code_feed
    from tstd.logging import register_secret_value

    _fresh_known_secrets(monkeypatch)
    folder = tmp_path / "feed"
    write_card(folder, _card(now=f"the deploy token is {_RUNTIME_SECRET}"))
    watcher = FeedWatcher(lambda: folder, _ignore)
    feed = await watcher.snapshot()
    real = code_feed.wire_frame

    def registered_meanwhile(feed: CodeFeed) -> str:
        frame = real(feed)
        register_secret_value(_RUNTIME_SECRET)
        return frame

    monkeypatch.setattr(code_feed, "wire_frame", registered_meanwhile)
    await watcher.wire(feed, peer=False)  # scrubbed before the value was a secret
    monkeypatch.setattr(code_feed, "wire_frame", real)
    assert _RUNTIME_SECRET not in await watcher.wire(feed, peer=False)


async def test_a_feed_that_is_no_longer_current_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scrubs = _count_scrubs(monkeypatch)
    write_card(tmp_path, _card(now="old"))
    watcher = FeedWatcher(lambda: tmp_path, _ignore)
    old = await watcher.snapshot()
    # A different size, so the fingerprint changes even where file times are coarse.
    write_card(tmp_path, _card(now="newer"))
    new = await watcher.snapshot()
    for _ in range(2):
        frame = parse_daemon_event(await watcher.wire(old, peer=False))
        assert isinstance(frame, CodeFeed) and frame.cards[0].now == "old"
    assert len(scrubs) == 2  # the old feed is scrubbed each time, never kept
    current = parse_daemon_event(await watcher.wire(new, peer=False))
    assert isinstance(current, CodeFeed) and current.cards[0].now == "newer"


async def test_a_push_and_a_get_share_the_scrubbed_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import daemon as daemon_module

    scrubs = _count_scrubs(monkeypatch)
    funnel: list[str] = []
    real_funnel = daemon_module.scrub_wire_json

    def funnel_scrub(payload: str) -> str:
        funnel.append(payload)
        return real_funnel(payload)

    monkeypatch.setattr(daemon_module, "scrub_wire_json", funnel_scrub)
    daemon = Daemon(data_dir=tmp_path / "data")
    sent: list[tuple[str, str | None]] = []

    async def broadcast(
        payload: str,
        *,
        audience: str = "all",
        loopback_only: bool = False,
        remote_payload: str | None = None,
    ) -> int:
        sent.append((payload, remote_payload))
        return 1

    daemon.ws_server.broadcast = broadcast  # type: ignore[method-assign]
    folder = tmp_path / "data" / "code-feed"
    write_card(folder, _card(now="pushed"))
    daemon._code_feed = FeedWatcher(lambda: folder, daemon._push_code_feed)
    phone, window = _Conn(), _Conn()
    peers = daemon.ws_server._peers
    peers[phone] = PeerView(remote=True, machine=False, viewer=False, phone=True)  # type: ignore[index]
    peers[window] = PeerView(remote=False, machine=False, viewer=False)  # type: ignore[index]
    try:
        feed = await daemon._code_feed.snapshot()
        await daemon._push_code_feed(feed)
        ((local, remote),) = sent
        assert len(scrubs) == 2
        assert await _ask(daemon, window) == local
        assert await _ask(daemon, phone) == remote
        assert len(scrubs) == 2  # the gets reuse the push's frames...
        assert len(funnel) == 2  # ...and each reply still goes through the funnel's scrub
    finally:
        await daemon._shutdown()


# ── TD-5448: one bad card or line never stops the feed ──────────────────────

_GOOD_CARD = _card(id="good", title="Still here")
_DEEP = "[" * 3000 + "]" * 3000
# Each bad card holds a value no reason may show.
BAD_CARDS: dict[str, tuple[str, str]] = {
    "updated_year_1_east": (
        json.dumps(_card(id="bad", updated="0001-01-01T00:00:00+01:00", now="VALUEmarker")),
        "updated: out of range",
    ),
    "updated_year_9999_west": (
        json.dumps(_card(id="bad", updated="9999-12-31T23:59:59-01:00", now="VALUEmarker")),
        "updated: out of range",
    ),
    "nested_3000_deep": (
        json.dumps(_card(id="bad", now="VALUEmarker"))[:-1] + f', "x": {_DEEP}}}',
        "too deeply nested",
    ),
    "nested_20000_deep_unclosed": (
        '{"now": "VALUEmarker", "x": ' + "[" * 20000,
        "too deeply nested",
    ),
    "order_infinity": (
        json.dumps(_card(id="bad", now="VALUEmarker"))[:-1] + ', "order": Infinity}',
        "order: isn't a finite number",
    ),
    "order_nan": (
        json.dumps(_card(id="bad", now="VALUEmarker"))[:-1] + ', "order": NaN}',
        "order: isn't a finite number",
    ),
    "order_1e400": (
        json.dumps(_card(id="bad", now="VALUEmarker"))[:-1] + ', "order": 1e400}',
        "order: isn't a finite number",
    ),
    "order_1e30": (
        json.dumps(_card(id="bad", now="VALUEmarker"))[:-1] + ', "order": 1e30}',
        "order: is too big a number",
    ),
    # Found by review: valid JSON that no UTF-8 frame can carry stopped the feed.
    "lone_surrogate": (
        json.dumps(_card(id="bad", now="\udfffVALUEmarker")),
        "now: isn't UTF-8 text",
    ),
}
BAD_LINES: dict[str, tuple[str, str]] = {
    "ts_year_1_east": (
        json.dumps({**_GOOD_LINE, "ts": "0001-01-01T00:00:00+01:00", "text": "VALUEmarker"}),
        "ts: out of range",
    ),
    "ts_year_9999_west": (
        json.dumps({**_GOOD_LINE, "ts": "9999-12-31T23:59:59-01:00", "text": "VALUEmarker"}),
        "ts: out of range",
    ),
    # A deep line never stopped the feed; this checks the words ("isn't valid JSON" before).
    "nested_3000_deep": (
        json.dumps({**_GOOD_LINE, "text": "VALUEmarker"})[:-1] + f', "x": {_DEEP}}}',
        "too deeply nested",
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_CARDS))
def test_one_bad_card_never_stops_the_feed(tmp_path: Path, case: str) -> None:
    text, reason = BAD_CARDS[case]
    write_card(tmp_path, _GOOD_CARD)
    (tmp_path / "cards" / "bad.json").write_text(text, encoding="utf-8")
    append_event(tmp_path, card="good", text="fine")
    feed = read_feed(tmp_path)
    assert [card.id for card in feed.cards] == ["good"] and len(feed.events) == 1
    assert [(p.file, p.reason) for p in feed.problems] == [("cards/bad.json", reason)]
    assert "VALUEmarker" not in feed.model_dump_json()


def test_a_card_file_name_that_is_not_utf8_never_stops_the_feed(tmp_path: Path) -> None:
    # Found by review: the name's bad byte reached the frame and stopped the feed.
    write_card(tmp_path, _GOOD_CARD)
    cards = os.fsencode(tmp_path / "cards")
    try:
        with open(os.path.join(cards, b"\xffbad.json"), "wb") as handle:
            handle.write(json.dumps(_card(id="bad")).encode())
    except OSError:
        pytest.skip("this filesystem refuses a name that isn't UTF-8")
    feed = read_feed(tmp_path)
    wire_frame(feed)
    assert [card.id for card in feed.cards] == ["good"]
    assert [(p.file, p.reason) for p in feed.problems] == [
        ("cards/\ufffdbad.json", "id does not match the file name")
    ]


_LONG_NAME = "a" * 300  # past every filesystem's name limit: ENAMETOOLONG


def _events_to_a_long_name(feed_dir: Path, _tmp: Path) -> Path | None:
    (feed_dir / "events.jsonl").symlink_to(_LONG_NAME)
    return None


def _events_into_a_locked_folder(feed_dir: Path, tmp: Path) -> Path | None:
    locked = tmp / "locked"
    locked.mkdir()
    (locked / "events.jsonl").write_text("", encoding="utf-8")
    (feed_dir / "events.jsonl").symlink_to(locked / "events.jsonl")
    locked.chmod(0o600)  # no execute bit: nothing inside can be reached
    return locked


def _cards_to_a_long_name(feed_dir: Path, _tmp: Path) -> Path | None:
    for card in (feed_dir / "cards").iterdir():
        card.unlink()
    (feed_dir / "cards").rmdir()
    (feed_dir / "cards").symlink_to(_LONG_NAME)
    return None


def _feed_folder_locked(feed_dir: Path, _tmp: Path) -> Path | None:
    feed_dir.chmod(0o600)
    return feed_dir


def _card_through_a_missing_folder_to_a_loop(feed_dir: Path, _tmp: Path) -> Path | None:
    cards = feed_dir / "cards"
    (cards / "loop").symlink_to("loop")
    (cards / "x.json").symlink_to("missing/../loop")
    return None


def _events_through_a_missing_folder_to_a_loop(feed_dir: Path, _tmp: Path) -> Path | None:
    (feed_dir / "loop").symlink_to("loop")
    (feed_dir / "events.jsonl").symlink_to("missing/../loop")
    return None


def _cards_without_a_read_bit(feed_dir: Path, _tmp: Path) -> Path | None:
    (feed_dir / "cards").chmod(0o300)
    return feed_dir / "cards"


def _cards_as(kind: str) -> Callable[[Path, Path], Path | None]:
    def make(feed_dir: Path, _tmp: Path) -> Path | None:
        cards = feed_dir / "cards"
        for card in cards.iterdir():
            card.unlink()
        cards.rmdir()
        if kind == "file":
            cards.write_text("x", encoding="utf-8")
        else:
            cards.symlink_to("cards")
        return None

    return make


# case: (make it, available, cards kept, events kept, problems)
PATH_ERRORS: dict[
    str, tuple[Callable[[Path, Path], Path | None], bool, list[str], int, list[tuple[str, str]]]
] = {
    "events.jsonl links to a name too long": (
        _events_to_a_long_name,
        True,
        ["good"],
        0,
        [("events.jsonl", "File name too long")],
    ),
    "events.jsonl links into a folder with no execute bit": (
        _events_into_a_locked_folder,
        True,
        ["good"],
        0,
        [("events.jsonl", "Permission denied")],
    ),
    "cards links to a name too long": (
        _cards_to_a_long_name,
        True,
        [],
        1,
        [("cards", "File name too long")],
    ),
    "a card links through a missing folder to a loop": (
        _card_through_a_missing_folder_to_a_loop,
        True,
        ["good"],
        0,
        [("cards/x.json", "a symlink loop")],
    ),
    "events.jsonl links through a missing folder to a loop": (
        _events_through_a_missing_folder_to_a_loop,
        True,
        ["good"],
        0,
        [("events.jsonl", "a symlink loop")],
    ),
    "cards has no read bit": (
        _cards_without_a_read_bit,
        True,
        [],
        0,
        [("cards", "Permission denied")],
    ),
    "cards is a file": (_cards_as("file"), True, [], 0, [("cards", "not a folder")]),
    "cards is a symlink loop": (_cards_as("loop"), True, [], 0, [("cards", "a symlink loop")]),
    "the feed folder has no execute bit": (
        _feed_folder_locked,
        True,
        [],
        0,
        [("cards", "Permission denied"), ("events.jsonl", "Permission denied")],
    ),
}


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks and modes differ on Windows")
@pytest.mark.parametrize("case", sorted(PATH_ERRORS))
def test_a_path_that_cannot_be_checked_never_stops_the_feed(tmp_path: Path, case: str) -> None:
    # Re-review: Path.exists()/is_dir() raise for these, and they were checked
    # outside the try, so read_feed and the watcher's fingerprint failed.
    make, available, cards, events, problems = PATH_ERRORS[case]
    feed_dir = tmp_path / "feed"
    write_card(feed_dir, _GOOD_CARD)
    if events:
        (feed_dir / "events.jsonl").write_text("", encoding="utf-8")
        append_event(feed_dir, card="good", text="kept")
    locked = make(feed_dir, tmp_path)
    try:
        if locked is not None and os.access(locked, os.R_OK | os.X_OK):
            pytest.skip("running as a user that no mode stops")
        feed = read_feed(feed_dir)
        mark = fingerprint(feed_dir)
    finally:
        if locked is not None:
            locked.chmod(0o700)
    assert feed.available is available
    assert [card.id for card in feed.cards] == cards
    assert len(feed.events) == events
    assert [(p.file, p.reason) for p in feed.problems] == problems
    wire_frame(feed)
    assert mark  # the watcher's check didn't raise either


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_feed_folder_that_cannot_be_checked_is_listed_not_raised(tmp_path: Path) -> None:
    folder = tmp_path / "feed"
    folder.symlink_to(_LONG_NAME)
    feed = read_feed(folder)
    assert feed.available is False
    assert [(p.file, p.reason) for p in feed.problems] == [(".", "File name too long")]
    assert fingerprint(folder)


@pytest.mark.parametrize("case", sorted(BAD_LINES))
def test_one_bad_events_line_never_stops_the_feed(tmp_path: Path, case: str) -> None:
    text, reason = BAD_LINES[case]
    write_card(tmp_path, _GOOD_CARD)
    append_event(tmp_path, card="good", text="before")
    with (tmp_path / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(text + "\n")
    append_event(tmp_path, card="good", text="after")
    feed = read_feed(tmp_path)
    assert [card.id for card in feed.cards] == ["good"]
    assert [event.text for event in feed.events] == ["after", "before"]
    assert [(p.file, p.reason) for p in feed.problems] == [("events.jsonl", f"1 line: {reason}")]
    assert "VALUEmarker" not in feed.model_dump_json()


async def test_the_watcher_keeps_pushing_past_a_bad_card(tmp_path: Path) -> None:
    pushed: list[CodeFeed] = []

    async def record(feed: CodeFeed) -> None:
        pushed.append(feed)

    write_card(tmp_path, _GOOD_CARD)
    watcher = FeedWatcher(lambda: tmp_path, record, interval=0.01)
    stop = asyncio.Event()
    task = asyncio.create_task(watcher.run(stop))
    try:
        await _until(lambda: watcher._mark is not None)  # the first read only primes
        (tmp_path / "cards" / "bad.json").write_text(BAD_CARDS["updated_year_1_east"][0])
        await _until(lambda: any(feed.problems for feed in pushed))
        assert [card.id for card in pushed[-1].cards] == ["good"]
    finally:
        stop.set()
        await task
