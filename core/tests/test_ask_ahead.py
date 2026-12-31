"""``shell`` with ``ask_ahead`` (TD-5593): a later step is asked about now, so that one answer is
enough. Such a call never runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import cards, desk, ended, lines
from tests.test_asks_at_end import Scripted, answer, at_end, call, codes, listed, results, run, say
from tests.test_held_lines import Gate, repo, rule
from tstd.ask_ahead import (
    ALLOWED_ALREADY,
    ASKS_AT_ONCE,
    NO_YES_NEEDED,
    allowed_alone,
    asked_ahead,
)
from tstd.held_asks import HELD, REFUSED, call_key
from tstd.hooks import HooksConfig
from tstd.mock import Script
from tstd.policy import PolicyRule
from tstd.protocol import RunPermissions
from tstd.session import Session

__all__ = ["lines", "repo"]

pytestmark = pytest.mark.usefixtures("lines")

GET, SEND = "touch rate.txt", "touch sent.txt"


def ahead(command: str, **more: Any) -> Script:
    return call("shell", command=command, ask_ahead=True, **more)


async def told(gate: Gate, command: str, session: Any = None, **more: Any) -> tuple[str, str]:
    arguments = {"command": command, "ask_ahead": True, **more}
    said = await gate.dispatcher.dispatch("t", "shell", arguments, session)
    assert said.status == "error" and gate.ran == [], "it never runs"
    return said.output, said.error_code or ""


async def test_it_waits_beside_what_waits_now_and_one_answer_does_both(
    tmp_path: Path, repo: Path
) -> None:
    model = Scripted(
        run(GET), ahead(SEND), ahead(SEND), say("Both wait."), run(GET), run(SEND), run(SEND)
    )
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        await chat.add_user_message("Get the rate and send it.")
        await ended(chat)
        assert [r.output for r in results(chat)] == [HELD, asked_ahead(), asked_ahead()]
        get, send = listed(chat)
        assert [(a.arguments, a.ahead) for a in (get, send)] == [
            ({"command": GET}, False),
            ({"command": SEND}, True),
        ]
        assert not (repo / "sent.txt").exists()
        await answer(d, chat, allow=[get.id, send.id])
        await ended(chat, 2)
        assert (repo / "rate.txt").exists() and (repo / "sent.txt").exists()
        assert codes(chat)[3:] == [None, None, "ask_held"], "the yes was for one time"
        note = model.read[-1]
        now, later = note.index("may be made once now"), note.index("allowed these ahead")
        assert now < note.index(json.dumps({"command": GET})) < later
        assert later < note.index("only when what it rests on is really done")
        assert note.index("is really done, not before") < note.index(json.dumps({"command": SEND}))


async def test_after_the_yes_it_still_does_not_run_and_leaves_the_yes(
    tmp_path: Path, repo: Path
) -> None:
    model = Scripted(ahead(SEND), say("."), ahead(SEND), ahead(SEND), run(SEND), ahead(SEND))
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        kept: list[Any] = []
        chat.approval_recorder = kept.append
        await chat.add_user_message("Send it.")
        await ended(chat)
        await answer(d, chat, allow=[listed(chat)[0].id])
        await ended(chat, 2)
        told = [r.output for r in results(chat)][1:]
        assert told[:2] == [ALLOWED_ALREADY] * 2
        assert "exit code: 0" in told[2] and told[3] == asked_ahead()
        assert [k.outcome for k in kept] == ["approved"], "written down when it ran, once"


async def test_a_no_holds(tmp_path: Path, repo: Path) -> None:
    model = Scripted(ahead(SEND), say("."), ahead(SEND), run(SEND))
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        await chat.add_user_message("Send it.")
        await ended(chat)
        await answer(d, chat, deny=[listed(chat)[0].id])
        await ended(chat, 2)
        assert [r.output for r in results(chat)][1:] == [REFUSED, REFUSED]
        assert listed(chat) == [] and not (repo / "sent.txt").exists()


async def test_what_needs_no_yes_is_not_on_the_list(tmp_path: Path, repo: Path) -> None:
    model = Scripted(ahead("ls docs"), ahead("ls docs; git status --short"), say("."))
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        await chat.add_user_message("Look.")
        await ended(chat)
        assert [r.output for r in results(chat)] == [NO_YES_NEEDED] * 2
        assert codes(chat) == ["not_begun"] * 2 and listed(chat) == []
        await d.set(chat, "free")
        model.steps = iter([ahead(SEND), say(".")])
        await chat.add_user_message("Send it.")
        await ended(chat, 2)
        assert results(chat)[-1].output == NO_YES_NEEDED and not (repo / "sent.txt").exists()


async def test_where_the_chat_asks_at_once_it_is_not_needed(tmp_path: Path, repo: Path) -> None:
    apart = "ls docs; git diff; touch sent.txt"
    model = Scripted(ahead(SEND), ahead("ls docs"), ahead(apart), say("."))
    async with desk(tmp_path / "data", model) as d:
        chat = await d.chat(repo)
        await chat.add_user_message("Send it.")
        await ended(chat)
        assert [r.output for r in results(chat)] == [
            ASKS_AT_ONCE,
            NO_YES_NEEDED,
            ASKS_AT_ONCE,
        ]
        assert cards(chat) == [] and listed(chat) == [] and not (repo / "sent.txt").exists()


async def test_a_helper_asks_ahead_as_the_agent_does(tmp_path: Path, repo: Path) -> None:
    model = Scripted(
        call("delegate", task="HELPER: send it"), say("."), helper=(ahead(SEND), say("It waits."))
    )
    async with at_end(tmp_path / "data", repo, model) as (_, chat):
        chat.policy.rules.append(PolicyRule(tool="delegate", effect="auto"))
        await chat.add_user_message("Send it.")
        await ended(chat)
        [held] = listed(chat)
        assert held.ahead and held.worker is not None
        assert held.arguments == {"command": SEND} and not (repo / "sent.txt").exists()


async def test_of_a_line_only_the_parts_that_ask_are_on_the_list(
    tmp_path: Path, repo: Path
) -> None:
    line = f"git status --short; {SEND}"
    model = Scripted(ahead(line), run(SEND), say("."), ahead(line), run(line), say("."))
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        await chat.add_user_message("Send it.")
        await ended(chat)
        assert [r.output for r in results(chat)] == [asked_ahead([SEND], True), HELD]
        [held] = listed(chat)
        assert (held.arguments, held.ahead) == ({"command": SEND}, True)
        await answer(d, chat, allow=[held.id])
        await ended(chat, 2)
        assert [r.output for r in results(chat)][2:] == [ALLOWED_ALREADY, allowed_alone([SEND])]


async def test_a_refusal_is_as_for_the_call_itself(repo: Path) -> None:
    async def same(gate: Gate, command: str, session: Any = None) -> tuple[str, str]:
        said = await gate.dispatcher.dispatch("t", "shell", {"command": command}, session)
        assert (said.output, said.error_code) == await told(gate, command, session)
        return said.output, said.error_code or ""

    gate = Gate(repo, rule("./deploy.sh*", "never"))
    assert (await same(gate, "./deploy.sh now"))[1] == "policy_denied"
    gate.dispatcher.autonomy_fn = lambda: True
    assert (await same(gate, "rm -rf /srv/data"))[1] == "policy_denied"

    gate, session = Gate(repo), Session(str(repo))
    session.permissions = "at_end"
    session.run_permissions = RunPermissions(on_ask="deny_and_continue")
    gate.dispatcher.approval_handler = session.request_approval
    assert "answers every approval with no" in (await same(gate, "./a.sh", session))[0]
    assert session.asks.waiting == []

    session.run_permissions = None
    blocks = {"command": "echo no >&2; exit 2", "tools": ["shell"]}
    session.hooks.user = HooksConfig.model_validate({"before_tool": [blocks]})
    assert (await same(gate, "./a.sh", session))[1] == "hook_blocked"


async def test_a_rule_that_allows_it_needs_no_yes_and_nothing_runs(repo: Path) -> None:
    gate = Gate(repo)
    assert await told(gate, "python3 t.py") == (NO_YES_NEEDED, "not_begun")
    assert await told(gate, "python3 t.py; ls docs") == (NO_YES_NEEDED, "not_begun")
    assert await told(gate, "python3 t.py; git diff") == (NO_YES_NEEDED, "not_begun")
    gate.dispatcher.skip_all_fn = lambda: True
    assert await told(gate, "./a.sh; ./b.sh") == (NO_YES_NEEDED, "not_begun")
    assert gate.asked == []


async def test_false_is_a_call_like_any_other(repo: Path) -> None:
    gate = Gate(repo)
    arguments = {"command": "python3 t.py", "ask_ahead": False}
    said = await gate.dispatcher.dispatch("t", "shell", arguments, None)
    assert (said.output, gate.ran) == ("ran", ["python3 t.py"])


def test_how_long_a_command_may_take_is_not_what_was_allowed() -> None:
    one = call_key("shell", {"command": "ls"})
    for more in (
        {"timeout_secs": 600},
        {"background": False},
        {"on_timeout": "background"},
        {"ask_ahead": True},
    ):
        assert call_key("shell", {"command": "ls", **more}) == one, more
    assert call_key("shell", {"command": " ls\n"}) == one
    for other in ({"background": True}, {"on_timeout": "kill"}):
        assert call_key("shell", {"command": "ls", **other}) != one, other
    assert call_key("other", {"command": "ls", "timeout_secs": 5}) != call_key(
        "other", {"command": "ls"}
    )


def test_the_text() -> None:
    end = "really done, and not again in this turn. Go on with the other steps."
    assert asked_ahead() == (
        "Nothing ran: the user is asked about this call at the end of this turn. After the yes, "
        f"call it without `ask_ahead` once the steps before it are {end}"
    )
    assert asked_ahead(["./a.sh", "./b.sh"], others=True) == (
        "Nothing ran: the user is asked about `./a.sh` and `./b.sh` at the end of this turn. The "
        "rest of the line needs no yes. After the yes, call each of them by itself without "
        f"`ask_ahead` once the steps before it are {end}"
    )


def test_ask_ahead_is_offered_only_where_calls_wait_for_the_end(tmp_path: Path) -> None:
    from tstd.tools import create_registry
    from tstd.tools.shell_offer import shell_offered

    defs = create_registry().to_provider_definitions()
    chat = Session(str(tmp_path))

    def props() -> dict[str, Any]:
        offered = shell_offered(defs, chat)
        assert offered is not None
        shell = next(d.function for d in offered if d.function and d.function.name == "shell")
        return dict(shell.parameters.get("properties", {}))

    assert "ask_ahead" not in props()
    chat.permissions = "at_end"
    assert "ask_ahead" in props()
    chat.permissions = "free"
    assert "ask_ahead" not in props()
