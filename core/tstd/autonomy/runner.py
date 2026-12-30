"""Unattended autonomy scheduler (TD-4101 / TD-4103).

After the sign-and-start gate, a daemon-owned session iterates against
the signed charter without waiting on a user message. This module is
the scheduler: prompts, stop reasons, definition-of-done polling, and
the M7 notify. Tool execution stays on the existing dispatcher (the
act seam). Interactive sessions never set ``Session.autonomy``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ..abortable import TurnAborted, call_until_abort
from ..config import ModelConfig
from ..local_time import sent_now
from ..logging import get_logger
from ..task_list import UNFINISHED
from .breakers import look_at_last_steps, maybe_trip, same_lines_red
from .charter import Charter
from .kept import keep_run
from .revert import apply_drift_result
from .supervisor import maybe_check_drift

if TYPE_CHECKING:
    from ..session import Session

log = get_logger("tstd.autonomy.runner")

#: Every step that is not done waits for the person (TD-5593): nothing is left to try.
WAITS_FOR_YOU = "everything that is left waits for you"
DOD_MET = "definition of done met"
#: Heads why a run that a stop of TST Desk cut is over (TD-5587).
CANNOT_GO_ON = "TST Desk stopped in the middle of it, and it can't go on"
CONTINUE_PREFIX = "Continue the autonomous run."
#: Heads what the app tells the agent alone, behind the prompt: a chat drawn again from the
#: saved conversation leaves it out as well (chat_history_rows.py).
PRIVATE_NOTE_PREFIX = "[For the agent alone]"


WHEN_REFUSED = (
    "When a step is refused, try another way that does not need it, and go on with the rest. The "
    "user reads at the end what was refused. A step that only they can allow is blocked on your "
    "list, with the reason; the run ends when nothing else is left on it."
)


def first_prompt(charter: Charter) -> str:
    """The first turn — the signed objective, not a chat message."""
    done = "\n".join(f"- {item}" for item in charter.definition_of_done)
    stops = "\n".join(f"- {item}" for item in charter.stop_conditions) or "- (none extra)"
    return (
        f"Autonomous run. Do not wait for a user.\n\n"
        f"Objective:\n{charter.objective}\n\n"
        f"Definition of done:\n{done}\n\n"
        f"Stop conditions:\n{stops}\n\n"
        f"{WHEN_REFUSED}\n"
    )


def continue_prompt(
    charter: Charter, finished_turns: int, calls: int | None = None, note: str = ""
) -> str:
    """The next iteration after a turn completes without a stop.

    ``caps.max_iterations`` counts model calls, so *calls* stands beside it
    and not the turns (TD-5579). *note* is what happened to the files since;
    it stands in the chat, so nothing of a check's judgment is in it.
    """
    cap = charter.caps.max_iterations
    used = f", {calls} of {cap} model calls used" if cap is not None and calls is not None else ""
    said = f"{note}\n\n" if note else ""
    turns = "1 turn" if finished_turns == 1 else f"{finished_turns} turns"
    return (
        f"{CONTINUE_PREFIX} {said}Objective: {charter.objective}. "
        f"Finished {turns}{used}. "
        f"Keep working until a stop condition."
    )


def _red_dod_note(poll: object) -> str:
    """The definition-of-done items that are still red, for the agent alone (TD-5604).

    Nothing of a check's judgment stands in the chat (TD-5593, TD-5607), so this joins
    ``autonomy_private`` behind :data:`PRIVATE_NOTE_PREFIX`.
    """
    results = getattr(poll, "results", ())
    red = [r for r in results if getattr(r, "decided", True) and not getattr(r, "green", False)]
    if not red:
        return ""
    lines = ["Not met yet in the definition of done:"]
    for item in red:
        detail = str(getattr(item, "detail", "") or "").strip()
        if getattr(item, "via", None) == "shell" and detail:
            lines.append(f"- {item.item}: {detail}")
        else:
            lines.append(f"- {item.item}")
    return "\n".join(lines)


def stop_reason(*, charter: Charter, finished_turns: int) -> str | None:
    """Why the scheduler should stop, or ``None`` to enqueue another turn.

    Definition-of-done is polled in ``advance_autonomy`` (TD-4103) and
    wins over the iteration cap on the same turn. Circuit breakers
    (TD-4203) run after the poll on the continue path.
    """
    cap = charter.caps.max_iterations
    if cap is not None and finished_turns >= cap:
        return f"iteration cap exceeded: {finished_turns} >= {cap}"
    return None


def waits_for_person(session: Session) -> bool:
    """Whether the run's list has steps left, and every one of them is blocked."""
    left = [item for item in session.task_list if item.status in UNFINISHED]
    return bool(left) and all(item.status == "blocked" for item in left)


def should_notify(reason: str) -> bool:
    """A run that waits for the person, cap faults, a met definition of done, breaker trips.

    A met DoD is a complete stop (TD-4103). The wake-up body is TD-4303.
    Breaker reasons are prefixed ``breaker:`` so TD-4203 can plug in
    without another edit here.
    """
    return (
        reason in (WAITS_FOR_YOU, DOD_MET)
        or reason.startswith("iteration cap")
        or reason.startswith("spend cap")
        or reason.startswith("wall-clock cap")
        or reason.startswith("breaker:")
        or reason.startswith(CANNOT_GO_ON)
    )


async def advance_autonomy(session: Session) -> bool:
    """Queue the next iteration, or stop. ``False`` ends the agent loop."""
    charter = session.charter
    if charter is None:
        return False
    if session.autonomy_stop_reason is None:
        session.autonomy_turns += 1
        if session.dod_poller is not None:
            try:
                poll = await session.dod_poller()
            except Exception:
                log.exception("definition-of-done poll failed")
                poll = None
            session.last_dod_poll = poll
            if poll is not None and poll.all_green:
                session.autonomy_stop_reason = DOD_MET
        if session.autonomy_stop_reason is None:
            reason = maybe_trip(session)
            if reason:
                session.autonomy_stop_reason = reason
            elif waits_for_person(session):
                session.autonomy_stop_reason = WAITS_FOR_YOU
            else:
                session.tell_agent(same_lines_red(session))
        # TD-710 (dev): the look at the last steps runs after the counters,
        # only when a judgment backend is attached. It stops nothing.
        if session.autonomy_stop_reason is None and session.judgment_backend is not None:
            try:
                with session.side_work_open():
                    said = await call_until_abort(
                        look_at_last_steps(
                            session, session.judgment_backend, threshold=session.judgment_threshold
                        ),
                        session,
                    )
            except TurnAborted:
                # As a Stop during a turn: the run waits for the person,
                # the chat stays open (review of TD-5397).
                log.info("autonomous run stopped during the progress check")
                return True
            except Exception:
                log.exception("the look at the last steps raised; the run goes on")
                said = ""
            session.tell_agent(said)
        if session.autonomy_stop_reason is None:
            reason = stop_reason(charter=charter, finished_turns=session.autonomy_turns)
            if reason is None:
                result = None
                try:
                    with session.side_work_open():
                        result = await call_until_abort(maybe_check_drift(session), session)
                except TurnAborted:
                    log.info("autonomous run stopped during the drift check")
                    return True
                except Exception:
                    log.exception("validator drift check failed")
                if not await apply_drift_result(session, result):
                    from ..session import QueuedUserMessage

                    counted = session.delegate_runtime
                    calls = counted.iterations + counted.child_calls if counted else None
                    session.tell_agent(_red_dod_note(session.last_dod_poll))
                    note, session.autonomy_note = session.autonomy_note, ""
                    told, session.autonomy_private = session.autonomy_private, ""
                    prompt = continue_prompt(charter, session.autonomy_turns, calls, note)
                    private = f"\n\n{PRIVATE_NOTE_PREFIX} {told}" if told else ""
                    # Dated too: a run can go on for days after its first message.
                    sent = await asyncio.to_thread(sent_now, session.person_zone)
                    step = QueuedUserMessage(
                        display=prompt, provider=prompt + private, autonomy_step=True, sent=sent
                    )
                    await session.add_user_message(step)
                    # After the queue has it: a restart in between begins it once.
                    await keep_run(session)
                    return True
            else:
                session.autonomy_stop_reason = reason
    from .wakeup import deliver_wakeup

    await deliver_wakeup(session)
    return False


async def notify_autonomy_stop(config: ModelConfig, message: str) -> None:
    """Deliver *message* on the M7 / E47 channels. No-op when they are off.

    *message* is the wake-up body (TD-4303), not a one-line reason.
    Slack stays the default export; Discord and Telegram are extras.
    """
    from ..notify.discord import send as discord_send
    from ..notify.ntfy import send as ntfy_send
    from ..notify.slack import send as slack_send
    from ..notify.telegram import send as telegram_send

    await slack_send(config, message)
    await ntfy_send(config, message)
    await discord_send(config, message)
    await telegram_send(config, message)
