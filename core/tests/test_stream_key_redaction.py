"""TD-5568: a key written a few letters at a time never shows.

A reply's text, its thinking and a command's output reach the event log in
pieces, and each piece was scrubbed alone, so a key that came in pieces was
stored and sent as it is. A stream now holds the end of its text while it may
be the start of a key, and what it lets go reads as the scrub of the whole text.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Literal

import pytest

import tstd.logging as tstd_logging
from tstd.logging import (
    REDACTED,
    SECRET_PATTERNS,
    KeyStreams,
    redact_secrets,
    register_secret_value,
)
from tstd.protocol import (
    AssistantDelta,
    AssistantReasoning,
    AssistantRetract,
    DaemonEvent,
    ShellOutput,
    ToolResult,
    TurnComplete,
)
from tstd.session import SessionEventLog

KNOWN = "Zq7Rt2Lm9Xw4.Bv6Nc3Hk8Pd5"
LETTERS = "Zx9Kw3Qp7Lm2Vt8Rb5Nc"
SHAPES = {
    "OpenRouter key": "sk-or-v1-" + "0a1b2c3d" * 8,
    "GitHub token": "ghp_" + LETTERS + LETTERS[:16],
    "fine-grained GitHub token": "github_pat_" + LETTERS + "_" + LETTERS,
    "GitHub user token": "ghu_" + LETTERS + LETTERS[:16],
    "GitHub OAuth token": "gho_" + LETTERS + LETTERS[:16],
    "GitHub app token": "ghs_" + LETTERS + LETTERS[:16],
    "GitHub refresh token": "ghr_" + LETTERS + LETTERS[:16],
    "AWS key id": "AKIA" + "Q7RT2LM9XW4BV6NC",
    "Stripe key": "sk_live_" + LETTERS + "4h",
    "Slack token": "xoxb-" + LETTERS + "-" + LETTERS,
    "Slack app token": "xapp-1-" + LETTERS + "-" + LETTERS,
    "Google key": "AIza" + LETTERS + LETTERS[:15],
    "GitLab token": "glpat-" + LETTERS,
    "Hugging Face token": "hf_" + LETTERS + LETTERS[:14],
    "JWT": f"eyJ{LETTERS}.eyJ{LETTERS}.{LETTERS}",
    "a key the app knows": KNOWN,
}
AROUND = {
    "named": f'DB_PASSWORD = "{LETTERS}"',
    "named in JSON": f'{{"apiToken": "{LETTERS}", "size": 4}}',
    "exported": f"export AWS_SECRET_ACCESS_KEY={LETTERS}/{LETTERS}",
    "a flag": f"tool --api-key {LETTERS} --size 4",
    "a header": f"Authorization: Bearer {LETTERS}.{LETTERS}",
    "a link": f"postgres://admin:{LETTERS}@db.example.org/main",
}


@pytest.fixture(autouse=True)
def known_secret(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(tstd_logging, "_KNOWN_SECRETS", ())
    register_secret_value(KNOWN)
    yield


def _pieces(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _through(text: str, size: int) -> str:
    """All that a stream lets go of *text*, *size* letters at a time."""
    streams = KeyStreams()
    shown = "".join(streams.scrub("s", piece) for piece in _pieces(text, size))
    shown += streams.flush("s")
    streams.end("s")
    assert len(streams) == 0
    return shown


@pytest.mark.parametrize("size", [1, 2, 3, 4, 7, 12, 40])
@pytest.mark.parametrize("text", [*SHAPES.values(), *AROUND.values()], ids=[*SHAPES, *AROUND])
def test_a_key_in_pieces_reads_as_the_whole_text_does(text: str, size: int) -> None:
    for whole in (
        text,
        f"The key is {text} and it works.",
        f"- one\n- `{text}`\n\nNext, the tests.",
        f"{text}, {text}\n{text}",
    ):
        assert REDACTED in redact_secrets(whole)
        assert _through(whole, size) == redact_secrets(whole)


def test_every_token_shape_is_among_them() -> None:
    # A shape added to SECRET_PATTERNS needs its start in the streams too.
    texts = [*SHAPES.values(), *AROUND.values()]
    missed = [
        pattern.pattern
        for pattern in SECRET_PATTERNS
        if "BEGIN" not in pattern.pattern and not any(pattern.search(text) for text in texts)
    ]
    assert missed == []


@pytest.mark.parametrize("size", [1, 4, 9])
def test_text_without_a_key_comes_through_as_it_is(size: int) -> None:
    text = (
        "She asks for the keys, he thinks: glass, xerox, ghosts, eyes, HTTPS. "
        "max_tokens=4096, token count: 12, see https://example.org/a?b=c#d and "
        "git@example.org:a/b.git\n\n---\n- [ ] sk- is how one starts, hf_ another\n"
        "password: ${SECRET}\nkey = os.environ['API_KEY']\n-----\nThe end is as"
    )
    assert redact_secrets(text) == text
    assert _through(text, size) == text


def test_only_what_may_start_a_key_waits() -> None:
    streams = KeyStreams()
    assert streams.scrub("s", "The words") == "The words"  # "s" ends a word
    assert streams.scrub("s", " are") == " are"
    assert streams.scrub("s", " s") == " "  # "sk-..." may come
    assert streams.scrub("s", "o it is") == "so it is"
    assert streams.scrub("s", ". password: ") == ". password: "
    assert streams.scrub("s", "in ") == "in "
    assert streams.scrub("s", "https://example.org") == "https://"
    assert streams.scrub("s", "/a") == "example.org/a"
    assert streams.flush("s") == ""


def test_a_key_longer_than_a_stream_holds_stays_hidden() -> None:
    body = LETTERS * 2000  # 40,000 letters
    shown = _through(f"password={body} and more", 8)
    assert shown == redact_secrets(f"password={body} and more")
    assert LETTERS[:6] not in _through(f"sk-{body}/ and more", 8)


@pytest.mark.parametrize(
    ("text", "most"),
    [
        ("The token: " + "eba-hdbb-kkch-gdfb-" * 50 + "end.", 130),
        ("The token: " + "这是一个很长的句子、没有空格。" * 20, 14),
        ("password=" + "これは長い文章で空白がありません。" * 20, 16),
    ],
    ids=["words joined by dashes", "Chinese", "Japanese"],
)
def test_a_value_that_can_be_no_key_does_not_wait_for_its_end(text: str, most: int) -> None:
    """TD-5569: nothing of it showed until the next blank."""
    streams = KeyStreams()
    shown = ""
    for at, letter in enumerate(text, 1):
        shown += streams.scrub("s", letter)
        assert at - len(shown) <= most
    assert shown + streams.flush("s") == text


@pytest.mark.parametrize("words", [30, 100, 400])
def test_a_digit_late_in_a_long_value_still_hides_the_rest(words: int) -> None:
    """TD-5569: its name is still read before it, however much of it went out."""
    text = "The token: " + "eba-hdbb-" * words
    streams = KeyStreams()
    shown = "".join(streams.scrub("s", piece) for piece in _pieces(text + LETTERS + " end", 5))
    shown += streams.flush("s")
    assert len(text) - 5 <= len(shown) - len(f"{REDACTED} end") <= len(text)
    assert shown.endswith(f"{REDACTED} end")


PRIVATE_KEY = (
    f"-----BEGIN RSA PRIVATE KEY-----\n{LETTERS * 3}\n{LETTERS * 3}\n-----END RSA PRIVATE KEY-----"
)


@pytest.mark.parametrize("secret", [*SHAPES.values(), *AROUND.values()], ids=[*SHAPES, *AROUND])
def test_a_stop_anywhere_in_a_key_shows_no_more_than_its_start(secret: str) -> None:
    """TD-5569: what a command printed goes out while it waits, wherever it stopped."""
    text = f"The key is {secret} in the file."
    value = secret if secret in SHAPES.values() else LETTERS
    for stop in range(1, len(text)):
        streams = KeyStreams()
        shown = streams.scrub("s", text[:stop]) + streams.flush_quiet("s")
        for piece in _pieces(text[stop:], 3):
            shown += streams.scrub("s", piece) + streams.flush_quiet("s")
        shown += streams.flush("s")
        assert shown.endswith(" in the file.")
        assert value[:12] not in shown and value[-6:] not in shown


def test_a_stop_anywhere_in_a_private_key_shows_no_line_of_it() -> None:
    for stop in range(1, len(PRIVATE_KEY)):
        streams = KeyStreams()
        shown = streams.scrub("s", f"$ cat it\n{PRIVATE_KEY[:stop]}") + streams.flush_quiet("s")
        shown += streams.scrub("s", PRIVATE_KEY[stop:] + "\nready") + streams.flush("s")
        assert LETTERS[:4] not in shown
        assert shown.startswith("$ cat it\n") and shown.endswith("\nready")


def test_a_key_glued_to_another_stays_hidden_after_a_stop() -> None:
    google, jwt = SHAPES["Google key"], SHAPES["JWT"]
    for stop in range(1, len(google + jwt)):
        streams = KeyStreams()
        shown = streams.scrub("s", (google + jwt)[:stop]) + streams.flush_quiet("s")
        shown += streams.scrub("s", (google + jwt)[stop:]) + streams.flush("s")
        assert google[:12] not in shown and jwt[:12] not in shown and jwt[-12:] not in shown


@pytest.mark.parametrize(
    "text",
    [
        "open http://localhost:3000",
        "open https://my-box.example.org:8080",
        "open http://127.0.0.1:5173",
        "Paste the token for task",
        "Read disk-usage-report",
        "Password",
        "---",
    ],
)
def test_what_a_waiting_command_said_goes_out_whole(text: str) -> None:
    streams = KeyStreams()
    shown = "".join(streams.scrub("s", piece) for piece in _pieces(text, 3))
    assert shown != text or text == "Password"
    assert shown + streams.flush_quiet("s") == text
    assert streams.scrub("s", "\nready\n") + streams.flush("s") == "\nready\n"


def test_a_password_in_a_link_waits_for_the_rest() -> None:
    """Shown, it would be whole: "@" is all that tells it from a host and a port."""
    streams = KeyStreams()
    assert streams.scrub("s", "db postgres://admin:hunter2") == "db postgres://"
    assert streams.flush_quiet("s") == ""
    assert streams.scrub("s", "@db/main\n") == f"admin:{REDACTED}@db/main\n"


async def _logged(events: list[DaemonEvent]) -> list[DaemonEvent]:
    log = SessionEventLog()
    for event in events:
        await log.add(event)
    return log.events_from(0)


@pytest.mark.parametrize("secret", SHAPES.values(), ids=SHAPES)
async def test_no_event_of_a_reply_holds_a_key(secret: str) -> None:
    text = f"The key is {secret} in the file."
    log = SessionEventLog()
    for piece in _pieces(text, 4):
        await log.add(AssistantReasoning(seq=1, session_id="s", delta=piece, response_id="r"))
    for piece in _pieces(text, 4):
        await log.add(AssistantDelta(seq=1, session_id="s", delta=piece, response_id="r"))
    await log.end_reply("r")
    assert len(log._key_streams) == 0
    events = log.events_from(0)
    kinds = [event.type for event in events]
    assert kinds == sorted(kinds, reverse=True)  # all of the thinking before the answer
    for kind in (AssistantReasoning, AssistantDelta):
        shown = "".join(event.delta for event in events if isinstance(event, kind))
        assert shown == f"The key is {REDACTED} in the file."


async def test_no_event_of_a_command_holds_a_key() -> None:
    text = f"token={LETTERS}\nready"
    events = await _logged(
        [
            *(
                ShellOutput(seq=1, session_id="s", tool_call_id="t", stream="stdout", chunk=piece)
                for piece in _pieces(text, 4)
            ),
            ToolResult(seq=1, session_id="s", tool_call_id="t", status="success", output=""),
        ]
    )
    shown = "".join(event.chunk for event in events if isinstance(event, ShellOutput))
    assert shown == f"token={REDACTED}\nready"


async def test_the_last_word_of_a_reply_comes_with_its_end() -> None:
    log = SessionEventLog()
    await log.add(AssistantDelta(seq=1, session_id="s", delta="Yes, it is a", response_id="r"))
    await log.add(AssistantDelta(seq=1, session_id="s", delta=" s", response_id="r"))
    assert [e.delta for e in log.all_events if isinstance(e, AssistantDelta)][-1] == " "
    await log.end_reply("r")
    await log.end_reply("r")  # nothing left
    shown = [e.delta for e in log.all_events if isinstance(e, AssistantDelta)]
    assert "".join(shown) == "Yes, it is a s"
    assert len(shown) == 3


async def test_a_withdrawn_reply_and_a_turn_leave_nothing_behind() -> None:
    log = SessionEventLog()
    await log.add(AssistantDelta(seq=1, session_id="s", delta="a sk-or", response_id="r"))
    await log.add(AssistantRetract(seq=1, session_id="s", response_id="r", reason="stream_stalled"))
    assert len(log._key_streams) == 0
    await log.add(AssistantDelta(seq=1, session_id="s", delta="a sk-or", response_id="r2"))
    await log.add(TurnComplete(seq=1, session_id="s", tokens=0, cost=0, tier="brain", duration=0))
    assert len(log._key_streams) == 0
    shown = [e.delta for e in log.all_events if isinstance(e, AssistantDelta)]
    assert shown == ["a ", "a ", "sk-or"]


def _printed(log: SessionEventLog) -> list[str]:
    return [event.chunk for event in log.all_events if isinstance(event, ShellOutput)]


def _output(chunk: str, stream: Literal["stdout", "stderr"] = "stdout") -> ShellOutput:
    return ShellOutput(seq=1, session_id="s", tool_call_id="t", stream=stream, chunk=chunk)


async def test_a_command_that_waits_shows_all_it_said(monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-5569: "open http://" showed, and the rest of it once the command went on."""
    monkeypatch.setattr("tstd.session._QUIET_SECONDS", 0.05, raising=False)
    log = SessionEventLog()
    seen: list[DaemonEvent] = []

    async def window(event: DaemonEvent, _log: SessionEventLog) -> None:
        seen.append(event)

    log.subscribe(window)
    await log.add(_output("open http://localhost:3000"))
    await log.add(_output("a task", "stderr"))
    assert _printed(log) == ["open http://", "a ta"]
    await asyncio.sleep(0.4)
    assert _printed(log) == ["open http://", "a ta", "localhost:3000", "sk"]
    assert seen == log.all_events
    assert [event.seq for event in seen] == [1, 2, 3, 4]
    assert not log._quiet and not log._quiet_sends


async def test_a_line_that_goes_on_is_not_cut_and_a_reply_waits_for_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tstd.session._QUIET_SECONDS", 0.3, raising=False)
    log = SessionEventLog()
    await log.add(AssistantDelta(seq=1, session_id="s", delta="A task", response_id="r"))
    for piece in _pieces(LETTERS, 5):
        await log.add(_output(piece if piece != LETTERS[:5] else f"token={piece}"))
        await asyncio.sleep(0.1)
    assert _printed(log) == ["token="]
    await log.add(ToolResult(seq=1, session_id="s", tool_call_id="t", status="success", output=""))
    assert _printed(log) == ["token=", REDACTED]
    await asyncio.sleep(0.5)
    assert _printed(log) == ["token=", REDACTED]
    assert [e.delta for e in log.all_events if isinstance(e, AssistantDelta)] == ["A ta"]


async def test_a_held_up_engine_does_not_cut_a_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """What came while the loop stood still is read before the quiet counts."""
    monkeypatch.setattr("tstd.session._QUIET_SECONDS", 0.2, raising=False)
    log = SessionEventLog()
    await log.add(_output("open http://admin"))
    asyncio.get_running_loop().call_soon(time.sleep, 0.5)  # the whole engine waits
    await asyncio.sleep(0.05)
    assert _printed(log) == ["open http://"]
    await log.add(_output(":hunter2@db/main\n"))
    assert _printed(log) == ["open http://", f"admin:{REDACTED}@db/main\n"]
