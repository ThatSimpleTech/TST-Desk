"""On-disk session transcript and conversation (honest revive)."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.platform_helpers import (
    OWNER_ONLY_MODE,
    assert_owner_only_mode,
    assert_owner_only_oct_suffix,
    skip_posix_file_modes,
)
from tstd.config import DEFAULT_LOG_MAX_EVENTS
from tstd.protocol import AssistantDelta, UserTurn, parse_daemon_event
from tstd.provider import ChatMessage, FunctionCall, ToolCall
from tstd.session_persist import SessionPersist, chat_message_from_dict, chat_message_to_dict


def _persist(tmp_path: Path) -> SessionPersist:
    return SessionPersist(tmp_path)


class TestSessionPersist:
    def test_missing_directory_is_none(self, tmp_path: Path) -> None:
        assert _persist(tmp_path).load("nope") is None

    def test_prepare_then_round_trip_events_and_conversation(self, tmp_path: Path) -> None:
        persist = _persist(tmp_path)
        persist.prepare("s1")
        persist.append_event(
            "s1",
            UserTurn(session_id="s1", turn_id="t1", content="Fix the tests", seq=1),
        )
        persist.append_event(
            "s1",
            AssistantDelta(session_id="s1", delta="Done.", seq=2),
        )
        persist.save_conversation(
            "s1",
            [
                ChatMessage(role="user", content="Fix the tests"),
                ChatMessage(role="assistant", content="Done."),
            ],
        )

        loaded = persist.load("s1")
        assert loaded is not None
        assert loaded.conversation is not None
        assert [m.role for m in loaded.conversation] == ["user", "assistant"]
        assert [m.content for m in loaded.conversation] == ["Fix the tests", "Done."]
        assert isinstance(loaded.events[0], UserTurn)
        assert loaded.events[0].content == "Fix the tests"
        assert isinstance(loaded.events[1], AssistantDelta)
        assert loaded.events[1].delta == "Done."

        events_path = persist.dir_for("s1") / "events.jsonl"
        convo_path = persist.dir_for("s1") / "conversation.json"
        assert_owner_only_oct_suffix(events_path)
        assert_owner_only_oct_suffix(convo_path)

    @pytest.mark.parametrize("mark", ["\u2028", "\u2029", "\u0085", "\x0b", "\x1e", "\r\n"])
    def test_a_text_with_an_odd_line_break_comes_back_whole(
        self, tmp_path: Path, mark: str
    ) -> None:
        # TD-5568: splitlines() cut the event at U+2028, U+2029 and U+0085,
        # which JSON leaves as they are, and the message was gone.
        persist = _persist(tmp_path)
        text = f"one{mark}two"
        persist.append_event("s1", UserTurn(session_id="s1", turn_id="t1", content=text, seq=1))
        persist.append_event("s1", AssistantDelta(session_id="s1", delta=text, seq=2))

        loaded = persist.load("s1")
        assert loaded is not None
        assert [type(event) for event in loaded.events] == [UserTurn, AssistantDelta]
        assert isinstance(loaded.events[0], UserTurn)
        assert isinstance(loaded.events[1], AssistantDelta)
        assert loaded.events[0].content == loaded.events[1].delta == text

    @skip_posix_file_modes
    def test_events_file_is_owner_only_from_the_first_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The transcript is 0600 at creation — no world-readable instant."""
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            pytest.skip("file modes are not meaningful when running as root")
        persist = _persist(tmp_path)
        persist.prepare("s1")  # dir exists before the permissive umask lands
        modes_at_first_write: list[int] = []
        real_write = os.write

        def spy_write(fd: int, data: bytes) -> int:
            if not modes_at_first_write:
                modes_at_first_write.append(os.fstat(fd).st_mode & 0o777)
            return real_write(fd, data)

        monkeypatch.setattr(os, "write", spy_write)
        old_umask = os.umask(0o000)  # plain open() would create 0o666 here
        try:
            persist.append_event(
                "s1",
                UserTurn(session_id="s1", turn_id="t1", content="secret", seq=1),
            )
            modes_at_first_write.clear()
            # Rotation rewrites through a temp file; it must be private too.
            capped = SessionPersist(tmp_path, log_max_events=2)
            capped.append_event("s1", AssistantDelta(session_id="s1", delta="d2", seq=2))
            capped.append_event("s1", AssistantDelta(session_id="s1", delta="d3", seq=3))
        finally:
            os.umask(old_umask)
        assert modes_at_first_write == [OWNER_ONLY_MODE]
        events_path = persist.dir_for("s1") / "events.jsonl"
        assert_owner_only_mode(events_path.stat().st_mode & 0o777)

    @skip_posix_file_modes
    def test_conversation_snapshot_is_owner_only_from_the_first_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The conversation.json temp file is 0600 in creation — same rule."""
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            pytest.skip("file modes are not meaningful when running as root")
        persist = _persist(tmp_path)
        persist.prepare("s1")
        modes_at_first_write: list[int] = []
        real_write = os.write

        def spy_write(fd: int, data: bytes) -> int:
            if not modes_at_first_write:
                modes_at_first_write.append(os.fstat(fd).st_mode & 0o777)
            return real_write(fd, data)

        monkeypatch.setattr(os, "write", spy_write)
        old_umask = os.umask(0o000)
        try:
            persist.save_conversation(
                "s1",
                [ChatMessage(role="user", content="hello")],
            )
        finally:
            os.umask(old_umask)
        assert modes_at_first_write == [OWNER_ONLY_MODE]
        convo_path = persist.dir_for("s1") / "conversation.json"
        assert_owner_only_mode(convo_path.stat().st_mode & 0o777)

    def test_prepare_writes_empty_conversation_not_missing(self, tmp_path: Path) -> None:
        persist = _persist(tmp_path)
        persist.prepare("s1")
        loaded = persist.load("s1")
        assert loaded is not None
        assert loaded.conversation == []
        assert loaded.events == []

    def test_malformed_event_lines_are_dropped(self, tmp_path: Path) -> None:
        persist = _persist(tmp_path)
        persist.prepare("s1")
        persist.append_event(
            "s1",
            UserTurn(session_id="s1", turn_id="t1", content="keep", seq=1),
        )
        events = persist.dir_for("s1") / "events.jsonl"
        events.write_text(
            events.read_text(encoding="utf-8") + "not-json\n" + '{"type":"unknown_event"}\n',
            encoding="utf-8",
        )
        loaded = persist.load("s1")
        assert loaded is not None
        assert len(loaded.events) == 1
        assert isinstance(loaded.events[0], UserTurn)

    def test_malformed_conversation_is_none_not_invented(self, tmp_path: Path) -> None:
        persist = _persist(tmp_path)
        persist.prepare("s1")
        (persist.dir_for("s1") / "conversation.json").write_text("{", encoding="utf-8")
        loaded = persist.load("s1")
        assert loaded is not None
        assert loaded.conversation is None

    def test_conversation_that_is_not_a_list_is_none(self, tmp_path: Path) -> None:
        persist = _persist(tmp_path)
        persist.prepare("s1")
        (persist.dir_for("s1") / "conversation.json").write_text(
            json.dumps({"role": "user"}), encoding="utf-8"
        )
        loaded = persist.load("s1")
        assert loaded is not None
        assert loaded.conversation is None

    def test_remove_deletes_the_directory(self, tmp_path: Path) -> None:
        persist = _persist(tmp_path)
        persist.prepare("s1")
        persist.remove("s1")
        assert persist.load("s1") is None
        persist.remove("already-gone")

    def test_a_write_after_the_deletion_makes_no_folder_again(self, tmp_path: Path) -> None:
        """TD-5574: a last line written late left a folder that nobody could see or delete."""
        persist = _persist(tmp_path)
        persist.prepare("s1")
        persist.remove("s1")
        persist.append_event("s1", UserTurn(session_id="s1", turn_id="t", content="hi", seq=9))
        persist.save_conversation("s1", [ChatMessage(role="user", content="hi")])
        persist.append_accepted("s1", "00000000-0000-4000-8000-000000000000")
        persist.save_queue("s1", [])
        with pytest.raises(OSError):  # the sender is told it was not saved
            persist.save_queue("s1", [{"id": "q"}])
        persist.save_loaded_tools("s1", ["a"])
        assert not persist.dir_for("s1").exists()
        persist.prepare("s1")  # made on purpose, it is a chat again
        persist.append_event("s1", UserTurn(session_id="s1", turn_id="t", content="hi", seq=1))
        loaded = persist.load("s1")
        assert loaded is not None and len(loaded.events) == 1

    def test_tool_message_round_trip(self, tmp_path: Path) -> None:
        persist = _persist(tmp_path)
        persist.prepare("s1")
        persist.save_conversation(
            "s1",
            [
                ChatMessage(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            function=FunctionCall(name="fs_read", arguments='{"path":"a"}'),
                        )
                    ],
                ),
                ChatMessage(role="tool", content="hello", tool_call_id="c1"),
            ],
        )
        loaded = persist.load("s1")
        assert loaded is not None
        assert loaded.conversation is not None
        assert loaded.conversation[0].tool_calls is not None
        assert loaded.conversation[0].tool_calls[0].function is not None
        assert loaded.conversation[0].tool_calls[0].function.name == "fs_read"
        assert loaded.conversation[1].tool_call_id == "c1"


class TestChatMessageCodec:
    def test_unknown_role_is_a_load_error(self) -> None:
        with pytest.raises(ValueError, match="role"):
            chat_message_from_dict({"role": "narrator", "content": "nope"})

    def test_to_dict_then_from_dict(self) -> None:
        msg = ChatMessage(role="user", content="hi")
        assert chat_message_from_dict(chat_message_to_dict(msg)).content == "hi"

    @pytest.mark.parametrize(
        "part",
        [
            "just a string",
            {"text": "no type"},
            {"type": "text"},
            {"type": "text", "text": 3},
            {"type": "image_url"},
            {"type": "image_url", "image_url": "data:image/png;base64,AA=="},
            {"type": "image_url", "image_url": {"detail": "low"}},
            {"type": "image_url", "image_url": {"url": None}},
        ],
    )
    def test_a_bad_content_part_is_a_load_error(self, part: object) -> None:
        with pytest.raises(ValueError, match="content"):
            chat_message_from_dict({"role": "user", "content": [part]})

    def test_image_url_keeps_its_other_keys(self) -> None:
        image = {"url": "data:image/png;base64,AA==", "detail": "low"}
        part = {"type": "image_url", "image_url": image}
        msg = chat_message_from_dict({"role": "user", "content": [part]})
        assert msg.content == [part]

    def test_reasoning_details_round_trip(self) -> None:
        details = [{"type": "reasoning.text", "text": "plan", "index": 0}]
        msg = ChatMessage(role="assistant", content=None, reasoning_details=details)
        back = chat_message_from_dict(chat_message_to_dict(msg))
        assert back.reasoning_details == details

    def test_reasoning_details_must_be_objects(self) -> None:
        with pytest.raises(ValueError, match="reasoning_details"):
            chat_message_from_dict({"role": "assistant", "reasoning_details": ["nope"]})


class TestSessionLogWindow:
    def test_zero_or_missing_cap_is_the_default(self, tmp_path: Path) -> None:
        assert SessionPersist(tmp_path, log_max_events=0)._log_max_events == DEFAULT_LOG_MAX_EVENTS
        assert SessionPersist(tmp_path)._log_max_events == DEFAULT_LOG_MAX_EVENTS

    def test_window_keeps_the_newest_events_and_rewrites_atomically(self, tmp_path: Path) -> None:
        persist = SessionPersist(tmp_path, log_max_events=3)
        persist.prepare("s1")
        result = persist.append_event(
            "s1",
            AssistantDelta(session_id="s1", delta="e1", seq=1),
        )
        for seq in range(2, 11):
            result = persist.append_event(
                "s1",
                AssistantDelta(session_id="s1", delta=f"e{seq}", seq=seq),
            )
        assert result.trimmed
        assert result.earliest_seq == 8
        loaded = persist.load("s1")
        assert loaded is not None
        assert [e.seq for e in loaded.events] == [8, 9, 10]
        assert [e.delta for e in loaded.events if isinstance(e, AssistantDelta)] == [
            "e8",
            "e9",
            "e10",
        ]
        events_path = persist.dir_for("s1") / "events.jsonl"
        assert_owner_only_oct_suffix(events_path)
        assert events_path.read_text(encoding="utf-8").count("\n") == 3

    def test_load_windows_an_already_oversized_file(self, tmp_path: Path) -> None:
        writer = SessionPersist(tmp_path, log_max_events=100)
        writer.prepare("s1")
        for seq in range(1, 11):
            writer.append_event(
                "s1",
                AssistantDelta(session_id="s1", delta=f"e{seq}", seq=seq),
            )
        reader = SessionPersist(tmp_path, log_max_events=3)
        loaded = reader.load("s1")
        assert loaded is not None
        assert [e.seq for e in loaded.events] == [8, 9, 10]
        events_path = reader.dir_for("s1") / "events.jsonl"
        assert events_path.read_text(encoding="utf-8").count("\n") == 3

    def test_append_rewrites_jsonl_into_seq_order(self, tmp_path: Path) -> None:
        """Overlapping appends can land seq 2 before seq 1; the file must not."""
        persist = _persist(tmp_path)
        persist.prepare("s1")
        persist.append_event(
            "s1",
            AssistantDelta(session_id="s1", delta="second", seq=2),
        )
        persist.append_event(
            "s1",
            AssistantDelta(session_id="s1", delta="first", seq=1),
        )
        events_path = persist.dir_for("s1") / "events.jsonl"
        seqs = [
            int(json.loads(line)["seq"])
            for line in events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert seqs == [1, 2]


class TestParseUserTurn:
    def test_user_turn_is_a_known_daemon_event(self) -> None:
        raw = UserTurn(session_id="s1", turn_id="t1", content="hello", seq=4).model_dump_json()
        parsed = parse_daemon_event(raw)
        assert isinstance(parsed, UserTurn)
        assert parsed.content == "hello"


def _slow_replace(monkeypatch: pytest.MonkeyPatch, delay: float = 0.02) -> None:
    """Hold every rename open long enough for a second writer to overlap it."""
    real_replace = os.replace

    def slow(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        time.sleep(delay)
        real_replace(src, dst)

    monkeypatch.setattr("tstd.session_persist.os.replace", slow)


def _run_together(*jobs: Any) -> None:
    """Start every job at the same instant on its own thread and wait for all."""
    barrier = threading.Barrier(len(jobs))
    errors: list[BaseException] = []

    def run(job: Any) -> None:
        barrier.wait()
        try:
            job()
        except BaseException as e:  # surfaced on the test thread below
            errors.append(e)

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    # A writer stuck on the lock is a failure, not a quiet pass.
    assert not [thread for thread in threads if thread.is_alive()]
    assert not errors


def test_concurrent_snapshots_do_not_collide(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TD-5016: two snapshot writers for one session both land whole.

    A shared temp name let the second rename find the file already moved.
    """
    persist = _persist(tmp_path)
    persist.prepare("s1")
    first = [ChatMessage(role="user", content="from the loop")]
    second = [
        ChatMessage(role="user", content="from the loop"),
        ChatMessage(role="assistant", content="from a fork"),
    ]
    _slow_replace(monkeypatch)

    def save(messages: list[ChatMessage]) -> None:
        for _ in range(5):
            persist.save_conversation("s1", messages)

    with caplog.at_level(logging.WARNING, logger="tstd.session_persist"):
        _run_together(lambda: save(first), lambda: save(second))

    failures = [r for r in caplog.records if r.getMessage() == "failed to write session snapshot"]
    assert not failures
    convo_path = persist.dir_for("s1") / "conversation.json"
    raw = json.loads(convo_path.read_text(encoding="utf-8"))
    assert raw in [[chat_message_to_dict(m) for m in snapshot] for snapshot in (first, second)]
    assert list(persist.dir_for("s1").glob(".conversation.json.*.tmp")) == []


def test_concurrent_event_rewrites_do_not_collide(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rotation uses its own temp name too, so two rewrites cannot drop one."""
    persist = _persist(tmp_path)
    persist.prepare("s1")
    events_path = persist.dir_for("s1") / "events.jsonl"
    kept = [AssistantDelta(session_id="s1", delta=f"e{seq}", seq=seq) for seq in (1, 2)]
    _slow_replace(monkeypatch)

    def rewrite() -> None:
        for _ in range(5):
            SessionPersist._rewrite_events(events_path, list(kept))

    with caplog.at_level(logging.WARNING, logger="tstd.session_persist"):
        _run_together(rewrite, rewrite)

    failures = [r for r in caplog.records if r.getMessage() == "failed to rotate session events"]
    assert not failures
    loaded = persist.load("s1")
    assert loaded is not None
    assert [e.seq for e in loaded.events] == [1, 2]
    assert list(persist.dir_for("s1").glob(".events.jsonl.*.tmp")) == []


def test_multimodal_row_round_trips(tmp_path: Path) -> None:
    """TD-5017: a turn with a picture loads again instead of tombstoning.

    The save path writes list content as-is (attachments and screenshots);
    the loader used to accept only strings.
    """
    persist = _persist(tmp_path)
    persist.prepare("s1")
    picture = "data:image/png;base64,iVBORw0KGgo="
    messages = [
        ChatMessage(
            role="user",
            content=[
                {"type": "text", "text": "What is in this picture?"},
                {"type": "image_url", "image_url": {"url": picture}},
            ],
        ),
        ChatMessage(
            role="assistant",
            content=None,
            tool_calls=[
                ToolCall(id="c1", function=FunctionCall(name="desktop_screenshot", arguments="{}"))
            ],
        ),
        ChatMessage(
            role="tool",
            content=[
                {"type": "text", "text": "screenshot taken"},
                {"type": "image_url", "image_url": {"url": picture}},
            ],
            tool_call_id="c1",
        ),
        ChatMessage(role="assistant", content="A single pixel."),
    ]
    persist.save_conversation("s1", messages)

    loaded = persist.load("s1")
    assert loaded is not None
    assert loaded.conversation == messages


def test_unknown_part_type_is_still_malformed(tmp_path: Path) -> None:
    """Only text and image_url parts load; anything else is still refused."""
    persist = _persist(tmp_path)
    persist.prepare("s1")
    (persist.dir_for("s1") / "conversation.json").write_text(
        json.dumps(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "listen"},
                        {"type": "audio", "audio": {"data": "AA=="}},
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded = persist.load("s1")
    assert loaded is not None
    assert loaded.conversation is None
