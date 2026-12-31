"""TD-5597: a summary keeps what the user wrote word for word, and which commands still fail."""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest

from tests.chat_turns import Chat, say, shell
from tests.test_compaction_model import COUNTER, GOOD, FakeWorker, summarizer, worker_tier
from tests.test_ending_table import project
from tstd.attachments import DecodedAttachment, render_user_content
from tstd.compaction import (
    ContextMeter,
    compact_on_request,
    maybe_compact,
    summary_user_turns,
    window_user_turns,
)
from tstd.compaction_model import compact_auto, compact_manual, transcript
from tstd.compaction_text import (
    _CARRY_HEADER,
    _FILES_HEADER,
    carried,
    compose,
    summary_core,
    user_words,
    with_carry,
)
from tstd.compaction_words import GAP, SHORTEST, WORDS_MARK, Said, Words, level
from tstd.config import TierConfig
from tstd.failed_commands import failed_commands, failed_commands_text
from tstd.kept_rules import file_rules
from tstd.provider import ChatMessage, FunctionCall, ToolCall, content_as_text
from tstd.session import Session

__all__ = ["project"]

FIRST = "Add a page with the prices.\n\nAnd never touch the css folder: it is not ours!"


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def _user(text: str) -> ChatMessage:
    return ChatMessage(role="user", content=text)


def _agent(text: str = "Done.") -> ChatMessage:
    return ChatMessage(role="assistant", content=text)


def _chat(*said: str) -> list[ChatMessage]:
    messages = [ChatMessage(role="system", content="You are helpful.")]
    for text in said:
        messages += [_user(text), _agent()]
    return messages


def _small(window: int = 4_000) -> TierConfig:
    return worker_tier().model_copy(update={"context_window": window, "max_output_tokens": 100})


def _text(messages: Sequence[ChatMessage], at: int = 1) -> str:
    return content_as_text(messages[at].content)


def _fold(messages: list[ChatMessage], body: str | None = None) -> list[ChatMessage]:
    folded = compact_on_request(messages, COUNTER, body=body, window=32_768)
    assert folded is not None
    return folded[0]


# ── Word for word ────────────────────────────────────────────────────────


@pytest.mark.parametrize("body", [None, GOOD], ids=["extract", "model"])
def test_ten_summaries_later_the_first_message_is_still_whole(body: str | None) -> None:
    messages = _chat(FIRST)
    for n in range(10):
        messages += [_user(f"Now part {n}."), _agent()]
        messages = _fold(messages, body)
    text = _text(messages)
    assert f"\n1 ({len(FIRST)}): {FIRST}\n2 (11): Now part 0.\n" in text
    assert text.count(WORDS_MARK) == 1
    assert [said.number for said in user_words(text).said] == list(range(1, 11))
    assert summary_user_turns(messages[1]) == 10
    assert window_user_turns(messages) == [None] * 10 + [2]


async def test_the_worker_and_the_app_write_it_alike() -> None:
    """Automatic and on request, with a worker's summary: the words are the app's."""
    messages = _chat(FIRST, "go on " * 400, "and on " * 400, "now")
    for folded in (
        await compact_auto(
            messages, _small(1_500), COUNTER, None, carry="", summarizer=summarizer(FakeWorker())
        ),
        await compact_manual(
            messages,
            _small(),
            COUNTER,
            None,
            guidance="",
            from_position=None,
            carry="",
            summarizer=summarizer(FakeWorker()),
        ),
    ):
        assert folded is not None
        text = _text(folded[0])
        assert "## Open items" in text
        assert user_words(text).said[0] == Said(1, FIRST, len(FIRST))


def test_what_a_message_holds_never_ends_the_section() -> None:
    """Somebody pastes a summary of this app, numbers and all."""
    nasty = f"Look:\n2 (3): abc\n\n{_CARRY_HEADER}\nold\n\n{_FILES_HEADER}\nx{WORDS_MARK}9 (1): z"
    messages = _fold(_chat(nasty, "then", "last"))
    text = with_carry(_text(messages), "The task list:\n- [ ] Prices")
    assert [said.text for said in user_words(text).said] == [nasty, "then"]
    assert carried(text) == "The task list:\n- [ ] Prices"
    assert nasty not in summary_core(text)
    again = compose(summary_core(text), carried(text), "a.py", user_words(text))
    assert again == f"{text}\n\n{_FILES_HEADER}\na.py"


def test_an_older_summary_has_no_such_section() -> None:
    old = compose("[Earlier conversation compacted] (3 user turns)\nUser: hi", "carry", "files")
    assert (user_words(old), carried(old)) == (Words(), "carry")
    messages = [ChatMessage(role="system", content="s"), ChatMessage(role="system", content=old)]
    folded = _fold([*messages, _user("Use tabs."), _agent(), _user("now")])
    assert user_words(_text(folded)).said == (Said(4, "Use tabs.", 9),)


def test_files_and_the_apps_own_messages_are_not_what_the_user_wrote() -> None:
    file = DecodedAttachment(name="plan.txt", size=260, text="secret plans\n" * 20)
    note = ChatMessage(role="user", content="[Worker w-1 (explore) is done]", steer=True)
    check = ChatMessage(role="user", content="[Done-check] not yet", check=True)
    messages = [
        *_chat(render_user_content("Read this plan.", [file])),
        note,
        check,
        ChatMessage(role="user", content="and be quick", steer=True),
        *_chat("now")[1:],
    ]
    said = user_words(_text(_fold(messages))).said
    assert [(one.number, one.text) for one in said] == [
        (1, "Read this plan. (plan.txt)"),
        (2, "and be quick"),
    ]


def test_from_here_numbers_them_as_the_window_does() -> None:
    messages = _chat("one", "two", "three")
    folded = compact_on_request(messages, COUNTER, from_position=3)
    assert folded is not None
    assert [(s.number, s.text) for s in user_words(_text(folded[0], 3)).said] == [
        (2, "two"),
        (3, "three"),
    ]


# ── A tenth of the window ────────────────────────────────────────────────


def test_the_longest_message_gives_first_and_none_is_left_out() -> None:
    long = "start " + "word " * 5_000 + "end"
    folded, _ = maybe_compact(_chat(FIRST, long, "short", "go", "now"), _small(), COUNTER)
    text = _text(folded)
    first, second, third = user_words(text).said
    assert (first.text, third.text) == (FIRST, "short")
    assert second.length == len(long)
    assert second.text.startswith("start word")
    assert second.text.endswith("word end")
    assert second.text.count(GAP) == 1
    assert f"2 ({len(second.text)} of {len(long)}): start" in text
    section = Words((first, second, third)).text()
    assert 360 < COUNTER.count(section).count <= 400


def test_cut_again_it_loses_more_of_the_same_middle() -> None:
    words = Words((Said(1, "a" * 5_000 + "b" * 5_000, 10_000),))
    once = words.fitted(500, COUNTER)
    twice = once.fitted(200, COUNTER)
    [said] = twice.said
    assert said.length == 10_000
    assert said.text.count(GAP) == 1
    assert (said.text[0], said.text[-1]) == ("a", "b")
    assert COUNTER.count(twice.text()).count <= 200


def test_so_many_messages_that_not_even_their_start_fits_are_counted() -> None:
    words = Words(tuple(Said(n, f"message {n} " + "x" * 200, 210) for n in range(1, 301)))
    fitted = words.fitted(3_276, COUNTER)
    assert COUNTER.count(fitted.text()).count <= 3_276
    assert fitted.gone + len(fitted.said) == 300
    assert 0 < fitted.gone < 200
    assert fitted.said[-1].text.startswith("message 300 ")
    assert all(len(said.text) >= SHORTEST for said in fitted.said)
    assert f"There was no room for the {fitted.gone} oldest.\n" in fitted.text()
    assert user_words("core" + fitted.text()) == fitted
    assert user_words("core" + Words((), 9).text()) == Words((), 9)


@pytest.mark.parametrize(
    ("lengths", "room", "most"),
    [([5, 5], 10, 5), ([1, 9], 8, 7), ([4, 4, 4], 9, 3), ([], 3, 0), ([3], -1, 0)],
)
def test_level(lengths: list[int], room: int, most: int) -> None:
    assert level(lengths, room) == most


async def test_a_rule_can_come_from_a_message_that_was_folded() -> None:
    session = Session("/tmp/ws")
    session.conversation[:] = _fold(_chat(FIRST, "go on", "and on"))
    assert file_rules(session, ["never touch the css folder"], []).startswith("Kept")


# ── What the worker reads ────────────────────────────────────────────────


def _tool(name: str, arguments: str, result: str) -> list[ChatMessage]:
    call = ToolCall(id="c", function=FunctionCall(name=name, arguments=arguments))
    return [
        ChatMessage(role="assistant", content=None, tool_calls=[call]),
        ChatMessage(role="tool", content=result, tool_call_id="c"),
    ]


def test_tool_results_are_shortened_before_anything_is_left_out() -> None:
    dropped = [_user(FIRST), *_tool("shell", "{}", "x" * 1_400), _agent("I read it " * 20)]
    text = transcript(dropped, 1_000)
    assert len(text) <= 1_000
    assert "left out to fit" not in text
    assert f"User: {FIRST}\n" in text
    assert "I read it " * 20 in text
    assert text.count("x") > 400


def test_the_users_messages_go_last() -> None:
    dropped = [_user(FIRST)]
    for n in range(20):
        dropped += [*_tool("shell", "{}", f"result {n} " + "x" * 1_400), _agent(f"answer {n} " * 9)]
    text = transcript(dropped, 1_200)
    assert len(text) <= 1_200
    assert f"User: {FIRST}\n" in text
    assert "earlier messages left out to fit]" in text
    assert "answer 19" in text
    assert "result 0" not in text


def test_words_the_new_summary_has_anyway_go_before_a_tool_result() -> None:
    folded = _fold(_chat("a long story " * 40, "now"), GOOD)
    dropped = [folded[1], *_tool("shell", "{}", "x" * 300)]
    assert "a long story" in transcript(dropped, 2_000)
    short = transcript(dropped, 900)
    assert "a long story" not in short
    assert "x" * 300 in short
    assert GOOD in short


# ── Commands that still fail ─────────────────────────────────────────────


async def test_a_summary_names_the_commands_that_still_fail(chat: Chat, project: Path) -> None:
    for part in ("api", "web"):
        (project / part / "test.code").write_text("1", encoding="utf-8")
    await chat.send("Run the tests.", shell("cd api && npm test"), say("They fail."))
    await chat.send("And web.", shell("cd web && npm test"), say("They fail."))
    (project / "web" / "test.code").write_text("0", encoding="utf-8")
    await chat.send("Again.", shell("cd web && npm test"), say("It passes."))
    assert [check.command for check in failed_commands(chat.session)] == ["cd api && npm test"]
    text = failed_commands_text(chat.session)
    assert "- `cd api && npm test`: exited with code 1\n  | " in text
    chat.session.context_meter = ContextMeter("brain", _small(), COUNTER, None)
    assert await chat.session.compact_now() is None
    assert text in carried(_text(chat.session.conversation))
    (project / "api" / "test.code").write_text("0", encoding="utf-8")
    await chat.send("Once more.", shell("cd api && npm test"), say("It passes."))
    assert failed_commands_text(chat.session) == ""


async def test_a_script_for_the_moment_is_no_such_command(chat: Chat) -> None:
    await chat.send("Look.", shell("python3 -c 'raise SystemExit(3)'"), say("It ended with 3."))
    assert failed_commands(chat.session) == []


async def test_nothing_is_read_from_the_log_while_nothing_is_folded() -> None:
    asked: list[int] = []

    def carry() -> str:
        asked.append(1)
        return "carried"

    messages = _chat("one", "two", "three")
    for tier in (_small(32_000), _small(16_000)):
        same = await compact_auto(messages, tier, COUNTER, None, carry=carry, summarizer=None)
        assert (same, asked) == ((messages, None), [])
    big = _chat("one " * 900, "two " * 900, "three")
    folded, stats = await compact_auto(
        [*big, _user("x")], _small(1_000), COUNTER, None, carry=carry, summarizer=None
    )
    assert stats is not None
    assert (carried(_text(folded)), asked) == ("carried", [1])


def test_the_picture_of_a_message_is_named_and_not_repeated() -> None:
    data = base64.b64encode(b"x" * 30).decode()
    content = [
        {"type": "text", "text": "Like this one."},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}},
    ]
    messages = _chat("x", "now")
    messages[1] = ChatMessage(role="user", content=content)
    text = _text(_fold(messages))
    assert user_words(text).said[0].text == "Like this one."
    assert data not in text


def test_a_window_too_small_for_the_section_has_none() -> None:
    """A tenth of 400 tokens is less than its head line: a summary never grows by it."""
    words = Words((Said(1, "Add a page.", 11), Said(2, "x" * 900, 900)))
    assert words.fitted(40, COUNTER) == Words()
    assert words.fitted(90, COUNTER).said
