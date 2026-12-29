"""The agent is told once which files the person put back, with their next message (TD-5585)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import eventually
from tests.test_artifacts import _open, _shutdown
from tests.test_grok_loop import FakeAcp
from tests.test_undo_daemon import CHANGES, _back, _daemon, _project, _runs, _turn_ids
from tstd.chat_history_rows import message_text, typed_text
from tstd.grok_loop import grok_loop
from tstd.kept_rules import said_by_user
from tstd.mock import Script
from tstd.protocol import AssistantDelta, FilesRestored, TurnComplete, UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.restored_note import RESTORED_NOTE_PREFIX, restored_note, with_restored_note
from tstd.session import QueuedUserMessage, Session

ROOT = "/work/project"


def _put_back(*names: str, seq: int = 5, **more: Any) -> FilesRestored:
    more = {"root": ROOT, **more}
    return FilesRestored(session_id="s", turn_id="t", restored=list(names), seq=seq, **more)


def _said(text: str, seq: int) -> UserTurn:
    return UserTurn(session_id="s", turn_id=text, content=text, seq=seq)


def _names(*events: Any) -> list[str]:
    """What the note says of files, without its first and last line."""
    return restored_note(list(events), ROOT).splitlines()[1:-1]


async def test_the_next_message_has_the_names_and_the_one_after_it_has_not(tmp_path: Path) -> None:
    project = _project(tmp_path)
    daemon = _daemon(tmp_path, provider := _runs(CHANGES))
    provider._steps.extend([Script(kind="stream", content="Done.")] * 3)
    sid = await _open(daemon, project)
    session = daemon.session_registry.get(sid)
    assert session is not None

    async def says(text: str) -> str:
        """The person's message as the model got it."""
        done = len([e for e in session.event_log.all_events if isinstance(e, TurnComplete)])
        await session.add_user_message(text)
        await eventually(
            lambda: (
                len([e for e in session.event_log.all_events if isinstance(e, TurnComplete)]) > done
            ),
            within=20,
        )
        [sent] = [
            said
            for m in provider.calls[-1].messages
            if m.role == "user" and (said := content_as_text(m.content)).startswith(text)
        ]
        return sent

    try:
        assert RESTORED_NOTE_PREFIX not in await says("Tidy up")
        done = await _back(daemon, sid, _turn_ids(daemon, sid)[0])
        assert (done["restored"], done["removed"]) == (["a.txt", "b.txt"], ["made/c.txt"])

        got = await says("And now the rest")
        head, note = got.split("\n\n" + RESTORED_NOTE_PREFIX)
        assert head.startswith("And now the rest")
        assert "Put back: a.txt, b.txt.\nDeleted: made/c.txt.\n" in note
        assert got.count(RESTORED_NOTE_PREFIX) == 1

        await says("Thank you")
        told = [
            content_as_text(m.content)
            for m in provider.calls[-1].messages
            if RESTORED_NOTE_PREFIX in content_as_text(m.content)
        ]
        assert told == [got], "told twice, or the message that has it was changed"

        # None of it is in the chat, nor among the person's words.
        shown = [
            e.content if isinstance(e, UserTurn) else e.delta
            for e in session.event_log.all_events
            if isinstance(e, UserTurn | AssistantDelta)
        ]
        assert "And now the rest" in shown and RESTORED_NOTE_PREFIX not in "".join(shown)
        assert "And now the rest" in said_by_user(session)
        assert not any("a.txt" in words for words in said_by_user(session))
    finally:
        await _shutdown(daemon, sid)


def test_the_note_is_none_of_the_persons_words() -> None:
    note = restored_note([_put_back("a.py")], ROOT)
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
    assert typed_text(with_restored_note("Go on", note)) == "Go on"
    for content in ([picture], [{"type": "text", "text": "Look"}, picture]):
        with_note = with_restored_note(content, note)
        assert typed_text(with_note) == typed_text(content)
        assert RESTORED_NOTE_PREFIX not in message_text(ChatMessage(role="user", content=with_note))
    assert with_restored_note("Go on", "") == "Go on"


def test_it_names_what_came_to_be_since_the_last_message() -> None:
    one, two = _put_back("a", "b", removed=["c"], seq=5), _put_back("a", "d", seq=7)
    assert restored_note([], ROOT) == restored_note([one, _said("hi", 6)], ROOT) == ""
    assert _names(_said("hi", 4), one) == ["Put back: a, b.", "Deleted: c."]
    assert _names(one, two) == ["Put back: a, b, d.", "Deleted: c."]
    assert _names(one, _said("hi", 6), two) == ["Put back: a, d."]
    # A restore that was undone before the message came to nothing.
    undone = _put_back("a", "b", "c", undoes=5, seq=6)
    assert restored_note([one, undone], ROOT) == ""
    assert _names(one, two, _put_back("a", "d", undoes=7, seq=8)) == _names(one)
    # Undone after the agent was told: that is news again.
    assert _names(one, _said("hi", 5), undone) == ["Put back: a, b, c."]
    assert restored_note([_put_back(left_alone=["a"])], ROOT) == ""


def test_it_says_where_and_how_many() -> None:
    many = _put_back(*(f"f{n}" for n in range(23)))
    [line] = _names(many)
    assert line.startswith("Put back: f0, f1,") and line.endswith("f19 and 3 more.")
    assert _names(_put_back("a\nb", root="/elsewhere")) == ['Put back: "/elsewhere/a\\nb".']
    assert _names(_put_back(git_state=["."])) == [
        "The branch, the commits and what is staged went back too, in: "
        "the project's own repository."
    ]


def test_a_message_that_a_hook_kept_from_the_agent_does_not_use_it_up() -> None:
    ended = {"session_id": "s", "tokens": 0, "cost": 0, "tier": "brain", "duration": 0, "seq": 7}
    blocked = TurnComplete.model_validate({**ended, "error_code": "hook_blocked"})
    assert _names(_put_back("a"), _said("no", 6), blocked) == ["Put back: a."]
    read = TurnComplete.model_validate(ended)
    assert restored_note([_put_back("a"), _said("yes", 6), read], ROOT) == ""


@pytest.mark.parametrize("first", ["Go on", "/compact"])
async def test_grok_gets_it_too_but_not_after_a_command(tmp_path: Path, first: str) -> None:
    session = Session(str(tmp_path))
    await session.set_state("running")
    await session.event_log.add(_put_back("a.py", root=str(tmp_path)))
    fake = FakeAcp()
    loop = asyncio.create_task(grok_loop(session, client=fake, binary=""))  # type: ignore[arg-type]
    for count, text in enumerate((first, "And then?"), 1):
        await session.add_user_message(QueuedUserMessage(display=text, provider=text))
        await eventually(lambda count=count: len(fake.prompts) == count)
    await session.cancel()
    await asyncio.wait_for(loop, timeout=2)
    told = ["Put back: a.py." in text for _, text in fake.prompts]
    assert told == ([False, True] if first.startswith("/") else [True, False])
    assert all(RESTORED_NOTE_PREFIX not in str(m.content) for m in session.conversation)
