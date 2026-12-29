"""One turn of ``tst run``, followed to its end (TD-3101, TD-5111).

:func:`stream_turn` reads a session's events until its ``turn_complete``
and returns a :class:`TurnOutcome`: the reply, the turn's cost, and how
it ended. The output mode decides what reaches stdout on the way:

- ``text`` writes assistant text as it arrives and asks for approvals on
  a TTY, as ``tst run`` always has. The agent's answers to the app are held
  back; what the report holds of them follows when the turn ends.
- ``json`` writes nothing during the turn; the caller prints the outcome,
  with the turn's report as its reply.
- ``ndjson`` writes each of the session's protocol events, one per line,
  as the daemon sent it.

Errors, refusals and notices go to stderr in every mode, so stdout holds
only what the mode promises.

The report is the one a scheduled job sends (``turn_report.py``). The lines
that are only for the app are in neither.

The machine modes never prompt: an approval request ends the run with
``approval_needed`` and the turn waits for the window, the same as a
text run without a TTY. An ``ask_user`` question (TD-5121) is asked the
same way: answered on a TTY in text mode, otherwise ``approval_needed``.
A plan from read-only plan mode (TD-5123) is ``approval_needed`` in every
mode: it is reviewed, and maybe edited, on the card.
Under ``--on-ask deny-and-continue`` the daemon refuses instead of asking
(TD-5118), and ``ask_user`` refuses its question too, so no request
reaches the run.

A run that sent ``run_permissions`` checks that its ``user_turn`` carries
them back. A daemon that does not (one older than the CLI) would run the
turn without them, a ``--deny`` included, so the run stops that turn and
fails with ``run_permissions_unsupported``.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .cli import (
    PLAN_WAITING,
    _print_error,
    _recv_event,
    _send,
    _turn_timeout_secs,
    config_trust_notice,
    fallback_notice,
    folder_trust_notice,
    gap,
    retract_notice,
    steering_written_notice,
    stop_check_notice,
)
from .cli_approvals import prompt_approval
from .cli_questions import prompt_questions
from .cli_questions import summary as question_summary
from .logging import REDACTED
from .turn_card import card_line
from .turn_report import CORRECTED, LiveText, TurnReport, go_on, holds

Status = Literal["success", "refused", "approval_needed", "error"]
Output = Literal["text", "json", "ndjson"]
OUTPUTS: tuple[Output, ...] = ("text", "json", "ndjson")

EXIT_OK = 0
EXIT_ERROR = 1
#: argparse's own code for a bad command line; ``tst run`` uses it for a
#: missing message too.
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_APPROVAL_NEEDED = 4

EXIT_CODES: dict[Status, int] = {
    "success": EXIT_OK,
    "error": EXIT_ERROR,
    "refused": EXIT_REFUSED,
    "approval_needed": EXIT_APPROVAL_NEEDED,
}

#: Tool-result codes for a call a gate refused: the workspace boundary, a
#: ``never`` policy rule, or a person answering Deny. A handler's own
#: failure is not a refusal.
#: ``plan_mode``: the session is planning and refused a change (TD-5123).
#: ``hook_blocked``: a ``before_tool`` hook refused the call (TD-5134).
#: ``ask_held``: the chat asks once, at the end, and nobody has said yes yet (TD-5593).
REFUSAL_CODES = frozenset(
    {
        "boundary_refusal",
        "policy_denied",
        "approval_denied",
        "plan_mode",
        "hook_blocked",
        "ask_held",
    }
)

APPROVAL_NEEDED = "approval_needed"

RUN_PERMISSIONS_UNSUPPORTED = "run_permissions_unsupported"
RUN_PERMISSIONS_UNSUPPORTED_MESSAGE = (
    "The TST Desk daemon did not apply --allow, --deny or --on-ask to this turn "
    "(it is older than this tst), so the turn was stopped. Restart TST Desk, then run again."
)


@dataclass
class TurnOutcome:
    """How one ``tst run`` turn ended, and what it produced."""

    status: Status
    session_id: str | None = None
    reply: str = ""
    cost: float = 0.0
    error_code: str | None = None
    error_message: str | None = None
    # TD-5521: how the job ended (``checked``, ``unchecked``, ``needs_you``) and
    # what it leaves for the person. None and empty for a turn that was no job.
    ending: str | None = None
    needs: list[dict[str, Any]] = field(default_factory=list)
    before: list[dict[str, Any]] = field(default_factory=list)
    # TD-5607: what a person is told of it, as the window's card shows it.
    card: dict[str, Any] | None = None
    # TD-5524: what never ran because no goal was written.
    not_run: str | None = None

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.status]

    def as_json(self) -> dict[str, Any]:
        """The ``--output json`` object: reply, session id, cost, status, error."""
        error = None
        if self.error_code is not None:
            error = {"code": self.error_code, "message": self.error_message or self.error_code}
        return {
            "session_id": self.session_id,
            "status": self.status,
            "reply": self.reply,
            "cost": self.cost,
            "error": error,
            "outcome": self.ending,
            "card": self.card,
            "needs": self.needs,
            "before": self.before,
            "not_run": self.not_run,
        }


def is_sent_message(logged: str, sent: str) -> bool:
    """Whether a ``user_turn``'s *logged* content is the message *sent*.

    The daemon redacts every event before it is stored or broadcast, so a
    message with secret-shaped text comes back with ``[REDACTED]`` in its
    place. Each one stands for at least one character of *sent*: matching
    against the marker, rather than redacting *sent* here, holds when the
    daemon's patterns differ from this install's.
    """
    if logged == sent:
        return True
    if REDACTED not in logged:
        return False
    head, *middle, tail = logged.split(REDACTED)
    if not sent.startswith(head):
        return False
    pos = len(head)
    # Earliest placement of each literal piece leaves the most room for the
    # rest; the +1 keeps every redacted run non-empty.
    for piece in middle:
        found = sent.find(piece, pos + 1)
        if found < 0:
            return False
        pos = found + len(piece)
    return len(sent) - len(tail) >= pos + 1 and sent.endswith(tail)


def worktree_notice(worktree: Any, folder: str | None = None) -> str | None:
    """A stderr line for a session that works in a git worktree (TD-5126).

    The run's edits land there, on the worktree's branch, and not in the
    folder the run named, so a script told nothing would find no change.
    """
    if not isinstance(worktree, dict) or not worktree.get("branch"):
        return None
    branch, path = worktree["branch"], worktree.get("path") or "?"
    where = f"not in {folder}" if folder else "not in the folder it was opened on"
    return (
        f"note: this session works in a git worktree on {branch} at {path}, {where}. "
        f"Its changes stay there until you merge them (Close worktree in TST Desk, or "
        f"git merge {branch}). worktree.enabled: false in .tst/config.yaml keeps runs in "
        "the folder."
    )


@dataclass
class _Refusal:
    tool: str
    code: str


@dataclass
class _TurnReader:
    """Folds one session's events into a :class:`TurnOutcome`."""

    session_id: str
    output: Output
    # False until this run's own ``user_turn`` is seen: in an existing
    # session, a turn already queued ahead of ours is not ours to report.
    ours: bool
    content: str | None
    # TD-5118: this run sent ``run_permissions``; its user_turn must echo them.
    permissions_sent: bool = False
    turn_checked: bool = False
    report: TurnReport = field(default_factory=TurnReport)
    # Text mode: what is shown as it arrives, and the response it belongs to.
    live: LiveText = field(default_factory=LiveText)
    live_response: Any = None
    shown: str = ""
    # A reply begins: a gap stands between it and the text on the open line (TD-5605).
    apart: bool = False
    # What the agent said since the app asked whether the message wants the
    # older work, or to do now what it only promised: "Not asked for" and
    # "Nothing to do now" are withdrawn, anything else is a reply.
    held: list[dict[str, Any]] | None = None
    finished: bool = False
    # A model call failed and is tried again; nothing has come from it since.
    trying: bool = False
    cost: float = 0.0
    ending: str | None = None
    needs: list[dict[str, Any]] = field(default_factory=list)
    before: list[dict[str, Any]] = field(default_factory=list)
    card: dict[str, Any] | None = None
    not_run: str | None = None
    refusals: list[_Refusal] = field(default_factory=list)
    tool_names: dict[str, str] = field(default_factory=dict)
    line_open: bool = False
    # TD-5126: the worktree line is said once, not on every setup update,
    # naming the folder the run was given.
    worktree_told: bool = False
    folder: str | None = None
    deny_and_continue: bool = False

    def outcome(
        self, status: Status, code: str | None = None, message: str | None = None
    ) -> TurnOutcome:
        self.finish_text()
        return TurnOutcome(
            status=status,
            session_id=self.session_id,
            reply=self.report.text(),
            cost=self.cost,
            error_code=code,
            error_message=message,
            ending=self.ending,
            needs=self.needs,
            before=self.before,
            card=self.card,
            not_run=self.not_run,
        )

    def write(self, text: str) -> None:
        """Reply text for a person or a pipe (text mode)."""
        if text:
            if self.apart and self.line_open:
                text = gap(self.shown, text) + text
            self.apart = False
            sys.stdout.write(text)
            sys.stdout.flush()
            self.line_open = True
            self.shown += text

    def write_below(self, text: str) -> None:
        """Reply text set apart from what stands on the open line."""
        if text:
            self.write(f"\n\n{text}" if self.line_open else text)

    def show(self, event: dict[str, Any]) -> None:
        """Text mode: a delta that came before the agent took the turn for over."""
        if self.report.aside:
            return  # the report has it, when nothing else was said
        response = event.get("response_id")
        if response != self.live_response:
            # The app asks about a step only after a call, and an engine that sorts its replies
            # (TD-5607) has taken the answer out.
            self.write(self.live.close(asked=bool(self.tool_names) and not self.report.clean))
            self.live_response = response
            self.apart = not self.report.continues
        self.write(self.live.feed(str(event.get("delta") or "")))

    def release(self) -> None:
        """Show what was held: the agent took the older work up."""
        held, self.held = self.held or [], None
        for event in held:
            self.show(event)

    def finish_text(self) -> None:
        """Text mode: the rest of the report, once the turn is over."""
        if self.finished or self.output != "text":
            return
        self.finished = True
        self.release()
        self.write(self.live.let_go())
        corrected = self.report.corrected and bool(self.shown)
        for part in self.report.parts():
            if not holds(self.shown, part):
                if corrected:
                    self.write_below(CORRECTED)
                    corrected = False
                self.write_below(go_on(self.shown, part))
        self.end_line()

    def end_line(self) -> None:
        """Close an open line of assistant text before anything else prints."""
        self.write(self.live.let_go())
        if self.line_open:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.line_open = False

    def emit(self, event: dict[str, Any]) -> None:
        if self.output == "ndjson":
            sys.stdout.write(json.dumps(event) + "\n")
            sys.stdout.flush()

    async def feed(self, ws: Any, event: dict[str, Any]) -> TurnOutcome | None:
        """Take one event. Returns the outcome once the turn has ended."""
        typ = event.get("type")
        if typ == "error":
            self.emit(event)
            self.end_line()
            _print_error(event)
            code = str(event.get("code") or "error")
            return self.outcome("error", code, str(event.get("message") or code))
        if event.get("session_id") != self.session_id:
            return None
        if not self.ours:
            if typ != "user_turn" or self.content is None:
                return None
            if not is_sent_message(str(event.get("content") or ""), self.content):
                return None
            self.ours = True
        self.emit(event)
        self.report.take(event)
        if typ == "provider_retry":
            self.trying = True
        elif typ in ("assistant_delta", "assistant_reasoning", "tool_call"):
            self.trying = False
        if typ == "user_turn" and not self.turn_checked:
            self.turn_checked = True
            if self.permissions_sent and event.get("run_permissions") is None:
                return await self._unsupported(ws)
        if typ == "boundary_update":
            for notice in (config_trust_notice(event), folder_trust_notice(event)):
                if notice is not None:
                    self.end_line()
                    print(notice, file=sys.stderr)
            return None
        if typ == "worktree_state":
            self._worktree(event)
            return None
        if typ == "approval_request":
            return await self._approval(ws, event)
        if typ == "question_request":
            return await self._question(ws, event)
        if typ == "session_state" and event.get("state") == "paused":
            # TD-5161: a cap paused the turn for a person. Say so now rather
            # than wait out the budget.
            self.end_line()
            reason = str(event.get("reason") or "paused")
            waiting = f"the turn paused ({reason}); resume or stop it in the TST Desk window"
            print(f"{APPROVAL_NEEDED}: {waiting}", file=sys.stderr)
            return self.outcome("approval_needed", APPROVAL_NEEDED, waiting)
        if typ == "plan_review":
            # TD-5123: reviewed on the card in every mode, where it can be edited.
            self.end_line()
            print(f"{APPROVAL_NEEDED}: {PLAN_WAITING}", file=sys.stderr)
            return self.outcome("approval_needed", APPROVAL_NEEDED, PLAN_WAITING)
        if typ in ("tool_call", "tool_result") and event.get("worker_id"):
            # A child's call relayed onto the log (TD-5423): the delegate
            # call's own result says how the child did.
            return None
        if typ in ("tool_call", "cost_update"):
            self.write(self.live.let_go(answers=False))
        elif typ in ("tool_result", "todo_loop"):
            self.write(self.live.let_go())
        elif typ == "goal_check" and event.get("scope") != "goal":
            self.release()
            if event.get("answer") != "unanswered":
                self.write_below(self.live.answered().lstrip())
            return None
        if typ == "tool_call":
            self.release()
            self.apart = True
            self.tool_names[str(event.get("tool_call_id"))] = str(event.get("name") or "tool")
            return None
        if typ == "tool_result":
            self._note_refusal(event)
            return None
        if typ == "cost_update":
            self.cost = float(event.get("turn_cost") or 0.0)
            return None
        if typ == "assistant_retract":
            self._withdraw(event)
            return None
        if typ == "model_fallback":
            # TD-5120: stderr, so stdout stays the reply. NDJSON carries
            # the event itself.
            if self.output == "text":
                self.end_line()
                print(fallback_notice(event), file=sys.stderr)
            return None
        if typ == "stop_check":
            # TD-5124: stderr, like a fallback; stdout stays the reply.
            if self.output == "text":
                self.end_line()
                print(stop_check_notice(event), file=sys.stderr)
            return None
        if typ == "steering_written":
            if self.output == "text":
                self.end_line()
                print(steering_written_notice(event), file=sys.stderr)
            return None
        if typ == "todo_loop":
            if event.get("kind") in ("older_asked", "promise_asked"):
                self.held = self.held or []
            return None
        if typ == "assistant_delta":
            if self.output == "text" and not self.report.below:
                if self.held is None:
                    self.show(event)
                else:
                    self.held.append(event)
            return None
        if typ == "turn_complete":
            return self._complete(event)
        return None

    async def _unsupported(self, ws: Any) -> TurnOutcome:
        """The daemon ignored this run's permissions: stop the turn, don't trust it."""
        self.end_line()
        await _send(ws, {"type": "stop_turn", "session_id": self.session_id})
        print(
            f"{RUN_PERMISSIONS_UNSUPPORTED}: {RUN_PERMISSIONS_UNSUPPORTED_MESSAGE}", file=sys.stderr
        )
        return self.outcome(
            "error", RUN_PERMISSIONS_UNSUPPORTED, RUN_PERMISSIONS_UNSUPPORTED_MESSAGE
        )

    def _worktree(self, event: dict[str, Any]) -> None:
        """Say where the run's edits go, and why there is no worktree or setup failed."""
        worktree = event.get("worktree")
        line = None if self.worktree_told else worktree_notice(worktree, self.folder)
        if line is not None:
            self.worktree_told = True
        elif isinstance(worktree, dict):
            failed = worktree.get("setup") == "failed"
            line = f"note: {worktree.get('setup_note')}" if failed else None
        elif event.get("note"):
            line = f"note: {event['note']}"
        if line is not None:
            self.end_line()
            print(line, file=sys.stderr)

    def _withdraw(self, event: dict[str, Any]) -> None:
        """The provider stalled partway through a response, or its account ran dry.

        The response leaves the reply. Text mode already wrote it, and a
        pipe cannot take it back, so stderr says why another follows. Text
        that was held back leaves without a word, and so does a line that was
        only for the app.
        """
        if self.held is not None:
            rid = event.get("response_id")
            self.held = [e for e in self.held if e.get("response_id") != rid]
        elif self.output == "text" and not self.report.below:
            self.live = LiveText()
            notice = retract_notice(event)
            if notice is not None:
                self.end_line()
                print(notice, file=sys.stderr)

    async def _approval(self, ws: Any, event: dict[str, Any]) -> TurnOutcome | None:
        self.end_line()
        summary = str(event.get("summary") or event.get("tool_name") or "a tool call")
        waiting = f"{summary} is waiting for approval; answer it in the TST Desk window"
        if self.output != "text":
            print(f"{APPROVAL_NEEDED}: {waiting}", file=sys.stderr)
            return self.outcome("approval_needed", APPROVAL_NEEDED, waiting)
        reply = await prompt_approval(event, self.session_id)
        if reply is None:
            return self.outcome("approval_needed", APPROVAL_NEEDED, waiting)
        await _send(ws, reply)
        return None

    async def _question(self, ws: Any, event: dict[str, Any]) -> TurnOutcome | None:
        """An ``ask_user`` question waits like an approval (TD-5121)."""
        self.end_line()
        waiting = f"the agent asked {question_summary(event)!r}; answer it in the TST Desk window"
        if self.output != "text":
            print(f"{APPROVAL_NEEDED}: {waiting}", file=sys.stderr)
            return self.outcome("approval_needed", APPROVAL_NEEDED, waiting)
        reply = await prompt_questions(event, self.session_id)
        if reply is None:
            return self.outcome("approval_needed", APPROVAL_NEEDED, waiting)
        await _send(ws, reply)
        return None

    def _note_refusal(self, event: dict[str, Any]) -> None:
        code = event.get("error_code")
        if event.get("status") != "error" or code not in REFUSAL_CODES:
            return
        call_id = str(event.get("tool_call_id"))
        tool = self.tool_names.get(call_id) or (
            # An external import has no tool_call; the session names its
            # result by this synthetic id (TD-505, TD-5118).
            "external_import" if call_id.startswith("external-import:") else "tool"
        )
        self.refusals.append(_Refusal(tool=tool, code=str(code)))
        self.end_line()
        print(f"refused: {tool} ({code})", file=sys.stderr)

    def _complete(self, event: dict[str, Any]) -> TurnOutcome:
        self.finish_text()
        self.cost = float(event.get("cost") or 0.0)
        self.ending = event.get("outcome")
        self.card = event.get("card")
        self.needs = [need for need in event.get("needs") or [] if isinstance(need, dict)]
        # TD-5521: stderr, like the done-check's line; stdout stays the reply.
        self.before = [need for need in event.get("before") or [] if isinstance(need, dict)]
        self.not_run = event.get("not_run")
        line = card_line(event)
        if line is not None and self.output == "text":
            print(line, file=sys.stderr)
        if event.get("failed"):
            code = str(event.get("error_code") or "turn_failed")
            # TD-5530: the reason came as text of the reply before; it is no
            # part of the reply now, so it goes with the code.
            detail = str((event.get("failure") or {}).get("detail") or "")
            print(f"{code}: {detail}" if detail else code, file=sys.stderr)
            return self.outcome("error", code, detail or code)
        if event.get("error_code") == "hook_blocked":
            # A user_prompt hook refused the message itself (TD-5134).
            self.refusals.append(_Refusal(tool="user_prompt", code="hook_blocked"))
            print("refused: user_prompt (hook_blocked)", file=sys.stderr)
        refusals = (
            [r for r in self.refusals if r.code != "approval_denied"]
            if self.deny_and_continue
            else self.refusals
        )
        if refusals:
            listed = ", ".join(f"{r.tool} ({r.code})" for r in refusals)
            return self.outcome("refused", refusals[0].code, f"refused: {listed}")
        return self.outcome("success")


async def stream_turn(
    ws: Any,
    session_id: str,
    data_dir: Path | None = None,
    budget: float | None = None,
    *,
    output: Output = "text",
    content: str | None = None,
    run_permissions: bool = False,
    folder: str | None = None,
    deny_and_continue: bool = False,
) -> TurnOutcome:
    """Follow *session_id* until its turn completes, fails or needs approval.

    *content* is the message this run sent into a session that already
    existed: events before the ``user_turn`` carrying it (redacted as the
    daemon logs it; see :func:`is_sent_message`) belong to an earlier turn
    and are skipped. ``None`` (a session this run opened) takes every
    event of the session. *run_permissions* says this run sent some, so
    its ``user_turn`` must carry them back. *folder* is the workspace the
    run named, for the note that its session works in a worktree instead.
    """
    reader = _TurnReader(
        session_id,
        output,
        ours=content is None,
        content=content,
        permissions_sent=run_permissions,
        folder=folder,
        deny_and_continue=deny_and_continue,
    )
    deadline = time.monotonic() + _turn_timeout_secs(data_dir, budget)
    while time.monotonic() < deadline:
        remaining = max(0.1, deadline - time.monotonic())
        try:
            event = await _recv_event(ws, remaining)
        except TimeoutError:
            break
        outcome = await reader.feed(ws, event)
        if outcome is not None:
            return outcome
    reader.finish_text()
    if reader.trying:
        # The command gives up while the model server does not answer: nothing is
        # done once it is back.
        await _send(ws, {"type": "stop_turn", "session_id": session_id})
    message = "timed out waiting for turn_complete"
    print(message, file=sys.stderr)
    return reader.outcome("error", "timeout", message)
