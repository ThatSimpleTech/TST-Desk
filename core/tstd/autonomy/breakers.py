"""Circuit breakers for unattended runs (TD-4203, spec §12.7).

These are fault reports, not permission requests: a trip sets
``session.autonomy_stop_reason`` and the scheduler notifies. Interactive
sessions never record and never trip. Spend/wall-clock caps stop elsewhere —
this module does not rewrite those reasons.

How far the work is stops nothing (TD-5593). It is weighed here in silence: what
comes of it is a private note to the agent, and nothing of it reaches the chat, a
card, a notice or an alert.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..logging import get_logger
from .judgment import JudgmentBackend, JudgmentKind, JudgmentQuestion
from .verify import WRITE_TOOLS

log = get_logger("tstd.breakers")

if TYPE_CHECKING:
    from ..session import Session

TESTS_RED = "breaker:tests_red"
FILE_THRASH = "breaker:file_thrash"
TOOL_LOOP = "breaker:tool_loop"
#: How these stops and the one for drift begin. They say how the work got on, so no alert
#: and no message carries them.
ABOUT_PROGRESS = "breaker:"

DEFAULT_TESTS_RED_N = 3
DEFAULT_FILE_THRASH_N = 15
DEFAULT_NO_DOD_PROGRESS_N = 6
DEFAULT_TOOL_LOOP_N = 3
DEFAULT_SEMANTIC_NO_PROGRESS_N = 3

_TESTS_RED_RE = re.compile(r"tests\s+red\s+for\s+(\d+)", re.IGNORECASE)
_FILE_THRASH_RE = re.compile(r"same\s+file\s+(?:modified|thrashed)\s+(\d+)", re.IGNORECASE)
_NO_PROGRESS_RE = re.compile(r"no\s+(?:measurable\s+)?progress.*?(\d+)", re.IGNORECASE)
_TOOL_LOOP_RE = re.compile(
    r"(?:identical\s+tool|tool[- ]call\s+loop|tool\s+loop).*?(\d+)",
    re.IGNORECASE,
)

#: What the agent reads, and nobody else, when the same lines stay red step after step.
SAME_LINES_RED = (
    "No further line of the definition of done has turned green in the last {steps} steps. Work "
    "another way than so far on what is red, or take up another line of it."
)
#: The same when the model that looks at the last steps says that they lead nowhere.
STEPS_LEAD_NOWHERE = (
    "A look at the last {steps} steps says that they led no closer to the objective. Find out "
    "what holds the work up, and go about it another way."
)


@dataclass(frozen=True)
class BreakerLimits:
    """N for each breaker. Charter ``stop_conditions`` override defaults.

    ``no_dod_progress`` trips nothing: after so many steps the agent gets a note.
    """

    tests_red: int
    file_thrash: int
    no_dod_progress: int
    tool_loop: int


def limits_for(session: Session) -> BreakerLimits:
    """Resolve N from charter prose, else the spec/charter defaults."""
    tests_red = DEFAULT_TESTS_RED_N
    file_thrash = DEFAULT_FILE_THRASH_N
    no_dod_progress = DEFAULT_NO_DOD_PROGRESS_N
    tool_loop = DEFAULT_TOOL_LOOP_N
    charter = session.charter
    if charter is None:
        return BreakerLimits(tests_red, file_thrash, no_dod_progress, tool_loop)
    for line in charter.stop_conditions:
        matched = _TESTS_RED_RE.search(line)
        if matched:
            tests_red = max(1, int(matched.group(1)))
        matched = _FILE_THRASH_RE.search(line)
        if matched:
            file_thrash = max(1, int(matched.group(1)))
        matched = _NO_PROGRESS_RE.search(line)
        if matched:
            no_dod_progress = max(1, int(matched.group(1)))
        matched = _TOOL_LOOP_RE.search(line)
        if matched:
            tool_loop = max(1, int(matched.group(1)))
    return BreakerLimits(tests_red, file_thrash, no_dod_progress, tool_loop)


def record_tool_round(session: Session, items: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
    """Fingerprint this dispatch batch; increment the identical-round streak."""
    if not session.autonomy or not items:
        return
    fingerprint = tuple((name, _canonical_args(args)) for name, args in items)
    if fingerprint == session.last_tool_fingerprint:
        session.tool_loop_streak += 1
    else:
        session.tool_loop_streak = 1
    session.last_tool_fingerprint = fingerprint


def record_file_write(session: Session, path: str) -> None:
    """Count a successful workspace write toward the thrash breaker."""
    if not session.autonomy:
        return
    rel = _relative_path(session, path)
    if rel is None:
        return
    session.file_write_counts[rel] = session.file_write_counts.get(rel, 0) + 1


def record_autonomy_round(
    session: Session,
    items: Sequence[tuple[str, str, Mapping[str, Any]]],
    results: Sequence[Any],
) -> None:
    """Loop hook: one dispatch batch's fingerprint and successful writes."""
    if not session.autonomy:
        return
    record_tool_round(session, [(name, args) for _call_id, name, args in items])
    by_id = {item[0]: item for item in items}
    written_this_round: set[str] = set()
    for result in results:
        if getattr(result, "status", None) != "success":
            continue
        name = getattr(result, "name", "")
        if name not in WRITE_TOOLS:
            continue
        item = by_id.get(getattr(result, "tool_call_id", ""))
        args: Mapping[str, Any] = item[2] if item is not None else {}
        path = args.get("path")
        if isinstance(path, str) and path.strip():
            rel = _relative_path(session, path)
            if rel is not None and rel not in written_this_round:
                written_this_round.add(rel)
                record_file_write(session, path)


def maybe_trip(session: Session) -> str | None:
    """Return a ``breaker:`` reason after this turn, or ``None`` to continue.

    Updates DoD streaks from ``last_dod_poll`` once per autonomy turn.
    Interactive sessions always return ``None``.
    """
    if not session.autonomy:
        return None
    _ingest_dod_poll(session)
    limits = limits_for(session)
    if session.red_dod_streak >= limits.tests_red:
        return TESTS_RED
    if any(count >= limits.file_thrash for count in session.file_write_counts.values()):
        return FILE_THRASH
    if session.tool_loop_streak >= limits.tool_loop:
        return TOOL_LOOP
    return None


def same_lines_red(session: Session) -> str:
    """The private note after as many steps with no further green line as the limit has, and
    the count starts again; empty else. It stops nothing (TD-5593)."""
    if not session.autonomy:
        return ""
    steps = session.no_dod_progress_streak
    if steps < limits_for(session).no_dod_progress:
        return ""
    session.no_dod_progress_streak = 0
    log.info("steps with no further green line", extra=_fields(session, steps))
    return SAME_LINES_RED.format(steps=steps)


def _fields(session: Session, steps: int) -> dict[str, Any]:
    return {"extra_fields": {"session_id": session.id, "steps": steps}}


def _ingest_dod_poll(session: Session) -> None:
    """Fold this turn's poll into the red / no-progress / thrash counters."""
    if session._breaker_seen_turn == session.autonomy_turns:
        return
    session._breaker_seen_turn = session.autonomy_turns
    poll = session.last_dod_poll
    if poll is None:
        return
    greens = _green_count(poll)
    if getattr(poll, "all_green", False):
        session.red_dod_streak = 0
        session.no_dod_progress_streak = 0
        session.file_write_counts.clear()
    else:
        if greens == 0:
            session.red_dod_streak += 1
        else:
            session.red_dod_streak = 0
        previous = session.last_dod_green_count
        if previous is None:
            # First turn establishes the baseline; don't penalize turn 1 as no-progress.
            session.no_dod_progress_streak = 0
        elif greens > previous:
            session.no_dod_progress_streak = 0
            session.file_write_counts.clear()
        else:
            session.no_dod_progress_streak += 1
    session.last_dod_green_count = greens


def _green_count(poll: object) -> int:
    results = getattr(poll, "results", ())
    return sum(1 for item in results if getattr(item, "green", False))


# ── A look at the last steps (TD-710, dev build) ───────────────────────
#
# The counters cannot see a run that keeps *changing* things — clicking,
# scrolling, navigating — without approaching the objective.  This asks the
# judgment seam, once per autonomy turn, whether the recent activity made
# measurable progress.  It was a breaker; since TD-5593 its "no" is a private
# note to the agent and stops nothing.  It is inert without a backend, on a
# failed or low-confidence judgment, and for interactive sessions.

_SEMANTIC_INSTRUCTION = (
    "An unattended agent run is in progress. Judge whether the recent activity "
    "made measurable progress toward the objective. Answer no when the run is "
    "spinning — acting repeatedly without approaching the objective."
)


async def look_at_last_steps(
    session: Session,
    backend: JudgmentBackend | None,
    *,
    threshold: float = 0.6,
    limit: int = DEFAULT_SEMANTIC_NO_PROGRESS_N,
) -> str:
    """The private note after *limit* steps in a row that led nowhere; empty else.

    The count starts again with the note.  A judgment that cannot be made says nothing.
    """
    if not session.autonomy or backend is None:
        return ""
    charter = session.charter
    if charter is None:
        return ""
    question = JudgmentQuestion(
        kind=JudgmentKind.NOUL,
        instructions=_SEMANTIC_INSTRUCTION,
        state=(
            ("Objective", charter.objective),
            ("Recent activity", _recent_activity(session)),
            ("Finished turns", str(session.autonomy_turns)),
        ),
        question_id="semantic-progress",
    )
    try:
        judgment = await backend.judge(question)
    except Exception:  # connectors should not raise; inert if one does
        log.exception("the look at the last steps raised; the run goes on")
        return ""
    if not judgment.ok or judgment.confidence < threshold:
        return ""
    if judgment.label == "no":
        session.semantic_no_progress_streak += 1
    else:
        session.semantic_no_progress_streak = 0
    steps = session.semantic_no_progress_streak
    if steps < limit:
        return ""
    session.semantic_no_progress_streak = 0
    log.info("the last steps led nowhere", extra=_fields(session, steps))
    return STEPS_LEAD_NOWHERE.format(steps=steps)


def _recent_activity(session: Session) -> str:
    """A compact text summary of the run's recent motion, for the judgment."""
    parts: list[str] = []
    if session.last_tool_fingerprint:
        names = ", ".join(name for name, _ in session.last_tool_fingerprint)
        parts.append(f"last tool batch: {names} (repeated {session.tool_loop_streak}x)")
    if session.file_write_counts:
        top = sorted(session.file_write_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
        parts.append("files written: " + ", ".join(f"{path} ({n}x)" for path, n in top))
    poll = session.last_dod_poll
    if poll is not None:
        parts.append(f"definition-of-done greens: {_green_count(poll)}")
    return "; ".join(parts) if parts else "(no tool activity yet)"


def _canonical_args(args: Mapping[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, default=str)


def _relative_path(session: Session, raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    path = Path(text)
    if path.is_absolute():
        root = Path(session.workspace_path).resolve()
        try:
            return path.resolve().relative_to(root).as_posix()
        except ValueError:
            return None
    return path.as_posix()
