"""TD-5442: the Code feed pushes only what changed.

Each feed has a version (``rev``); each card and the milestone list carry the counter they last
changed at. A client that applies deltas (hello feature ``code_feed_delta``) gets only what changed
since the version it holds; ``get_code_feed`` takes ``since``; a hub keeps each paired computer's
version and asks only for what changed. Older clients and older computers get the whole feed.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.fake_remote import FakeRemote
from tests.machine_helpers import LOCAL, FakeKeychain, eventually
from tests.test_code_feed import append_event, write_card
from tstd.bridge import Bridge
from tstd.bridge_machine import Timings
from tstd.code_feed import (
    DELTA_HISTORY,
    DeltaGap,
    FeedVersions,
    FeedWatcher,
    apply_delta,
    make_delta,
    wire_frame,
)
from tstd.daemon import Daemon
from tstd.machines import MachineRecord, MachineRegistry
from tstd.peer_policy import CODE_FEED_DELTA_FEATURE, PeerView, classify
from tstd.protocol import CodeFeed, CodeFeedCard, CodeFeedEntry, parse_client_message


def _feed(cards: list[dict[str, Any]], events: list[dict[str, Any]], **rest: Any) -> CodeFeed:
    return CodeFeed(
        available=True,
        cards=[CodeFeedCard(**c) for c in cards],
        events=[CodeFeedEntry(**e) for e in events],
        **rest,
    )


def _ev(n: int, card: str = "a") -> dict[str, Any]:
    return {"ts": f"2026-12-05T06:{n // 60:02d}:{n % 60:02d}Z", "card": card, "text": f"step {n}"}


def _same(a: CodeFeed, b: CodeFeed) -> bool:
    keep = {
        "cards",
        "events",
        "rev",
        "events_rev",
        "folder",
        "available",
        "problems",
        "unsupported",
    }
    return a.model_dump(include=keep) == b.model_dump(include=keep)


# ------------------------------------------------------------------ versions


def test_a_feed_that_reads_the_same_keeps_its_version() -> None:
    v = FeedVersions()
    one = v.stamp(_feed([{"id": "a", "title": "A"}], [_ev(1)], read_at="2026-12-05T06:00:00Z"))
    again = v.stamp(_feed([{"id": "a", "title": "A"}], [_ev(1)], read_at="2026-12-05T06:00:02Z"))
    assert again is one and one.rev == f"{v.epoch}.1"


def test_an_unchanged_card_keeps_its_version_and_a_changed_one_moves() -> None:
    v = FeedVersions()
    v.stamp(_feed([{"id": "a", "title": "A"}, {"id": "b", "title": "B"}], [_ev(1)]))
    two = v.stamp(
        _feed([{"id": "a", "title": "A"}, {"id": "b", "title": "B", "now": "busy"}], [_ev(1)])
    )
    assert [c.rev for c in two.cards] == [1, 2]
    assert two.events_rev == 1  # the milestone list did not change
    three = v.stamp(
        _feed(
            [{"id": "a", "title": "A"}, {"id": "b", "title": "B", "now": "busy"}], [_ev(2), _ev(1)]
        )
    )
    assert [c.rev for c in three.cards] == [1, 2] and three.events_rev == 3


def test_a_restart_never_matches_an_old_version() -> None:
    first, second = FeedVersions(), FeedVersions()
    first.stamp(_feed([{"id": "a", "title": "A"}], []))
    old = first.current
    assert old is not None and second.delta(old.rev) is None


# ------------------------------------------------------------------ deltas rebuild the feed exactly


def _random_feeds(seed: int, steps: int = 40) -> list[CodeFeed]:
    rnd = random.Random(seed)
    cards: dict[str, dict[str, Any]] = {
        f"c{i}": {"id": f"c{i}", "title": f"Card {i}"} for i in range(5)
    }
    events: list[dict[str, Any]] = [_ev(i) for i in range(10)][::-1]
    n = 100
    out = []
    seen: list[dict[str, Any]] = []  # cards as they were, to come back to (review F3)
    for _ in range(steps):
        move = rnd.choice(
            [
                "event",
                "event",
                "edit",
                "add",
                "remove",
                "order",
                "rewrite",
                "none",
                "trim",
                "revert",
            ]
        )
        if move == "event":
            for _ in range(rnd.randint(1, 3)):
                n += 1
                events.insert(0, _ev(n, rnd.choice(list(cards) or ["x"])))
        elif move == "edit" and cards:
            cid = rnd.choice(list(cards))
            cards[cid] = {**cards[cid], "now": f"now {rnd.random():.4f}"}
        elif move == "add":
            n += 1
            cards[f"c{n}"] = {"id": f"c{n}", "title": f"Card {n}"}
        elif move == "remove" and len(cards) > 1:
            cards.pop(rnd.choice(list(cards)))
        elif move == "order":
            items = list(cards.items())
            rnd.shuffle(items)
            cards = dict(items)
        elif move == "rewrite":
            events = [_ev(n - i) | {"text": f"rewritten {i}"} for i in range(rnd.randint(0, 8))]
        elif move == "trim":
            events = events[: max(0, len(events) - rnd.randint(1, 4))]
        elif move == "revert" and seen:
            back = dict(
                rnd.choice(seen)
            )  # a card as it once was: A -> B -> A, or back after a removal
            cards[back["id"]] = back
        seen.extend(dict(c) for c in cards.values())
        events = events[:30]  # the feed carries the newest only
        out.append(_feed(list(cards.values()), list(events)))
    return out


@pytest.mark.parametrize("seed", range(25))
def test_a_delta_from_any_recent_version_rebuilds_the_newer_feed(seed: int) -> None:
    v = FeedVersions()
    stamped = [v.stamp(f) for f in _random_feeds(seed)]
    for i, old in enumerate(stamped):
        for new in stamped[i + 1 : i + 6]:
            delta = make_delta(old, new)
            assert delta is not None and _same(apply_delta(old, delta), new)
    # And through the history the watcher keeps:
    latest = stamped[-1]
    for old in stamped[-DELTA_HISTORY:]:
        delta = v.delta(old.rev)
        assert delta is not None and _same(apply_delta(old, delta), latest)


def test_new_events_on_top_go_alone_with_how_many_to_keep() -> None:
    v = FeedVersions()
    old = v.stamp(_feed([{"id": "a", "title": "A"}], [_ev(i) for i in range(30, 0, -1)]))
    new = v.stamp(
        _feed([{"id": "a", "title": "A"}], [_ev(i) for i in range(31, 1, -1)])
    )  # one on, one off
    delta = make_delta(old, new)
    assert [e.text for e in delta.events] == ["step 31"] and delta.events_total == 30
    assert delta.cards == [] and delta.card_ids == ["a"]


def test_a_delta_that_does_not_start_from_the_feed_held_is_refused() -> None:
    v = FeedVersions()
    one = v.stamp(_feed([{"id": "a", "title": "A"}], []))
    two = v.stamp(_feed([{"id": "a", "title": "B"}], []))
    three = v.stamp(_feed([{"id": "a", "title": "C"}], []))
    delta = v.delta(two.rev)
    assert delta is not None and delta.base == two.rev
    with pytest.raises(DeltaGap):
        apply_delta(one, delta)
    assert _same(apply_delta(two, delta), three)


# ------------------------------------------------------------------ the wire


def test_get_code_feed_takes_since_and_the_hello_feature_marks_a_delta_viewer() -> None:
    msg = parse_client_message(json.dumps({"type": "get_code_feed", "since": "ab12cd34.7"}))
    assert getattr(msg, "since", None) == "ab12cd34.7"
    assert (
        getattr(parse_client_message(json.dumps({"type": "get_code_feed"})), "since", "x") is None
    )
    assert classify(False, None, ["machines", CODE_FEED_DELTA_FEATURE]).feed_delta is True
    assert classify(False, None, ["machines"]).feed_delta is False


async def test_the_watcher_answers_since_with_a_delta_and_an_unknown_version_whole(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "feed"
    write_card(folder, {"format": 1, "id": "a", "title": "A"})
    watcher = FeedWatcher(lambda: folder, _ignore)
    first = await watcher.snapshot()
    append_event(folder, ts="2026-12-05T06:00:01Z", card="a", text="one")
    second = await watcher.snapshot()
    assert first.rev != second.rev
    delta = json.loads(await watcher.reply(first.rev, peer=False))
    assert delta["base"] == first.rev and delta["rev"] == second.rev
    assert delta["cards"] == [] and [e["text"] for e in delta["events"]] == ["one"]
    whole = json.loads(await watcher.reply("ffffffff.1", peer=False))
    assert whole["base"] is None and whole["rev"] == second.rev and whole["cards"][0]["id"] == "a"
    peer = json.loads(await watcher.reply(first.rev, peer=True))
    assert peer["folder"] == "" and peer["base"] == first.rev


async def _ignore(_feed: CodeFeed) -> None:
    return None


class _Conn:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)


async def test_a_push_carries_only_the_change_to_a_viewer_that_applies_deltas(
    tmp_path: Path,
) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    folder = tmp_path / "data" / "code-feed"
    for i in range(5):
        write_card(folder, {"format": 1, "id": f"c{i}", "title": f"Card {i}", "now": "x" * 3000})
    delta_viewer, old_viewer, phone = _Conn(), _Conn(), _Conn()
    views = {
        delta_viewer: PeerView(remote=False, machine=False, viewer=True, feed_delta=True),
        old_viewer: PeerView(remote=False, machine=False, viewer=True),
        phone: PeerView(remote=True, machine=False, viewer=True, phone=True, feed_delta=True),
    }
    for conn, view in views.items():
        daemon.ws_server._handshaken.add(conn)  # type: ignore[arg-type]
        daemon.ws_server._peers[conn] = view  # type: ignore[index]
    daemon._code_feed = FeedWatcher(lambda: folder, daemon._push_code_feed, interval=0.01)
    stop = asyncio.Event()
    task = asyncio.create_task(daemon._code_feed.run(stop))
    try:
        await asyncio.sleep(0.05)  # primed, nothing pushed
        append_event(folder, ts="2026-12-05T06:00:01Z", card="c1", text="one")
        await eventually(lambda: bool(delta_viewer.sent and old_viewer.sent and phone.sent))
        await asyncio.sleep(0.05)
    finally:
        stop.set()
        await task
    held = await daemon._code_feed.snapshot()
    small, whole, phone_frame = (json.loads(c.sent[-1]) for c in (delta_viewer, old_viewer, phone))
    assert (
        small["base"] is not None and small["cards"] == [] and small["events"][0]["text"] == "one"
    )
    assert (
        whole["base"] is None and len(whole["cards"]) == 5
    )  # an older window: the whole feed, as before
    assert (
        phone_frame["base"] == small["base"]
        and phone_frame["folder"] == ""
        and small["folder"] == str(folder)
    )
    assert len(delta_viewer.sent[-1]) * 10 < len(old_viewer.sent[-1])
    assert small["rev"] == whole["rev"] == held.rev


# ------------------------------------------------------------------ the hub


MCH = "mch_0123456789ab"
KEY = "k" * 64
FAST = Timings(
    linger_seconds=0.3, queue_seconds=0.3, queue_limit=3, debounce_seconds=0.05, refresh_seconds=0.1
)


async def _fast_sleep(seconds: float) -> None:
    await asyncio.sleep(min(seconds, 0.05))


class _Viewer:
    def __init__(self, delta: bool) -> None:
        self.delta = delta
        self.frames: list[dict[str, Any]] = []

    def feeds(self) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("type") == "code_feed"]


@pytest.fixture
async def remote(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeRemote]:
    FakeKeychain().install(monkeypatch).keys[MCH] = KEY
    srv = FakeRemote(KEY)
    await srv.start()
    try:
        yield srv
    finally:
        await srv.stop()


@pytest.fixture
async def bridge(tmp_path: Path, remote: FakeRemote) -> AsyncIterator[Bridge]:
    registry = MachineRegistry(tmp_path)
    registry.load()
    registry.put(
        MachineRecord(
            id=MCH,
            name="tower",
            host="127.0.0.1",
            port=remote.port,
            device_id="dev_000000000001",
            paired_at="2026-10-14T00:00:00Z",
            machine_id=remote.machine_id,
        )
    )

    async def deliver(viewer: _Viewer, payload: str) -> None:
        viewer.frames.append(json.loads(payload))

    async def nothing(*_args: Any) -> None:
        return None

    made = Bridge(
        registry,
        machine_id=lambda: "mid_ffffffffffffffff",
        deliver=deliver,
        on_rows=nothing,
        on_machines=nothing,
        policy=LOCAL,
        link_sleep=_fast_sleep,
        timings=FAST,
        wants_feed_delta=lambda viewer: viewer.delta,
    )
    try:
        yield made
    finally:
        await made.stop()


class _VersionedRemote:
    """The other computer's side: real versions, answering ``since`` as the daemon does."""

    def __init__(self) -> None:
        self.versions = FeedVersions()
        self.cards = [{"id": f"c{i}", "title": f"Card {i}", "now": "x" * 2000} for i in range(4)]
        self.events: list[dict[str, Any]] = []
        self.asked: list[str | None] = []
        self.restamp()

    def restamp(self) -> None:
        self.versions.stamp(_feed(self.cards, self.events))

    def answer(self, since: str | None) -> dict[str, Any]:
        self.asked.append(since)
        current = self.versions.current
        assert current is not None
        delta = self.versions.delta(since)
        return json.loads(wire_frame(delta if delta is not None else current))


async def test_the_hub_asks_only_for_what_changed_and_passes_deltas_on(
    bridge: Bridge, remote: FakeRemote
) -> None:
    other = _VersionedRemote()
    remote.feed_for = other.answer
    new, old = _Viewer(delta=True), _Viewer(delta=False)
    bridge.viewer_connected(new)
    bridge.viewer_connected(old)
    await eventually(lambda: bool(new.feeds()) and bool(old.feeds()))
    await eventually(lambda: len([s for s in other.asked if s]) >= 2)
    assert len(new.feeds()) == 1  # unchanged answers are not passed on
    first = new.feeds()[0]
    assert first["base"] is None and len(first["cards"]) == 4 and first["machine"] == MCH
    other.events.insert(0, _ev(1, "c2"))
    other.restamp()
    await eventually(lambda: len(new.feeds()) == 2 and len(old.feeds()) == 2)
    small, whole = new.feeds()[-1], old.feeds()[-1]
    assert (
        small["base"] == first["rev"]
        and small["cards"] == []
        and small["events"][0]["text"] == "step 1"
    )
    assert (
        whole["base"] is None
        and len(whole["cards"]) == 4
        and whole["events"][0]["text"] == "step 1"
    )
    assert small["machine"] == whole["machine"] == MCH and small["folder"] == ""
    # The hub's own copy is the whole feed, for a viewer that connects later.
    (cached,) = bridge.cached_feeds()
    assert json.loads(cached)["rev"] == small["rev"] and len(json.loads(cached)["cards"]) == 4


async def test_the_hub_asks_for_the_whole_feed_after_a_gap(
    bridge: Bridge, remote: FakeRemote
) -> None:
    other = _VersionedRemote()
    remote.feed_for = other.answer
    viewer = _Viewer(delta=True)
    bridge.viewer_connected(viewer)
    await eventually(lambda: bool(viewer.feeds()))
    for i in range(DELTA_HISTORY + 2):  # further back than the other computer remembers
        other.events.insert(0, _ev(i, "c1"))
        other.restamp()
    await eventually(lambda: viewer.feeds()[-1].get("rev") == other.versions.current.rev)  # type: ignore[union-attr]
    assert viewer.feeds()[-1]["events"][0]["text"] == f"step {DELTA_HISTORY + 1}"


async def test_an_older_computer_is_never_asked_with_since(
    bridge: Bridge, remote: FakeRemote
) -> None:
    remote.feed = {
        "folder": "/feed",
        "available": True,
        "cards": [{"id": "a", "title": "A"}],
        "events": [],
    }
    viewer = _Viewer(delta=True)
    bridge.viewer_connected(viewer)
    await eventually(lambda: len(remote.got("get_code_feed")) >= 3)
    assert all("since" not in f for f in remote.got("get_code_feed"))
    assert viewer.feeds()[0]["base"] is None


# ------------------------------------------------------------------ bytes per hour at a 2 s cadence


async def test_bytes_per_hour_at_a_two_second_cadence(tmp_path: Path) -> None:
    """The ticket's case: a ~138 KB feed written every 2 s. Measured here over 60 writes, each a new
    event and a changed card, then scaled to an hour (1,800 writes)."""
    folder = tmp_path / "feed"
    for i in range(8):
        write_card(
            folder,
            {
                "format": 1,
                "id": f"c{i}",
                "title": f"Card {i}",
                "now": "n" * 3900,
                "next": "x" * 3900,
                "where": "w" * 3900,
            },
        )
    for i in range(200):
        append_event(
            folder,
            ts=f"2026-12-05T05:{i // 60:02d}:{i % 60:02d}Z",
            card=f"c{i % 8}",
            text="e" * 200,
        )
    watcher = FeedWatcher(lambda: folder, _ignore)
    held = await watcher.snapshot()
    whole_bytes = delta_bytes = 0
    writes = 60
    for n in range(writes):
        append_event(
            folder, ts=f"2026-12-05T06:{n // 60:02d}:{n % 60:02d}Z", card="c3", text=f"write {n}"
        )
        write_card(
            folder,
            {
                "format": 1,
                "id": "c3",
                "title": "Card 3",
                "now": f"step {n} " + "n" * 3800,
                "next": "x" * 3900,
                "where": "w" * 3900,
            },
        )
        feed = await watcher.snapshot()
        whole_bytes += len((await watcher.wire(feed, peer=True)).encode())
        delta = await watcher.wire_delta(held.rev, peer=True)
        assert delta is not None
        delta_bytes += len(delta.encode())
        held = feed
    per_hour = 1800 / writes
    whole_mb, delta_mb = whole_bytes * per_hour / 1e6, delta_bytes * per_hour / 1e6
    print(
        f"\nTD-5442 bytes/hour at a 2 s cadence, feed {whole_bytes / writes / 1000:.0f} KB: "
        f"whole {whole_mb:.1f} MB/h, deltas {delta_mb:.1f} MB/h"
    )
    assert whole_bytes / writes > 130_000  # the ticket's feed size
    assert delta_mb < whole_mb / 10


# ------------------------------------------------------------------ review fixes


def test_two_cards_that_read_alike_after_redaction_still_show_and_go_whole(tmp_path: Path) -> None:
    # Review F1: two card files named like secrets are both read as "[REDACTED]"; the feed shows
    # both, as before, and a client gets the whole feed instead of a delta naming cards by id.
    v = FeedVersions()
    one = v.stamp(
        _feed([{"id": "[REDACTED]", "title": "A"}, {"id": "[REDACTED]", "title": "B"}], [])
    )
    assert [c.title for c in one.cards] == ["A", "B"]
    two = v.stamp(
        _feed([{"id": "[REDACTED]", "title": "A2"}, {"id": "[REDACTED]", "title": "B"}], [])
    )
    assert two.rev != one.rev and v.delta(one.rev) is None and make_delta(one, two) is None
    with pytest.raises(DeltaGap):
        apply_delta(one, two.model_copy(update={"base": one.rev, "card_ids": ["[REDACTED]"]}))


async def test_a_secret_registered_after_a_version_sends_the_whole_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review F2 (the daemon's side): a client holding cards scrubbed before a secret was known
    # never gets a delta that keeps them; it gets the whole feed, scrubbed again.
    from tstd import code_feed

    count = {"n": 5}
    monkeypatch.setattr(code_feed, "known_secrets_count", lambda: count["n"])
    folder = tmp_path / "feed"
    write_card(folder, {"format": 1, "id": "a", "title": "A"})
    watcher = FeedWatcher(lambda: folder, _ignore)
    first = await watcher.snapshot()
    append_event(folder, ts="2026-12-05T06:00:01Z", card="a", text="one")
    await watcher.snapshot()
    assert await watcher.wire_delta(first.rev, peer=False) is not None
    count["n"] = 6
    assert await watcher.wire_delta(first.rev, peer=False) is None
    assert json.loads(await watcher.reply(first.rev, peer=False))["base"] is None


async def test_the_hub_heals_its_cached_copy_after_a_rename_or_a_secret(
    bridge: Bridge, remote: FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review F2: an answer whose version didn't change is still stamped and scrubbed again, and
    # after a secret is registered a viewer gets the whole feed (its unchanged cards were
    # scrubbed without it).
    from tstd import logging as tstd_logging

    monkeypatch.setattr(tstd_logging, "_KNOWN_SECRETS", tstd_logging._KNOWN_SECRETS)
    secret = "hubonlysecretvalue-zq81"
    other = _VersionedRemote()
    other.cards[0]["now"] = f"token {secret}"
    other.restamp()
    remote.feed_for = other.answer
    viewer = _Viewer(delta=True)
    bridge.viewer_connected(viewer)
    await eventually(lambda: bool(viewer.feeds()))
    assert secret in json.dumps(viewer.feeds()[0])  # not a secret yet
    tstd_logging.register_secret_value(secret)
    await eventually(lambda: len(viewer.feeds()) >= 2)
    after = viewer.feeds()[-1]
    assert after["base"] is None and len(after["cards"]) == 4  # the whole feed, scrubbed again
    assert secret not in json.dumps(after)
    (cached,) = bridge.cached_feeds()
    assert secret not in cached
