"""What a person wrote reaches the agent, whenever TST Desk dies (TD-5587).

A message that the chat shows was read by the agent, with its pictures, or the person
is told. Nothing of it comes twice.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_goes_on import (
    Moments,
    _asked,
    _chat,
    _daemon,
    _ended,
    _loopback,
    _moved,
    _of,
    moments,
    quiet,
    work,
)
from tests.test_server_wait import _call, _say, _until
from tstd.config import ModelConfig
from tstd.mock import Script
from tstd.protocol import QueuedMessages, SessionGoal, TurnAttachment, UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.session import QueuedUserMessage

__all__ = ["_loopback", "moments", "work"]  # the fixtures of that file

PICTURE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,cmVk"}}


def sees() -> ModelConfig:
    """As ``quiet``, with models that read pictures."""
    config = quiet()
    preset = config.presets["test"]
    config.presets["test"] = preset.model_copy(
        update={"brain": preset.brain.model_copy(update={"vision": True})}
    )
    return config


def _said(messages: list[ChatMessage], text: str) -> int:
    return sum(text in content_as_text(m.content) for m in messages if m.role == "user")


def _pictures(messages: list[ChatMessage]) -> int:
    return sum(
        part.get("type") == "image_url"
        for m in messages
        if isinstance(m.content, list)
        for part in m.content
    )


def _with_picture() -> QueuedUserMessage:
    return QueuedUserMessage(
        display="Which colour?",
        provider=[{"type": "text", "text": "Which colour?"}, dict(PICTURE)],
        typed="Which colour?",
        attachments=[TurnAttachment(name="red.png", size=3)],
    )


async def test_killed_at_every_write_a_picture_is_seen_or_waits_with_its_message(
    tmp_path: Path, work: Path, moments: Moments
) -> None:
    def model(messages: list[ChatMessage]) -> Script:
        return _say(f"I see {_pictures(messages)}.")

    async with _daemon(tmp_path / "d", model, config=sees()) as (daemon, _):
        session = await _asked(daemon, work, "Hello.")
        await _ended(session, 1)
        moments.begin()
        await session.add_user_message(_with_picture())
        await _ended(session, 2)
        moments.open = False
        sid = session.id
    found: dict[str, int] = {}
    wrong: list[str] = []
    for number, (what, copy) in enumerate(moments.taken):
        _moved(copy, work)
        async with _daemon(copy / "d", model, config=sees()) as (daemon, mock):
            await daemon._ensure_restored(sid)
            chat = _chat(daemon, sid)
            shown = [e for e in _of(chat, UserTurn) if e.content == "Which colour?"]
            held = list(chat.held_messages)
            if held:  # TD-5587: with its picture, for the person's Send
                told = _of(chat, QueuedMessages)[-1].messages
                assert [m.images_dropped for m in told] == [0] and not shown
                assert await chat.send_held(held[0].id)
            if not (held or shown):
                how = "never accepted"
            else:
                await _ended(chat, 2)
                shown = [e for e in _of(chat, UserTurn) if e.content == "Which colour?"]
                read = chat.conversation
                chips = [a.name for a in shown[0].attachments or []]
                whole = (_said(read, "Which colour?"), _pictures(read), len(shown), chips)
                how = "held" if held else "seen"
                if whole != (1, 1, 1, ["red.png"]):
                    how = f"bad {whole}"
                if mock.calls and _pictures(mock.calls[-1].messages) != 1:
                    how = "bad: the model did not get it"
            found[how] = found.get(how, 0) + 1
            if how.startswith("bad"):
                wrong.append(f"{number} before {what}: {how}")
    assert not wrong, "\n".join(wrong)
    assert found.get("held") and found.get("seen"), found


@pytest.mark.parametrize("wrote", ["words", "picture"])
async def test_killed_at_every_write_a_message_into_the_turn_is_read_once(
    tmp_path: Path, work: Path, moments: Moments, wrote: str
) -> None:
    def model(messages: list[ChatMessage]) -> Script:
        if not any(m.role == "tool" for m in messages):
            return _call("shell", command="while [ ! -e go ]; do sleep 0.05; done; rm go")
        heard = _said(messages, "colour?") if wrote == "picture" else _said(messages, "plum")
        return _say(f"Heard {heard}, seen {_pictures(messages)}.")

    message = _with_picture() if wrote == "picture" else QueuedUserMessage.plain("Also plum.")
    good = "Heard 1, seen 1." if wrote == "picture" else "Heard 1, seen 0."
    async with _daemon(tmp_path / "d", model, config=sees()) as (daemon, _):
        session = await _asked(daemon, work, "Do it.")
        await _until(lambda: any(e.type == "tool_call" for e in session.event_log.all_events))
        await session.add_user_message(message, steer=True)
        moments.begin()
        (work / "go").touch()
        await _ended(session, 1)
        moments.open = False
        sid, answer = session.id, content_as_text(session.conversation[-1].content)
    assert answer == good
    wrong: list[str] = []
    waited = 0
    for number, (what, copy) in enumerate(moments.taken):
        _moved(copy, work)
        (work / "go").touch()
        async with _daemon(copy / "d", model, config=sees()) as (daemon, _):
            await daemon._ensure_restored(sid)
            chat = _chat(daemon, sid)
            # TD-5587: one that still waited joins the turn that goes on.
            waited += any(isinstance(e, QueuedMessages) for e in chat.event_log.all_events)
            end = await _ended(chat, 1)
            shown = [e for e in _of(chat, UserTurn) if e.turn_id == message.id]
            points = [e.steer.turn_id for e in shown if e.steer is not None]
            first = next(e.turn_id for e in _of(chat, UserTurn) if e.steer is None)
            answer = content_as_text(chat.conversation[-1].content)
            held = chat.held_messages
            if end.failed or held or points != [first] or answer != good:
                wrong.append(f"{number} before {what}: {held} {points} {answer!r}")
    assert not wrong, "\n".join(wrong)
    assert 0 < waited < len(moments.taken)


async def test_killed_at_every_write_a_goal_is_set_or_its_message_waits(
    tmp_path: Path, work: Path, moments: Moments
) -> None:
    def model(messages: list[ChatMessage]) -> Script:
        return _say(f"Heard {_said(messages, 'Ship the thing')}.")

    async with _daemon(tmp_path / "d", model) as (daemon, _):
        session = await _asked(daemon, work, "Hello.")
        await _ended(session, 1)
        moments.begin()
        await session.add_user_message("/goal Ship the thing")
        await _ended(session, 2)
        moments.open = False
        sid = session.id
    wrong: list[str] = []
    set_there = 0
    for number, (what, copy) in enumerate(moments.taken):
        _moved(copy, work)
        async with _daemon(copy / "d", model) as (daemon, _):
            await daemon._ensure_restored(sid)
            chat = _chat(daemon, sid)
            if not [e for e in _of(chat, UserTurn) if e.content.startswith("/goal")]:
                assert chat.goal is None and len(chat.held_messages) <= 1
                continue
            await _ended(chat, 2)
            set_there += 1
            changes = [e.change for e in _of(chat, SessionGoal)]
            answer = content_as_text(chat.conversation[-1].content)
            if (chat.goal, changes, answer) != ("Ship the thing", ["set"], "Heard 1."):
                wrong.append(f"{number} before {what}: {chat.goal!r} {changes} {answer!r}")
    assert not wrong, "\n".join(wrong)
    assert set_there > 2


async def test_a_message_whose_conversation_was_not_saved_still_reaches_the_agent(
    tmp_path: Path, work: Path, moments: Moments
) -> None:
    """The disk refused that one file: the message is in the log alone."""

    def model(messages: list[ChatMessage]) -> Script:
        return _say(f"Heard {_said(messages, 'Also plum.')}.")

    async with _daemon(tmp_path / "d", model) as (daemon, _):
        session = await _asked(daemon, work, "Hello.")
        await _ended(session, 1)
        saved = tmp_path / "d" / "sessions" / session.id / "conversation.json"
        await _until(lambda: "Heard 0." in saved.read_text("utf-8"))
        before = saved.read_bytes()
        moments.begin()
        await session.add_user_message("Also plum.")
        await _ended(session, 2)
        moments.open = False
        sid = session.id
    logged = [
        copy
        for _, copy in moments.taken
        if "Also plum." in (copy / "d/sessions" / sid / "events.jsonl").read_text("utf-8")
    ]
    folder = logged[0] / "d" / "sessions" / sid
    (folder / "conversation.json").write_bytes(before)
    _moved(logged[0], work)
    async with _daemon(logged[0] / "d", model) as (daemon, _):
        chat = _chat(daemon, sid)
        await _ended(chat, 2)
        assert content_as_text(chat.conversation[-1].content) == "Heard 1."
