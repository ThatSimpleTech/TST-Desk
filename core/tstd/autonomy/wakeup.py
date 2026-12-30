"""Wake-up summary for an unattended run (TD-4303).

When autonomy stops — definition of done, nothing left but what waits for the
person, a cap, or a ``breaker:`` trip — the session log and the notify channel get
the same summary: what changed, a ledger excerpt, what was refused, the steps that
wait, and the auto branch.
Interactive sessions never emit this event.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ..git_safe import git_command
from ..logging import get_logger, redact_secrets
from ..protocol import AutonomySummary, DaemonEvent
from ..steering_proposals import pending_paths
from .checkpoint import auto_branch
from .kept import forget_run, run_over
from .ledger import DecisionLedger, format_entry

if TYPE_CHECKING:
    from ..session import Session
    from .kept import KeptRun

log = get_logger("tstd.autonomy.wakeup")

LEDGER_RELATIVE_PATH = ".tst/autonomy/DECISIONS.md"
LEDGER_EXCERPT_CAP = 2000
CHANGED_PATH_CAP = 80
REFUSAL_CAP = 20
_GIT_TIMEOUT = 30.0
_LEDGER_ENTRIES = 3
_WAITS = "The run is waiting for you"


async def deliver_wakeup(session: Session) -> None:
    """Emit ``autonomy_summary`` and notify, if this stop should wake the user.

    No-op for interactive sessions and for stop reasons ``should_notify``
    rejects. The notify callback still receives a single string — the
    formatted summary — so slack/ntfy/discord/telegram keep ``send(config, message)``.
    """
    from .runner import should_notify

    if not session.autonomy:
        return
    reason = session.autonomy_stop_reason
    stored: DaemonEvent | None = None
    if reason is not None and should_notify(reason):
        stored = await session.event_log.add(await build_wakeup_summary(session))
    if reason is not None:
        # The chat says it: a restart from here on does not take the run up again (TD-5587).
        await run_over(session)
    if isinstance(stored, AutonomySummary) and session.autonomy_notify is not None:
        await session.autonomy_notify(format_notify_text(stored))


async def tell_cannot_go_on(
    session: Session, kept: KeptRun, why: str, notify: Callable[[str], Awaitable[None]]
) -> None:
    """A run that a stop of TST Desk cut is over, and *why*: said as each end of a run is
    (TD-5587). *session* is an ordinary chat by now."""
    from .runner import CANNOT_GO_ON

    kept.put_back(session)
    session.charter, session.autonomy_stop_reason = kept.charter, f"{CANNOT_GO_ON}: {why}"
    try:
        summary = await build_wakeup_summary(session)
    finally:
        session.charter = session.autonomy_stop_reason = None
    stored = await session.event_log.add(summary)
    await forget_run(session)
    if isinstance(stored, AutonomySummary):
        await notify(format_notify_text(stored))


async def build_wakeup_summary(session: Session) -> AutonomySummary:
    """Assemble the wake-up event for *session*. Does not emit or notify."""
    reason = redact_secrets(session.autonomy_stop_reason or "")
    branch = _branch_name(session)
    workspace = Path(session.workspace_path)
    changed, excerpt = await asyncio.gather(
        asyncio.to_thread(_changed_paths, workspace, branch),
        asyncio.to_thread(_ledger_excerpt, workspace),
    )
    return AutonomySummary(
        session_id=session.id,
        reason=reason,
        branch=branch,
        ledger_path=LEDGER_RELATIVE_PATH,
        changed=changed,
        refusals=_refusals(session),
        waiting=_waiting(session),
        ledger_excerpt=redact_secrets(excerpt),
        steering_proposals=pending_paths(session),
        seq=1,
    )


def format_notify_text(summary: AutonomySummary) -> str:
    """Human body for slack/ntfy — richer than a one-line stop reason."""
    from .breakers import ABOUT_PROGRESS
    from .runner import DOD_MET

    prefix = "Autonomy complete" if summary.reason == DOD_MET else "Autonomy stopped"
    # How the work got on is a guess, and no news to anybody outside.
    guess = summary.reason.startswith(ABOUT_PROGRESS)
    lines = [
        f"{prefix}: {_WAITS if guess else summary.reason}",
        "",
        f"Branch: {summary.branch or '(none)'}",
        f"Ledger: {summary.ledger_path}",
        "",
        "Changed:",
    ]
    if summary.changed:
        lines.extend(f"- {path}" for path in summary.changed)
    else:
        lines.append("- (none)")
    if summary.waiting:
        lines.append("")
        lines.append("Waits for you:")
        lines.extend(f"- {item}" for item in summary.waiting)
    lines.append("")
    lines.append("Refused, because only you can allow it:")
    if summary.refusals:
        lines.extend(f"- {item}" for item in summary.refusals)
    else:
        lines.append("- (none)")
    if summary.steering_proposals:
        # TD-5140: parked for the user; the run never accepts one.
        lines.append("")
        lines.append("Steering edits waiting for you:")
        lines.extend(f"- {item}" for item in summary.steering_proposals)
    lines.append("")
    lines.append("Ledger excerpt:")
    lines.append(summary.ledger_excerpt or "(none)")
    return "\n".join(lines)


def _branch_name(session: Session) -> str:
    charter = session.charter
    if charter is None:
        return ""
    try:
        return auto_branch(charter.slug)
    except ValueError:
        return ""


def _refusals(session: Session) -> list[str]:
    return _named(session.autonomy_refusals)


def _waiting(session: Session) -> list[str]:
    """The steps of the run's list that wait for the person, each with its reason, or what
    it asks them for (TD-5607)."""
    from ..turn_outcome import blocked_reason

    return _named(
        [
            f"{item.content}: {why}" if (why := blocked_reason(item)) else item.content
            for item in session.task_list
            if item.status == "blocked"
        ]
    )


def _named(items: Sequence[str]) -> list[str]:
    more = len(items) - REFUSAL_CAP
    named = [redact_secrets(item) for item in items[:REFUSAL_CAP]]
    return [*named, *([f"and {more} more"] if more > 0 else [])]


def _ledger_excerpt(workspace: Path) -> str:
    try:
        entries = DecisionLedger(workspace).read()
    except (OSError, ValueError):
        return ""
    if not entries:
        return ""
    text = "\n\n".join(format_entry(entry) for entry in entries[-_LEDGER_ENTRIES:])
    if len(text) > LEDGER_EXCERPT_CAP:
        return text[: LEDGER_EXCERPT_CAP - 1] + "…"
    return text


def _changed_paths(workspace: Path, branch: str) -> list[str]:
    """Paths that differ on *branch* vs the merge-base with the default branch."""
    from ..tools.shell import sanitized_env

    if not branch:
        return []
    env = sanitized_env()
    for var in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_COMMON_DIR",
    ):
        env.pop(var, None)
    rc, _out = _git(workspace, env, "rev-parse", "--verify", "-q", f"refs/heads/{branch}")
    if rc != 0:
        return []
    default = _default_branch(workspace, env)
    if default is None:
        return []
    rc, base = _git(workspace, env, "merge-base", default, branch)
    merge_base = base.strip()
    if rc != 0 or not merge_base:
        return []
    rc, out = _git(workspace, env, "diff", "--name-only", f"{merge_base}...{branch}")
    if rc != 0:
        return []
    paths = [line.strip() for line in out.splitlines() if line.strip()]
    return paths[:CHANGED_PATH_CAP]


def _default_branch(workspace: Path, env: dict[str, str]) -> str | None:
    for name in ("main", "master"):
        rc, _out = _git(workspace, env, "rev-parse", "--verify", "-q", f"refs/heads/{name}")
        if rc == 0:
            return name
    rc, out = _git(workspace, env, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    ref = out.strip()
    if rc == 0 and ref:
        return ref.removeprefix("refs/remotes/")
    return None


def _git(workspace: Path, env: dict[str, str], *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            git_command("-C", str(workspace), *args),
            capture_output=True,
            text=True,
            env=env,
            timeout=_GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return proc.returncode, proc.stdout
