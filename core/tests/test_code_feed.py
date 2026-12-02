"""TD-5440: the Code feed — reading the folder, following it, and the wire.

Table-driven over fixture folders written the way an outside tool would:
cards by temp file and rename, events appended a line at a time.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tstd.code_feed import (
    CODE_FEED_EVENTS,
    FeedWatcher,
    fingerprint,
    read_feed,
    resolve_folder,
    tail_lines,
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
        ("BAD_ID.json", json.dumps(_card(id="BAD_ID")), "id must be"),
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
    long_text = "x" * 70_000  # longer than one read block
    path.write_text(f"first\n{long_text}\nlast\npartial-no-newline", encoding="utf-8")
    assert tail_lines(path, 2) == [long_text, "last"]
    assert tail_lines(path, 10) == ["first", long_text, "last"]
    path.write_text("only-partial", encoding="utf-8")
    assert tail_lines(path, 5) == []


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

    async def broadcast(payload: str, *, audience: str = "all", loopback_only: bool = False) -> int:
        calls.append((payload, audience))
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
    finally:
        stop.set()
        await asyncio.wait_for(task, 1)
        await daemon._shutdown()


async def _ask(daemon: Daemon, connection: Any) -> str:
    raw = await daemon._handle_message(json.dumps({"type": "get_code_feed"}), connection)
    assert raw is not None
    return raw
