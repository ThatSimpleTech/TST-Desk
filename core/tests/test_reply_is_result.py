"""The reply is the result (TD-5607): whole jobs, and every place where a reply is read.

The agent answers the app's questions about a step and about the goal inside its replies.
The person never reads such an answer, in the chat, in a chat opened again, in its older
messages, in the search or in what a job sends. The loop reads them as before.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import loopback_serve
from tests.test_dispatch import make_config
from tests.test_goal_end import _done, _kinds, _run, _shell, _until, _write
from tests.test_goes_on import Moments, _asked, _chat, _daemon, _ended, _moved, moments, work
from tests.test_todo_loop import _brain, _list, _say
from tstd import reply_sides
from tstd.chat_history import turn_owners
from tstd.chat_history_rows import newest_rows
from tstd.conversation_rebuild import rebuilt
from tstd.earlier_messages import add_events
from tstd.held_asks import HELD_CODE
from tstd.mock import Script
from tstd.protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    AssistantRetract,
    DaemonEvent,
    GoalCheck,
    HookRun,
    QuestionAnswer,
    QuestionAnswered,
    SteerPoint,
    StopCheck,
    StopCheckItem,
    TodoLoop,
    ToolCall,
    ToolResult,
    TurnComplete,
    UserTurn,
)
from tstd.provider import ChatMessage, content_as_text, shown_text
from tstd.quiet_reply import Pieces, QuietReply
from tstd.scheduler.email_delivery import final_assistant_text
from tstd.session import Session
from tstd.session_index import SessionIndex
from tstd.session_persist import SessionPersist
from tstd.turn_report import CORRECTED

__all__ = ["moments", "work"]

REPORT = "The page is ready: page.html. It has a red title and a footer."
NEW = "The page is ready, but the footer has no phone number yet."
WORDS = "Everything asked for is there: I compared the title and the footer."
MET = f"{WORDS}\n\nGoal: met"
AGAIN = f"New reply:\n{NEW}\n\nGoal: met"
#: What a person never reads, in any of the languages here.
NEVER = ("goal:", "objetivo:", "ziel:", "new reply", "nueva respuesta", "neue antwort")

JOB = [
    *[
        _list(("Red title", "in_progress"), ("Footer", "pending")),
        _write(),
        _shell("test -f page.html"),
    ],
    _list(("Red title", "done"), ("Footer", "done")),
]


def _chat_text(events: Sequence[DaemonEvent]) -> str:
    """What the chat shows of the replies, with the line above a corrected one."""
    gone = {e.response_id for e in events if isinstance(e, AssistantRetract)}
    said: list[str] = []
    last: str | None = None
    for event in events:
        if isinstance(event, AssistantModel) and event.corrects:
            said.append(CORRECTED)
        elif isinstance(event, AssistantModel) and event.continues:
            last = event.response_id
        if not isinstance(event, AssistantDelta) or event.response_id in gone:
            continue
        if not said or event.response_id != last or said[-1] == CORRECTED:
            said.append("")
        said[-1] += event.delta
        last = event.response_id
    return "\n\n".join(said)


def _rows(conversation: Sequence[ChatMessage]) -> str:
    rows, _ = newest_rows(conversation, turn_owners(conversation), 99)
    said = [(CORRECTED, r.text) if r.corrects else (r.text,) for r in rows if r.role == "assistant"]
    return "\n\n".join(text for row in said for text in row if text)


def _saved(folder: Path, session: Session) -> SessionPersist:
    """What is on the disk of *session*."""
    disk = SessionPersist(folder)
    for event in session.event_log.all_events:
        disk.append_event(session.id, event)
    disk.save_conversation(session.id, session.conversation)
    return disk


def _places(folder: Path, session: Session) -> dict[str, str]:
    """All that a person can read of the replies, by the place."""
    events = session.event_log.all_events
    loaded = _saved(folder / "disk", session).load(session.id)
    assert loaded is not None and loaded.conversation is not None
    earlier = add_events(None, events).rows
    index = SessionIndex(folder)
    index.catch_up(session.id, events)
    index.flush()
    words = ("goal", "objetivo", "ziel", "met", "cumplido", "erreicht", "compared")
    found = [hit.snippet for word in words for hit in index.search(word, per_session=9)]
    index.close()
    return {
        "chat": _chat_text(events),
        "opened again": _chat_text(loaded.events),
        "older rows": _rows(session.conversation),
        "older rows from the disk": _rows(loaded.conversation),
        "rows of a shortened log": "\n\n".join(r.said for r in earlier if r.text is None),
        "a lost conversation": _rows(rebuilt(events, None).messages),
        "search": "\n".join(found),
        "sent": final_assistant_text(events),
    }


def _thought(session: Session) -> str:
    """What the agent wrote for the app, as the thinking part has it."""
    log = session.event_log.all_events
    return "".join(e.delta for e in log if isinstance(e, AssistantReasoning) and e.for_app)


def _cut(text: str) -> Script:
    return Script(kind="stream", content=text, finish_reason="length")


def _thinks(text: str) -> Script:
    return Script(kind="stream", content=text, reasoning="Let me weigh it against the request.")


# ── whole jobs, in every place ───────────────────────────────────────────

#: Name, the replies after the work, what the chat shows, what is sent, a word of the answer.
JOBS: list[tuple[str, list[Script], str, str, str]] = [
    ("one report", [_say(REPORT), *[_say(MET)] * 3], REPORT, REPORT, "Goal: met"),
    ("with thinking", [_say(REPORT), *[_thinks(MET)] * 3], REPORT, REPORT, "Goal: met"),
    (
        "the line at the report's end",
        [_say(REPORT), *[_say(f"{REPORT}\n\nGoal: met")] * 3],
        *(REPORT, REPORT, "Goal: met"),
    ),
    (
        "a corrected report",
        [_say(REPORT), _say(AGAIN), *[_say("Goal: met")] * 3],
        *(f"{REPORT}\n\n{CORRECTED}\n\n{NEW}", NEW, "New reply:"),
    ),
    (
        "cut inside the line and gone on",
        [_say(REPORT), _cut(f"{WORDS}\n\nGoal: m"), _say("et"), *[_say("Goal: met")] * 3],
        *(REPORT, REPORT, "Goal: m"),
    ),
    (
        "a report cut in two",
        [_cut(REPORT[:30]), _say(REPORT[30:]), *[_say(MET)] * 3],
        *(REPORT, REPORT, "Goal: met"),
    ),
    (
        "Spanish",
        [_say("La página está lista: page.html."), *[_say("Todo está.\n\nObjetivo: cumplido")] * 3],
        *("La página está lista: page.html.", "La página está lista: page.html.", "Objetivo:"),
    ),
    (
        "German, corrected",
        [
            _say("Die Seite ist fertig: page.html."),
            _say("Neue Antwort:\nDie Seite ist fertig, aber die Fußzeile fehlt.\n\nZiel: erreicht"),
            *[_say("Goal: met")] * 3,
        ],
        f"Die Seite ist fertig: page.html.\n\n{CORRECTED}\n\n"
        "Die Seite ist fertig, aber die Fußzeile fehlt.",
        *("Die Seite ist fertig, aber die Fußzeile fehlt.", "Ziel: erreicht"),
    ),
]


@pytest.mark.parametrize(
    ("replies", "chat", "sent", "answer"),
    [job[1:] for job in JOBS],
    ids=[job[0] for job in JOBS],
)
async def test_no_place_shows_the_answer_to_the_app(
    tmp_path: Path, replies: list[Script], chat: str, sent: str, answer: str
) -> None:
    project = tmp_path / "ws"
    project.mkdir()
    session, _ = await _run(project, [*JOB, *replies], "Make the page with a footer.")
    ended = await _done(session)
    assert not ended.failed and ended.needs == []
    places = _places(tmp_path, session)
    for place, text in places.items():
        assert not [word for word in NEVER if word in text.lower()], place
        assert WORDS not in text, place
    assert places["chat"] == places["opened again"] == chat
    # The newest rows hold a repeated answer too when it stands in the conversation: unseen.
    for place in ("older rows", "older rows from the disk", "a lost conversation"):
        assert places[place].split() == chat.split(), place
    assert (
        places["rows of a shortened log"].split() == (sent if CORRECTED in chat else chat).split()
    )
    assert places["search"] == ""
    assert places["sent"] == sent
    # It is not lost: the thinking part has it, and the agent's own words are whole.
    assert answer in _thought(session)


async def test_a_job_that_needs_the_person_says_so_in_its_own_words(tmp_path: Path) -> None:
    """The words of the line stand in the card; the reply above them is as it was."""
    needs = "I need the login of the shop.\n\nGoal: needs the user, the login of the shop"
    session, _ = await _run(tmp_path, [*JOB, _say(REPORT), *[_say(needs)] * 3])
    ended = await _done(session)
    assert ended.outcome == "needs_you"
    chat = _chat_text(session.event_log.all_events)
    assert "Goal:" not in chat and "I need the login of the shop." in chat


async def test_what_they_need_to_decide_stands_above_the_question(tmp_path: Path) -> None:
    """The app takes nothing of it out, though it tells of a check (TD-5612)."""
    why = "I checked the address: two shops use it, and the notes name neither."
    needs = f"{why}\n\nGoal: needs the user, which of the two shops is yours?"
    session, _ = await _run(tmp_path, [*JOB, _say(REPORT), *[_say(needs)] * 3])
    assert (await _done(session)).outcome == "needs_you"
    chat = _chat_text(session.event_log.all_events)
    assert chat.startswith(f"{REPORT}\n\n{why}") and "Goal:" not in chat


# ── the loop decides as before ───────────────────────────────────────────


class _Plain(QuietReply):
    """What an engine without the sorting does: every word goes to the chat."""

    def feed(self, text: str) -> Pieces:
        return [("say", text)]

    def close(self, *, calls: bool = False, cut: bool = False, repeat: bool = False) -> Pieces:
        return []

    def going_on(self) -> QuietReply:
        return _Plain(self.asked)


def _decided(session: Session, mock: Any) -> list[object]:
    """What the loop asked, read and told the model."""
    seen: list[object] = []
    for event in session.event_log.all_events:
        if isinstance(event, TodoLoop):
            seen.append((event.kind, event.round, event.open_items, event.asks_goal))
        elif isinstance(event, GoalCheck):
            seen.append((event.scope, event.answer, event.reason, event.item, event.kept))
        elif isinstance(event, AssistantRetract):
            seen.append(event.reason)
        elif isinstance(event, TurnComplete):
            seen.append((event.outcome, [(n.kind, n.text) for n in event.needs]))
    asked = [[(m.role, content_as_text(m.content)) for m in r.messages[1:]] for r in _brain(mock)]
    return [*seen, len(asked), json.dumps(asked[-1]).replace(session.workspace_path, "")]


#: Replies to the questions about a step as well: marked for the goal gate.
STEPS = [
    _list(("Red title", "in_progress"), ("Footer", "pending")),
    *[
        _write(),
        _shell("test -f page.html"),
        _list(("Red title", "done"), ("Footer", "in_progress")),
    ],
    *[_say("Not closer: the title is blue."), _write(), _list(("Red title", "done"))],
    *[_say("Yes: the title is red now."), _list(("Red title", "done"), ("Footer", "done"))],
    *[_say("Yes: it stands in the page.\n\nThe footer has your address."), _say(REPORT)],
]


@pytest.mark.goal_gate
@pytest.mark.parametrize(
    "script",
    [*[[*JOB, *job[1]] for job in JOBS], [*STEPS, *[_say(MET)] * 4], [*STEPS, *[_say(AGAIN)] * 4]],
    ids=[*[job[0] for job in JOBS], "steps", "steps, corrected"],
)
async def test_the_loop_asks_and_decides_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: list[Script]
) -> None:
    decided = []
    for name in ("sorted", "plain"):
        project = tmp_path / name
        project.mkdir()
        if name == "plain":
            monkeypatch.setattr(reply_sides, "QuietReply", _Plain)
        session, mock = await _run(project, script, "Make the page with a footer.")
        await _done(session)
        decided.append(_decided(session, mock))
    assert decided[0] == decided[1]


@pytest.mark.goal_gate
async def test_an_answer_about_a_step_is_for_the_app(tmp_path: Path) -> None:
    session, _ = await _run(tmp_path, [*STEPS, *[_say(MET)] * 4], "Make the page with a footer.")
    await _done(session)
    chat = _chat_text(session.event_log.all_events)
    assert "Not closer" not in chat and "Yes:" not in chat and REPORT in chat
    # What is wrong with a file that was just written stays, when nothing else was said.
    assert "The title is blue." in chat
    assert "Not closer:" in _thought(session) and "it stands in the page." in _thought(session)
    assert [e.answer for e in session.event_log.all_events if isinstance(e, GoalCheck)]


# ── a restart at the last line ───────────────────────────────────────────


def _model(messages: list[ChatMessage]) -> Script:
    """Writes the page, reports, and answers the app with the last line."""
    said = [content_as_text(m.content) for m in messages if m.role == "assistant"]
    if not any(m.role == "tool" for m in messages):
        return _write()
    return _say(MET if REPORT in said else REPORT)


@pytest.fixture
def _loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@pytest.mark.usefixtures("_loopback")
async def test_a_restart_at_the_last_line_never_takes_the_report_back(
    tmp_path: Path, work: Path, moments: Moments
) -> None:
    """The computer goes off at each write from the report to the turn's end."""
    async with _daemon(tmp_path / "d", _model, config=make_config()) as (daemon, _):
        session = await _asked(daemon, work, "Make the page.", first=moments.begin)
        await _ended(session, 1)
        moments.open = False
        sid = session.id
    log = f"d/sessions/{sid}/events.jsonl"
    checked = 0
    for number, (what, copy) in enumerate(moments.taken):
        file = copy / log
        if not file.exists() or "footer." not in file.read_text("utf-8"):
            continue
        _moved(copy, work)
        async with _daemon(copy / "d", _model, config=make_config()) as (daemon, _):
            await daemon._ensure_restored(sid)
            chat = _chat(daemon, sid)
            await _ended(chat, 1)
            events = chat.event_log.all_events
            at = f"{number} before {what}"
            assert _chat_text(events) == REPORT, at
            assert final_assistant_text(events) == REPORT, at
            assert _rows(chat.conversation) == REPORT, at
        checked += 1
    assert checked > 3


# ── somebody else speaks to the agent while the app waits for its line ───

TOTAL = "The total is 119 euros."


async def test_the_answer_to_a_message_sent_during_the_last_check_is_shown(tmp_path: Path) -> None:
    """It is shorter than the report, no file changed, and "Goal: met" stands below it."""
    waits = _shell("until [ -e sent ]; do sleep 0.02; done")
    script = [*JOB, _say(REPORT), waits, _say(f"{TOTAL}\n\nGoal: met"), *[_say("Goal: met")] * 3]
    session, _ = await _run(tmp_path, script)
    await _until(lambda: "review_started" in _kinds(session))
    await session.add_user_message("What does it cost in all?", steer=True)
    (tmp_path / "sent").write_text("")
    await _done(session)
    assert _chat_text(session.event_log.all_events) == f"{REPORT}\n\n{TOTAL}"


def _call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(session_id="s", tool_call_id=name, name=name, arguments=arguments, seq=1)


def _result(name: str, code: str | None = None) -> ToolResult:
    ids = dict(session_id="s", tool_call_id=name, output="", seq=1)
    return ToolResult(**ids, status="error" if code else "success", error_code=code)


def _failed(outcome: Any, via: Any) -> StopCheck:
    item = StopCheckItem(item="The reply is in Spanish", source="goal", via=via, passed=False)
    return StopCheck(session_id="s", outcome=outcome, attempt=1, max_retries=3, items=[item], seq=1)


def _hook(event: Any, result: Any) -> HookRun:
    ids = dict(session_id="s", hook_id="user:stop:0", source="user", command="check", seq=1)
    return HookRun(**ids, event=event, result=result, reason="Name the price.", duration_ms=1)


_POINT = SteerPoint(turn_id="t", step=3)
_ANSWERS = [QuestionAnswer(text="In euros. What is the total?")]
_ASKED = dict(session_id="s", tool_call_id="ask_user", seq=1)

#: Who speaks, the events, and whether the agent's next words are for the person.
SPOKE: list[tuple[str, list[DaemonEvent], bool]] = [
    ("nobody", [], False),
    ("the person", [UserTurn(session_id="s", turn_id="u", content="?", steer=_POINT, seq=1)], True),
    (
        "the person, asked by the agent",
        [
            _call("ask_user"),
            QuestionAnswered(**_ASKED, outcome="answered", answers=_ANSWERS),
            _result("ask_user"),
        ],
        True,
    ),
    (
        "nobody, asked by the agent",
        [_call("ask_user"), QuestionAnswered(**_ASKED, outcome="timed_out"), _result("ask_user")],
        False,
    ),
    (
        "the person, who says no",
        [_call("shell", command="ls"), _result("shell", "approval_denied")],
        True,
    ),
    (
        "the app, which holds a question for the end",
        [_call("ask_user"), _result("ask_user", HELD_CODE)],
        True,
    ),
    ("the check of the goal", [_failed("retry", "worker")], True),
    ("the check of the goal, with a command", [_failed("retry", "shell")], True),
    ("a check that sends nothing back", [_failed("unchecked", "worker")], False),
    ("a stop hook", [_hook("stop", "block")], True),
    ("a stop hook that lets it end", [_hook("stop", "ok")], False),
    ("a hook of a call", [_hook("before_tool", "block")], False),
]


@pytest.mark.parametrize(
    ("spoke", "shown"), [row[1:] for row in SPOKE], ids=[row[0] for row in SPOKE]
)
def test_what_answers_somebody_else_is_no_answer_to_the_app(
    spoke: list[DaemonEvent], shown: bool
) -> None:
    def reply(name: str, text: str) -> list[DaemonEvent]:
        author = AssistantModel(session_id="s", response_id=name, tier="brain", model="m", seq=1)
        return [author, AssistantDelta(session_id="s", response_id=name, delta=text, seq=1)]

    log = [
        UserTurn(session_id="s", turn_id="t", content="Make the page.", seq=1),
        *[_call("fs_write", path="page.html"), _result("fs_write")],
        *reply("a", REPORT),
        TodoLoop(session_id="s", kind="review_started", round=1, asks_goal=True, seq=1),
        *spoke,
        *reply("b", f"{TOTAL}\n\nGoal: met"),
    ]
    assert _chat_text(reply_sides.sort_log(log)) == (f"{REPORT}\n\n{TOTAL}" if shown else REPORT)


@pytest.mark.parametrize("asked", [False, True], ids=["nobody asked", "they asked"])
def test_how_far_the_work_is_stands_there_only_as_an_answer_to_them(asked: bool) -> None:
    """The app asks about each step as well, and that answer is no more for the chat than the
    one at the end. A message of the person's may ask the same."""

    def reply(name: str, text: str) -> list[DaemonEvent]:
        author = AssistantModel(session_id="s", response_id=name, tier="brain", model="m", seq=1)
        said = AssistantDelta(session_id="s", response_id=name, delta=text, seq=1)
        closer = GoalCheck(session_id="s", item="The page", answer="closer", scope="item", seq=1)
        return [author, said, closer]

    question = UserTurn(session_id="s", turn_id="u", content="How far?", steer=_POINT, seq=1)
    log = [
        UserTurn(session_id="s", turn_id="t", content="Make the page.", seq=1),
        *([question] if asked else []),
        *reply("a", "Yes, it opens.\n\nStep 1 of 2 is done.\n\nThe page is page.html."),
        *reply("b", "Yes, it shows.\n\nStep 2 of 2 is done."),
    ]
    far = "Step 1 of 2 is done.\n\n" if asked else ""
    assert _chat_text(reply_sides.sort_log(log)) == f"{far}The page is page.html."


def test_a_new_report_after_a_held_call_loses_its_label() -> None:
    """The app holds a call for the person during its last question (TD-5593). What the agent
    says then is for them, and still it may write the report anew (TD-5612)."""

    def reply(name: str, text: str) -> list[DaemonEvent]:
        author = AssistantModel(session_id="s", response_id=name, tier="brain", model="m", seq=1)
        return [author, AssistantDelta(session_id="s", response_id=name, delta=text, seq=1)]

    log = [
        UserTurn(session_id="s", turn_id="t", content="Make the page.", seq=1),
        *[_call("fs_write", path="page.html"), _result("fs_write")],
        *reply("a", REPORT),
        TodoLoop(session_id="s", kind="review_started", round=1, asks_goal=True, seq=1),
        *[_call("shell", command="git push"), _result("shell", HELD_CODE)],
        *reply("b", f"New reply:\n{NEW}\n\nGoal: needs the user, a yes to the push"),
    ]
    assert _chat_text(reply_sides.sort_log(log)) == f"{REPORT}\n\n{CORRECTED}\n\n{NEW}"


@pytest.mark.parametrize("called", [False, True], ids=["a reply stands", "beside its calls"])
def test_a_restart_before_the_question_keeps_what_it_asks_after(called: bool) -> None:
    """The log may have lost the reply meanwhile: ``turn.json`` says whether one stands."""
    author = AssistantModel(session_id="s", response_id="a", tier="brain", model="m", seq=1)
    words = AssistantDelta(session_id="s", response_id="a", delta=REPORT, seq=1)
    asks = TodoLoop(session_id="s", kind="compared", round=0, asks_goal=True, seq=1)
    before, after = reply_sides.ReplySides(), reply_sides.ReplySides()
    for event in (author, words, *([_call("task_list")] if called else [])):
        before.take(event)
    after.put_back(json.loads(json.dumps(before.place())))
    for sides in (before, after):
        assert sides.answered is not called  # so nobody is asked for the answer again
        sides.take(asks)
        assert sides.asked(step=False).last_check is not called


# ── chats of an older version ────────────────────────────────────────────


async def test_an_older_log_reads_as_a_new_one_and_its_file_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same job, once as an older engine wrote it down."""
    script = [*JOB, _say(REPORT), _say(AGAIN), *[_say("Goal: met")] * 3]
    monkeypatch.setattr(reply_sides, "QuietReply", _Plain)
    project = tmp_path / "ws"
    project.mkdir()
    session, _ = await _run(project, script, "Make the page.")
    await _done(session)
    for event in session.event_log.all_events:
        if isinstance(event, AssistantModel):
            event.clean = event.corrects = False
    for message in session.conversation:
        message.shown = None
    monkeypatch.undo()
    disk = _saved(tmp_path / "disk", session)
    file = disk.dir_for(session.id) / "events.jsonl"
    before = file.read_bytes()
    assert "New reply:" in _chat_text(session.event_log.all_events)
    loaded = disk.load(session.id)
    assert loaded is not None and loaded.conversation is not None
    assert _chat_text(loaded.events) == f"{REPORT}\n\n{CORRECTED}\n\n{NEW}"
    assert final_assistant_text(loaded.events) == NEW
    assert [e.seq for e in loaded.events] == [e.seq for e in session.event_log.all_events]
    assert "Goal:" not in _rows(loaded.conversation)
    assert file.read_bytes() == before
    # Nothing of it is lost: the agent's words are whole, and the thinking part has the rest.
    said = [content_as_text(m.content) for m in loaded.conversation if m.role == "assistant"]
    assert AGAIN in said
    thought = [e.delta for e in loaded.events if isinstance(e, AssistantReasoning)]
    assert any("Goal: met" in text for text in thought)


async def test_the_conversation_keeps_what_the_chat_does_not_show(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path, [*JOB, _say(REPORT), _say(AGAIN), *[_say("Goal: met")] * 2, _say("Tuesday.")]
    )
    await _done(session)
    kept = next(m for m in session.conversation if content_as_text(m.content) == AGAIN)
    assert (kept.shown, kept.corrects) == (NEW, True) and shown_text(kept) == NEW
    await session.add_user_message("What day is it?")
    await _done(session, 2)
    # The model reads its own words, and no field of the app's.
    sent = _brain(mock)[-1]
    assert AGAIN in [content_as_text(m.content) for m in sent.messages]
    payload = json.dumps(sent.to_dict())
    assert '"shown"' not in payload and '"corrects"' not in payload
