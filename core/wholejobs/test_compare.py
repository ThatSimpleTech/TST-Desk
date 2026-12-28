"""What ``compare`` must see, and what it must leave to chance, on small recordings made here."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import segno

from .__main__ import main
from .compare import compare
from .job import _KINDS, every
from .test_picture import in_squares

CHATS = ("11111111-aaaa-4bbb-8ccc-000000000001", "22222222-aaaa-4bbb-8ccc-000000000002")
OTHERS = ("33333333-aaaa-4bbb-8ccc-000000000003", "44444444-aaaa-4bbb-8ccc-000000000004")
#: When the two runs began; each took a hundred seconds.
FIRST, SECOND = 1798383500.0, 1798390000.0
SWAP = {"cost_update": "told beside the answer"}

Message = dict[str, Any]
#: Seconds after the start, ``engine`` or ``window``, the message; what kind a question asks for.
Rows = Iterable[tuple[float, str, Message] | tuple[float, str, Message, str]]


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


class Made:
    """A recording as a job leaves it, made by hand; the same story at another time."""

    def __init__(self, folder: Path, began: float, chats: tuple[str, str]) -> None:
        self.folder, self.began, self.chats = folder, began, chats
        self.data = folder / "after/data"
        for name in ("model", "windows", "after/data"):
            (folder / name).mkdir(parents=True)
        self.job()
        self.calls([])

    def job(self, **facts: Any) -> None:
        runs = [{"exit": 0, "started_at": 0.0}]
        told = {"good": True, "why": "", "began": _iso(self.began), "seconds": 100.0}
        whole = {**told, "engine_runs": runs, **facts}
        (self.folder / "job.json").write_text(json.dumps(whole))

    def calls(self, seconds: Iterable[float]) -> None:
        """The engine's questions for the server's models."""
        notes = [{"at": at, "get": "/v1/models", "headers": {"host": "h"}} for at in seconds]
        text = "".join(json.dumps(note) + "\n" for note in notes)
        (self.folder / "model/calls.jsonl").write_text(text)

    def window(self, rows: Rows) -> None:
        lines = []
        for at, who, message, *asks_for in rows:
            more = {"asks_for": asks_for[0]} if asks_for else {}
            lines.append(json.dumps({"at": at, "from": who, **more, "message": message}))
        (self.folder / "windows/1.jsonl").write_text("\n".join(lines) + "\n")

    def says(self, *messages: Message) -> None:
        """The engine's messages, one each second."""
        self.window([(float(i), "engine", m) for i, m in enumerate(messages)])


def _asked(at: float, answer: Message) -> list[tuple[float, str, Message, str]]:
    """The window asks for the settings, and something aside, and is answered."""
    return [
        (at, "window", {"type": "get_setup_state"}, "setup_state"),
        (at, "window", {"type": "parse_job"}, "job_draft"),
        (at, "engine", answer, ""),
        (at, "engine", {"type": "job_draft"}, ""),
    ]


Pair = tuple[Made, Made]


@pytest.fixture
def two(tmp_path: Path) -> Pair:
    return Made(tmp_path / "one", FIRST, CHATS), Made(tmp_path / "other", SECOND, OTHERS)


def _differ(two: Pair, may_swap: dict[str, str] | None = None) -> str:
    """What compare tells, in one text; empty when there is no difference."""
    found = compare(two[0].folder, two[1].folder, may_swap or {})
    return "\n".join(map(": ".join, found))


# -- by content ----------------------------------------------------------------------


def test_the_order_of_the_fields_does_not_count(two: Pair) -> None:
    """Not in the messages, nor in the names of folders: the ids are numbered as they come."""
    for made, turned in zip(two, (False, True), strict=True):
        old, new = made.chats
        fields = [("type", "moved"), ("a_from", old), ("b_to", new)]
        made.says(dict(reversed(fields) if turned else fields))
        for chat, text in ((old, "old"), (new, "new")):
            (made.data / "sessions" / chat).mkdir(parents=True)
            (made.data / "sessions" / chat / "note.txt").write_text(text)
    assert _differ(two) == ""


def test_json_files_count_by_their_content(two: Pair) -> None:
    kept = {"title": "Garden", "starred": True}
    for made, blanks in zip(two, (None, 2), strict=True):
        (made.data / "sessions.json").write_text(json.dumps(kept, indent=blanks))
        turned = dict(reversed(kept.items())) if blanks else kept
        (made.data / "list.json.bak").write_text(json.dumps(turned))
        (made.data / "log.jsonl").write_text(json.dumps(turned, indent=None) + "\n{oops")
    assert _differ(two) == ""
    (two[1].data / "sessions.json").write_text(json.dumps({**kept, "starred": False}))
    assert "starred: true / false" in _differ(two)


def test_a_file_that_is_no_text_names_its_chat_too(two: Pair) -> None:
    """A damaged file that was put aside: an id in it is the chat's, the other bytes count."""
    for made in two:
        chat = made.chats[0]
        made.says({"type": "session_state", "session_id": chat})
        (made.data / "stars.yaml.damaged").write_bytes(b"\xff\x80\n- " + chat.encode())
    assert _differ(two) == ""
    (two[1].data / "stars.yaml.damaged").write_bytes(b"\xfe\x80\n- " + two[1].chats[0].encode())
    assert "stars.yaml.damaged: at letter" in _differ(two)
    (two[1].data / "stars.yaml.damaged").write_text(f"\\xff\\x80\n- {two[1].chats[0]}")
    assert "stars.yaml.damaged" in _differ(two)  # letters, not the bytes


def test_a_folder_named_by_the_first_letters_of_a_chat(two: Pair) -> None:
    for made in two:
        chat = made.chats[0]
        made.says({"type": "session_state", "session_id": chat})
        (made.data / f"worktrees/work-{chat[:8]}/scratch/{chat}").mkdir(parents=True)
    assert _differ(two) == ""


@pytest.mark.parametrize("file", ["config.yaml", "sessions/a/artifacts/b/table.json", "taken.txt"])
def test_other_files_count_by_their_letters(two: Pair, file: str) -> None:
    for made, text in zip(two, ('{"a": 1}', '{"a":  1}'), strict=True):
        (made.data / file).parent.mkdir(parents=True, exist_ok=True)
        (made.data / file).write_text(text)
    assert file in _differ(two)


# -- times and values ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("write", "same"),
    [
        (lambda made, _: _iso(made.began + 5), True),
        (lambda made, _: made.began + 5.25, True),
        (lambda made, other: _iso(made.began + 5).replace("+00:00", "" if other else "+00:00"),
         False),
        (lambda made, other: _iso(made.began + (-1e9 if other else 5)), False),
        (lambda made, other: made.began + (-1e8 if other else 5), False),
        # A person's own words are the same in every run, or they are another text.
        (lambda _, other: f"Meet me on {'2031-11-30' if other else '2026-03-04'} 10:00.", False),
        (lambda _, other: f"the number is {1800000000 if other else 1700000000}", False),
    ],
)  # fmt: skip
def test_a_time_is_one_of_the_run_and_written_alike(
    two: Pair, write: Callable[[Made, bool], object], same: bool
) -> None:
    for made, other in zip(two, (False, True), strict=True):
        made.says({"type": "news", "text": write(made, other)})
    assert (_differ(two) == "") is same


def test_a_time_ahead_counts_by_how_far(two: Pair) -> None:
    def ends(*after: float) -> str:
        for made, seconds in zip(two, after, strict=True):
            made.says({"type": "code", "expires_at": _iso(made.began + seconds)})
        return _differ(two)

    assert ends(600, 603) == ""
    assert "600 s ahead" in ends(600, 60)
    # A leave that was given for a while stands deeper in the message.
    for made, seconds in zip(two, (3600, 3603), strict=True):
        leave = {"enabled": True, "expires_at": _iso(made.began + seconds)}
        told = {"type": "setup_state", "phone_permissions": {"approval_switches": leave}}
        made.window(_asked(1.0, told))
    assert _differ(two) == ""
    two[1].window(_asked(1.0, {**told, "phone_permissions": {}}))
    assert "phone_permissions" in _differ(two)


@pytest.mark.parametrize(
    ("field", "values", "same"),
    [
        ("duration", (0.03, 1.5), True),
        ("duration", (0.03, 0), False),
        ("duration", (0.03, 30_000.0), False),
        ("free_bytes", (10, 11), True),
        ("free_bytes", (10, 0), False),
    ],
)
def test_what_is_measured_must_be_possible(
    two: Pair, field: str, values: tuple[float, float], same: bool
) -> None:
    for made, value in zip(two, values, strict=True):
        made.says({"type": "told", field: value})
    assert (_differ(two) == "") is same


def test_a_turn_is_not_longer_than_the_chat_had_for_it(two: Pair) -> None:
    for made, took in zip(two, (3.0, 60.0), strict=True):
        chat = {"session_id": made.chats[0]}
        made.says(
            {"type": "user_turn", **chat, "seq": 1, "ts": made.began + 1},
            {"type": "turn_complete", **chat, "seq": 2, "ts": made.began + 5, "duration": took},
        )
    assert "more than there were since the turn before" in _differ(two)


@pytest.mark.parametrize(
    ("change", "same"),
    [
        ({}, True),
        ({"display_code": "WXYZ-6789"}, False),
        ({"link": "tstdesk://pair?c=1&c=WXYZ6789"}, False),
        ({"qr_svg": ""}, False),
        ({"qr_svg": "<svg></svg>"}, False),
    ],
)
def test_a_code_is_the_same_wherever_it_stands(two: Pair, change: Message, same: bool) -> None:
    fields = "m1 0h7m1 0h2m-33 1h1"
    for made, code, more in zip(two, ("ABCD2345", "EFGH4567"), ("h1", "h3m1 0h2"), strict=True):
        told = {
            "type": "pairing_code",
            "code": code,
            "display_code": f"{code[:4]}-{code[4:]}",
            "link": f"tstdesk://pair?c=1&c={code}",
            "qr_svg": f'<svg><path d="M2 2.5{fields * 5}{more}"/></svg>',
        }
        made.says({**told, **(change if made is two[1] else {})})
    assert (_differ(two) == "") is same


def test_a_picture_counts_by_what_a_phone_reads_in_it(two: Pair) -> None:
    def shows(*codes: str, draw: Callable[[segno.QRCode], str] = segno.QRCode.svg_inline) -> str:
        for made, code, shown in zip(two, ("ABCD2345", "EFGH4567"), codes, strict=True):
            picture = segno.make(f"tstdesk://pair?p=3000&c={shown}")
            svg = (draw if made is two[1] else segno.QRCode.svg_inline)(picture)
            chat = {"type": "session_state", "session_id": made.chats[0]}
            made.says({"type": "pairing_code", "code": code, "qr_svg": svg}, chat)
            (made.data / "sessions" / made.chats[0]).mkdir(parents=True, exist_ok=True)
        return _differ(two)

    assert shows("ABCD2345", "EFGH4567") == ""
    assert shows("ABCD2345", "EFGH4567", draw=in_squares) == ""
    assert "is not the one it was before" in shows("ABCD2345", "EFGH4568")
    assert "what qr_svg says" in shows("ABCD2345", "")


def test_a_code_may_be_typed_with_its_dash(two: Pair) -> None:
    def types(*codes: str) -> str:
        for made, shown, typed in zip(two, ("ABCD2345", "EFGH4567"), codes, strict=True):
            told, asks = {"type": "pairing_code", "code": shown}, {"type": "hello", "code": typed}
            made.window([(0.0, "engine", told), (1.0, "window", asks)])
        return _differ(two)

    assert types("ABCD-2345", "EFGH-4567") == ""
    assert "is not the one it was before" in types("ABCD-2345", "EFGH-4568")


# -- messages that may swap ----------------------------------------------------------


def _chat(made: Made, seqs: Iterable[int]) -> list[Message]:
    kinds = ("user_turn", "cost_update", "assistant_delta", "turn_complete")
    chat = {"session_id": made.chats[0]}
    return [
        {"type": kind, **chat, "seq": seq, "ts": made.began + i}
        for i, (kind, seq) in enumerate(zip(kinds, seqs, strict=True))
    ]


def test_where_messages_may_swap_their_numbers_still_count(two: Pair) -> None:
    first = _chat(two[0], [1, 2, 3, 4])
    second = _chat(two[1], [1, 2, 3, 4])
    second[1], second[2] = {**second[2], "seq": 2}, {**second[1], "seq": 3}
    two[0].says(*first)
    two[1].says(*second)
    assert _differ(two, SWAP) == ""
    two[1].says(*({**message, "seq": 1} for message in second))
    assert "1-4" in _differ(two, SWAP)


def test_messages_of_one_kind_may_swap_by_what_stands_in_a_field(two: Pair) -> None:
    ready: Message = {"type": "worktree_state", "note": ""}
    opened: Message = {"type": "worktree_state", "note": "Working in a new worktree."}
    may_swap = {"worktree_state.note": "told by two at once"}
    two[0].says(ready, {"type": "tier_state"}, opened)
    two[1].says({"type": "tier_state"}, opened, ready)
    assert _differ(two, may_swap) == ""
    assert _differ(two, {"worktree_state": "told by two at once"}) != ""
    two[1].says({"type": "tier_state"}, opened)
    assert "worktree_state with note" in _differ(two, may_swap)


def test_where_messages_may_swap_the_rows_keep_their_order(two: Pair) -> None:
    def rows(made: Made, seconds: Iterable[int]) -> None:
        path = made.data / "audit.db"
        path.unlink(missing_ok=True)
        with closing(sqlite3.connect(path)) as base, base:
            base.execute("create table calls (id integer primary key, ts real)")
            base.executemany(
                "insert into calls values (?, ?)",
                [(i + 1, made.began + s) for i, s in enumerate(seconds)],
            )

    rows(two[0], [1, 2, 3])
    rows(two[1], [1, 2, 3])
    assert _differ(two, SWAP) == ""
    rows(two[1], [3, 2, 1])
    assert "not in the order of their time" in _differ(two, SWAP)


# -- what comes unasked --------------------------------------------------------------


def _pings(every: float, long: float, first: float) -> list[tuple[float, str, Message]]:
    rows: list[tuple[float, str, Message]] = [(0.0, "engine", {"type": "hello_ack"})]
    at = first
    while at < long:
        rows.append((at, "engine", {"type": "ping"}))
        at += every
    return [*rows, (long, "connection", {"closed": 1000})]


def test_how_often_pings_come_is_told_but_not_how_many(two: Pair) -> None:
    two[0].window(_pings(15, 70, 15))
    two[1].window(_pings(15, 70, 9))
    assert _differ(two) == ""
    # A window that reads late gets some of them at once.
    late = [(at if at < 40 else 62.0, who, message) for at, who, message in _pings(15, 70, 9)]
    two[1].window([*late[:-1], (70.0, "connection", {"closed": 1000})])
    assert _differ(two) == ""
    two[1].window(_pings(45, 70, 45))
    assert "the pings: one comes every 15.0 to 23.3 s in the first" in _differ(two)
    # In a short job nobody can say it.
    two[0].window(_pings(15, 14, 15))
    assert _differ(two) == ""


def _lists(made: Made, titles: Iterable[str], last: str) -> Rows:
    def told(title: str) -> Message:
        return {"type": "session_list", "sessions": [{"session_id": made.chats[0], "t": title}]}

    unasked = [(float(i), "engine", told(title)) for i, title in enumerate(titles)]
    return [*unasked, (50.0, "window", {"type": "list_sessions"}), (51.0, "engine", told(last))]


def test_a_window_that_was_not_told_of_a_change(two: Pair) -> None:
    two[0].window(_lists(two[0], ["", "Seeds", "Beds"], "Beds"))
    two[1].window(_lists(two[1], ["", "Beds"], "Beds"))
    assert _differ(two) == ""
    two[1].window(_lists(two[1], ["", "Seeds"], "Beds"))
    assert "did not say yet" in _differ(two)
    # A window that is there for a moment is sent a list or none.
    two[0].window(_lists(two[0], [], "Beds"))
    two[1].window(_lists(two[1], ["Beds"], "Beds"))
    assert _differ(two) == ""
    two[0].window(_lists(two[0], ["", "Seeds", "Beds"], "Beds"))
    two[1].window(_lists(two[1], ["Beds"] * 12, "Beds"))
    assert "came 3 times without a question in the first, 12 times" in _differ(two)


def test_settings_that_come_unasked_count_like_lists(two: Pair) -> None:
    def told(made: Made, *devices: int, pin: str = "/a") -> Message:
        seen = {"last_seen": _iso(made.began + len(devices))}
        return {"type": "setup_state", "devices": list(devices), "pin": pin, **seen}

    def story(made: Made, *pushed: Message, first: str = "/a") -> None:
        came: Rows = [(2.0 + i, "engine", message) for i, message in enumerate(pushed)]
        made.window([*_asked(1.0, told(made, pin=first)), *came, *_asked(90.0, told(made, 1, 2))])

    one, other = two
    # How many come, and what those in the middle hold, is up to the clock.
    story(one, told(one, 1), told(one, 1, 2))
    story(other, told(other, 1, 2))
    assert _differ(two) == ""
    # A window that still did not know something when all was over.
    story(other, told(other, 1))
    assert "the last setup_state" in _differ(two)
    # What it had asked for is compared where it stands.
    story(other, told(other, 1, 2), first="/b")
    assert "from the engine" in _differ(two)
    story(other, *[told(other, 1, 2)] * 12)
    assert "came 2 times without a question in the first, 12 times" in _differ(two)


def test_a_list_that_leaves_a_chat_at_work_is_told_and_not_judged(
    two: Pair, capsys: pytest.CaptureFixture[str]
) -> None:
    def told(made: Made, *, busy: bool) -> Rows:
        chat = {"session_id": made.chats[0], "t": "Beds"}
        pushed = {"type": "session_list", "sessions": [{**chat, "busy": busy}]}
        asked = {"type": "session_list", "sessions": [{**chat, "busy": False}]}
        ask = {"type": "list_sessions"}
        return [(1.0, "engine", pushed), (5.0, "window", ask), (6.0, "engine", asked)]

    two[0].window(told(two[0], busy=False))
    two[1].window(told(two[1], busy=True))
    runs = _as_job(two, "stop-in-an-answer")
    assert main(["compare", *runs]) == 0
    said = capsys.readouterr().out
    assert "same  stop-in-an-answer" in said
    assert "by chance  stop-in-an-answer: the last list that window 1 was sent" in said


def test_the_engines_own_look_at_the_models(two: Pair) -> None:
    def state(card: str | None) -> Message:
        return {"type": "setup_state", "models": [{"card": card, "detail": None, "slug": "m"}]}

    asked = [(1.0, "window", {"type": "test_model"}, ""), *_asked(2.0, state(None))]
    two[0].window([*asked, *_asked(40.0, state(None))])
    two[1].window([*asked, *_asked(40.0, state("no_pricing"))])
    two[0].calls([1.0])
    two[1].calls([1.0, 31.0])
    two[0].job(seconds=29.0)
    assert _differ(two) == ""
    # Asked by a window, or a long time without: that is no matter of the clock.
    two[1].calls([1.0, 1.5])
    assert "other calls to the model's server" in _differ(two)
    two[1].calls([1.0, 31.0])
    two[0].job(seconds=100.0)
    assert "the clock's look at the models" in _differ(two)


def test_output_in_two_pieces_is_the_same_output(two: Pair) -> None:
    def story(made: Made, *pieces: str) -> None:
        chat = {"session_id": made.chats[0]}
        output = {"type": "shell_output", "tool_call_id": "c", "stream": "stdout"}
        told = [
            {"type": "user_turn"},
            *({**output, "chunk": piece} for piece in pieces),
            {"type": "turn_complete"},
        ]
        numbered = [
            {**m, **chat, "seq": i + 1, "ts": made.began + i / 10} for i, m in enumerate(told)
        ]
        made.says(*numbered, {"type": "replay_done", **chat, "seq": len(numbered)})
        folder = made.data / "sessions" / made.chats[0]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "events.jsonl").write_text("".join(json.dumps(m) + "\n" for m in numbered))

    story(two[0], "one\ntwo\n")
    story(two[1], "one\n", "two\n")
    assert _differ(two) == ""
    story(two[1], "one\n", "too\n")
    assert "too" in _differ(two)


def _opens(made: Made, *replay: Message, live: Iterable[Message] = ()) -> None:
    """A window asks for the chat and gets this, and the rest while it looks on."""
    chat = {"session_id": made.chats[0]}
    done = {"type": "replay_done", **chat, "seq": 9}
    told = [{**m, **chat} for m in (*replay, done, *live)]
    asks = (0.0, "window", {"type": "attach", **chat, "from_seq": 1})
    made.window([asks, *((float(i), "engine", m) for i, m in enumerate(told, start=1))])


def test_a_chats_past_is_the_same_piece_by_piece_and_in_one(two: Pair) -> None:
    def past(made: Made) -> list[Message]:
        texts = [("assistant_reasoning", "Hm. "), ("assistant_delta", "One. ")]
        texts += [("assistant_delta", "Two."), ("assistant_delta", " Three.")]
        chat = {"session_id": made.chats[0], "response_id": "r"}
        return [
            {"type": kind, **chat, "seq": i, "ts": made.began + i, "delta": text}
            for i, (kind, text) in enumerate(texts, start=1)
        ]

    def in_one(made: Made, text: str) -> Message:
        first, second, *_ = past(made)
        events = [first, {**second, "seq": 4, "delta": text}]
        return {"type": "replay_events", "first_seq": 1, "seq": 4, "events": events}

    _opens(two[0], *past(two[0]))
    _opens(two[1], in_one(two[1], "One. Two. Three."))
    assert _differ(two) == ""
    _opens(two[1], in_one(two[1], "One. Two. Tree."))
    assert "Tree" in _differ(two)
    # What is said while the window looks on comes in the model's pieces.
    first = in_one(two[1], "One. Two. Three.")["events"][1]
    _opens(two[0], live=past(two[0])[1:])
    _opens(two[1], live=[first])
    assert "Two" in _differ(two)


# -- the verdict ---------------------------------------------------------------------


def _as_job(two: Pair, name: str) -> list[str]:
    folders = []
    for made in two:
        run = made.folder.parent / f"runs-{made.folder.name}"
        run.mkdir()
        made.folder.rename(run / name)
        made.folder, made.data = run / name, run / name / "after/data"
        folders.append(str(run))
    return folders


def test_a_slow_job_is_told_and_not_judged(two: Pair, capsys: pytest.CaptureFixture[str]) -> None:
    runs = _as_job(two, "stop-in-an-answer")
    for seconds, told in ((201.0, True), (199.0, False)):
        two[1].job(seconds=seconds)
        assert main(["compare", *runs]) == 0
        assert ("SLOWER  stop-in-an-answer: 100.0 s" in capsys.readouterr().out) is told
    two[0].job(seconds=0.5)
    two[1].job(seconds=2.4)
    main(["compare", *runs])
    assert "SLOWER" not in capsys.readouterr().out


def test_a_fault_that_only_the_clock_brings_out(
    two: Pair, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    marked = replace(every()["stop-in-an-answer"], by_chance=True)
    monkeypatch.setitem(_KINDS, marked.name, marked)
    runs = _as_job(two, marked.name)
    row = {"type": "tier_state", "plan": True}
    two[0].says({"type": "a"}, row)
    two[1].says({"type": "a"})
    two[1].job(good=False, why="a gap", known_fault="The switch is lost.")
    assert main(["compare", *runs]) == 0
    told = capsys.readouterr().out
    assert "by chance  stop-in-an-answer" in told
    assert "tier_state" in told
    # Another difference is not explained by it.
    two[1].says({"type": "b"})
    assert main(["compare", *runs]) == 1
    assert "DIFFERENT  stop-in-an-answer" in capsys.readouterr().out
