"""Definition-of-done polling for unattended runs (TD-4103).

After each finished autonomy turn the scheduler asks whether every
charter item is met.  A ``$`` prefix is an explicit shell command and
runs through the dispatcher (classifier + policy).  Everything else is
prose and is judged GREEN/RED by the worker — spec §12.4 examples are
English, not argv.  All green stops the run; any red continues.  A red
streak is TD-4203.

The interactive done-check (TD-5124, ``tstd/stop_check.py``) polls its
items through the same :func:`poll_definition_of_done`. A runner may
answer ``None`` for an item it could not judge (the person declined
the command, the worker did not answer); the item is then not met and
``decided`` is false: not checked, rather than red (TD-5520). An
unattended run goes on either way, since only green ends it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from ..goal_end import only_met
from ..provider import ChatMessage, content_as_text
from ..tools.results import ToolResult
from ..verdict import read_verdict

if TYPE_CHECKING:
    from ..session import Session
    from ..tools.dispatch import ToolDispatcher

#: The judge has none of the agent's own instructions, so what a saved file counts for is
#: said here too (TD-5557): it sees the reply that names the file, not the file.
DOD_INSTRUCTION = (
    "Decide whether this definition-of-done item is already met. The reply may name a saved "
    "file instead of repeating its text. That alone is no reason for RED, unless the item asks "
    "for the text in the reply.\n"
    "Reply with exactly GREEN or RED."
)

#: How much of the reply the judge reads: its start, and mostly its end, where the result
#: stands (TD-5580).
JUDGED_CHARS = 2000
_JUDGED_HEAD = 500
_DETAIL_CHARS = 500


@dataclass(frozen=True)
class DodItemResult:
    """One charter item after a poll."""

    item: str
    green: bool
    detail: str
    via: Literal["shell", "worker"]
    # False when the runner could not judge the item (TD-5124): it is not
    # met, but nothing about the work was learnt.
    decided: bool = True


@dataclass(frozen=True)
class DodPoll:
    """Every charter item's verdict for one iteration."""

    results: tuple[DodItemResult, ...]

    @property
    def all_green(self) -> bool:
        return bool(self.results) and all(item.green for item in self.results)


def command_from_dod(item: str) -> str | None:
    """Return the shell command if *item* is an explicit ``$`` command."""
    text = item.strip()
    if not text.startswith("$"):
        return None
    command = text[1:].strip()
    return command or None


def parse_dod_verdict(text: str) -> bool | None:
    """Read GREEN/RED from a worker reply.  Anything else is ``None``: not checked."""
    words = {"green": True, "red": False}
    stated = read_verdict(text, words, worst_first=(False, True), one_word=True)
    return stated.verdict if stated is not None else None


def shell_exit_code(output: str) -> int | None:
    """The exit code a shell result reports, or None for a command still running.

    Only the lines ahead of the streams are read: what the command printed
    may hold the same words.
    """
    for line in output.splitlines():
        if line.startswith("── "):
            return None
        label, _, code = line.partition("exit code: ")
        if not label and code.strip().lstrip("-").isdigit():
            return int(code)
    return None


def shell_exit_zero(output: str) -> bool:
    """True only when the shell result reports exit code 0 as its own line."""
    return shell_exit_code(output) == 0


def command_met(command: str, output: str, workspace: str | None) -> bool:
    """Whether a ``$`` command says that its item is met: it ended with 0, and no check that
    a pipe took the code of failed in it (TD-5608)."""
    if not shell_exit_zero(output):
        return False
    from ..line_codes import failed_into_a_pipe  # its imports lead back here

    return not failed_into_a_pipe(command, 0, output, Path(workspace) if workspace else None)


#: A runner's verdict on one item: green, red, or ``None`` when it could
#: not judge it (TD-5124), and the detail to show.
ItemRunner = Callable[[str], Awaitable[tuple[bool | None, str]]]


def _item_result(
    item: str, verdict: tuple[bool | None, str], via: Literal["shell", "worker"]
) -> DodItemResult:
    green, detail = verdict
    return DodItemResult(item, green is True, detail, via, decided=green is not None)


async def poll_definition_of_done(
    items: Sequence[str],
    *,
    run_shell: ItemRunner | None,
    ask_worker: ItemRunner | None,
) -> DodPoll:
    """Judge each *item*.  Missing runners fail toward red, never green.

    The commands run first: what they say of the tests counts for "every test passes" too.
    """
    results: dict[int, DodItemResult] = {}
    for at, item in enumerate(items):
        command = command_from_dod(item)
        if command is None:
            continue
        if run_shell is None:
            results[at] = DodItemResult(item, False, "no shell runner", "shell", False)
        else:
            results[at] = _item_result(item, await run_shell(command), "shell")
    for at, item in enumerate(items):
        if at in results:
            continue
        if ask_worker is None:
            results[at] = DodItemResult(item, False, "no worker runner", "worker", False)
        else:
            results[at] = _item_result(item, await ask_worker(item), "worker")
    return DodPoll(tuple(results[at] for at in range(len(items))))


def last_assistant_text(conversation: Sequence[ChatMessage]) -> str:
    """The newest assistant message with content, as text; empty when none.

    One that is only the line "Goal: met" answers the app: the one before it is meant.
    """
    line = ""
    for message in reversed(conversation):
        if message.role == "assistant" and message.content:
            text = content_as_text(message.content)
            if not only_met(text):
                return text
            line = line or text
    return line


def judged_part(reply: str) -> str:
    """What the judge reads of *reply*."""
    if len(reply) <= JUDGED_CHARS:
        return reply
    mark = "\n…\n"
    return reply[:_JUDGED_HEAD] + mark + reply[-(JUDGED_CHARS - _JUDGED_HEAD - len(mark)) :]


def dod_worker_prompt(item: str, objective: str, last_assistant: str, seen: str = "") -> str:
    """The worker's GREEN/RED question for one prose item. *seen* is what the app itself saw
    of the checks (:mod:`tstd.seen_checks`)."""
    seen = f"{seen}\n" if seen else ""
    return (
        f"{DOD_INSTRUCTION}\n\n"
        f"Objective: {objective}\n"
        f"Item: {item}\n"
        f"Last assistant: {judged_part(last_assistant)}\n"
        f"{seen}"
        "Verdict:"
    )


async def dispatch_check_command(
    dispatcher: ToolDispatcher,
    tool_call_id: str,
    arguments: dict[str, object],
    session: Session,
) -> ToolResult:
    """Run a check's ``$`` command through the dispatcher's gate.

    A poll is TST Desk asking, not an agent decision: it neither
    Class-C-stops an unattended run nor appends to the decision ledger.
    The classifier, policy and approval still decide whether it runs.
    """
    previous_class_c = dispatcher.on_class_c
    previous_ledger = dispatcher.ledger
    dispatcher.on_class_c = None
    dispatcher.ledger = None
    try:
        return await dispatcher.dispatch(tool_call_id, "shell", arguments, session=session)
    finally:
        dispatcher.on_class_c = previous_class_c
        dispatcher.ledger = previous_ledger


def make_dod_poller(
    session: Session,
    *,
    dispatcher: ToolDispatcher | None,
    ask_worker: Callable[[str], Awaitable[str]] | None,
) -> Callable[[], Awaitable[DodPoll]]:
    """Build a poller that uses this session's dispatcher and worker."""
    # The commands of the poll that goes on: they are in no log.
    ran: list[tuple[str, dict[str, object], ToolResult]] = []

    async def _run_shell(command: str) -> tuple[bool | None, str]:
        if dispatcher is None:
            return None, "no dispatcher"
        try:
            result = await dispatch_check_command(
                dispatcher, f"dod-{session.autonomy_turns}", {"command": command}, session
            )
        except Exception as exc:
            return None, str(exc)
        ran.append(("shell", {"command": command}, result))
        if result.status != "success":
            return None, result.output[:_DETAIL_CHARS]
        met = command_met(command, result.output, session.workspace_path)
        return met, result.output[:_DETAIL_CHARS]

    async def _ask_worker(item: str) -> tuple[bool | None, str]:
        if ask_worker is None:
            return None, "no worker"
        from ..kept_rules import judged_rules  # their imports lead back here
        from ..seen_checks import seen_checks

        objective = session.charter.objective if session.charter is not None else ""
        objective += judged_rules(session.rules)
        reply = last_assistant_text(session.conversation)
        seen = await asyncio.to_thread(seen_checks, session, tuple(ran))
        prompt = dod_worker_prompt(item, objective, reply, seen)
        try:
            text = await ask_worker(prompt)
        except Exception as exc:
            return None, str(exc)
        return parse_dod_verdict(text), text[:_DETAIL_CHARS]

    async def _poll() -> DodPoll:
        charter = session.charter
        if charter is None:
            return DodPoll(())
        ran.clear()
        return await poll_definition_of_done(
            charter.definition_of_done,
            run_shell=_run_shell,
            ask_worker=_ask_worker,
        )

    return _poll
