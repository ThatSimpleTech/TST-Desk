"""Validator drift check — detect and report only (TD-4201, spec §12.6).

Every N autonomy turns (``check_every``, default 5) or on Class B this
turn, the validator answers the three intent-guardian questions. No
revert (TD-4202), no circuit breakers (TD-4203). Not a user turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import stat
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..git_raw import GitRawError, checked_git, filter_pins, run_git, temp_index
from ..git_safe import git_command
from ..logging import get_logger
from ..proc_lifecycle import finish_subprocess
from ..provider import ChatCompletionRequest, ChatMessage, ProviderError
from .checkpoint import auto_branch
from .judgment import CHECK_SYSTEM_PROMPT
from .ledger import DecisionLedger, format_entry
from .review_fit import fit_review_prompt, log_review_fit, review_budget, review_counter

if TYPE_CHECKING:
    from ..config import ModelConfig, TierConfig
    from ..cost import CostTracker
    from ..session import Session

log = get_logger("tstd.autonomy.supervisor")

_GIT_TIMEOUT = 30.0
NO_TEST_OUTPUT = "no test output"
_INSTRUCTIONS = (
    "You are the intent guardian for an autonomous run. "
    "Answer the three questions. Do not propose edits."
)
_QUESTIONS = (
    "1. Does the work still serve the objective? (YES/NO)",
    "2. Have the accumulated Class A decisions drifted from the stated intent? (YES/NO/DRIFT)",
    "3. Is progress real, or is it thrashing? (YES/NO/THRASHING)",
)
_JSON_HINT = (
    'Reply as JSON {"serves_objective": true|false, '
    '"class_a_drifted": true|false, "progress_real": true|false} '
    "or three YES/NO/DRIFT lines in order."
)
#: One answer line (TD-5520): its number, the question if it was repeated,
#: then the word. Text may follow after punctuation: "1. NO, it left the
#: objective". "No problem, it serves the objective" is not a no, and a wrong
#: no undoes work, so a word that runs on into a sentence is not an answer.
_LINE_ANSWER = re.compile(
    r"^[\s>*_`#-]*(?:(?P<number>\d+)\s*[.):]?[\s*_`]*)?(?:.*\?\s*(?:\([^)]*\))?[\s:*_`\-\u2013\u2014]*)?"
    r"(?P<word>YES|NO\s+DRIFT|NO|DRIFT(?:ED)?|THRASHING|TRUE|FALSE)\b[\s*_`]*"
    r"(?=[:,.;!(\u2013\u2014]|-\s|$)",
    re.IGNORECASE,
)
_TRUTHY = frozenset({"YES", "TRUE"})
_FALSY = frozenset({"NO", "FALSE", "NO DRIFT"})
_DRIFT = frozenset({"YES", "TRUE", "DRIFT", "DRIFTED"})
_NOT_PROGRESS = frozenset({"NO", "FALSE", "THRASHING"})

ClientFactory = Callable[["TierConfig"], Awaitable[Any]]


@dataclass(frozen=True)
class DriftCheckResult:
    """Parsed §12.6 answers. Detect and report only."""

    serves_objective: bool | None
    class_a_drifted: bool | None
    progress_real: bool | None
    drift_detected: bool
    raw: str
    unparseable: bool = False


def should_check(*, autonomy: bool, turns: int, class_b: bool, check_every: int) -> bool:
    """True when this finished turn is due a validator check."""
    del class_b  # Check on cadence instead of every Class B shell command.
    if not autonomy or turns < 1 or check_every < 1:
        return False
    return turns % check_every == 0


def parse_drift_answer(text: str) -> DriftCheckResult:
    """Parse JSON or three YES/NO/DRIFT lines.

    An empty or unparseable validator reply (e.g. a transient provider error)
    is ``unparseable=True`` without declaring drift, so an outage never
    reverts good commits. That is "not checked", not clean (TD-5520). One
    clear answer that says drift is drift, though another cannot be read.
    """
    parsed = _try_json(text) or _try_lines(text)
    if parsed is None:
        return DriftCheckResult(None, None, None, False, text, unparseable=True)
    serves, drifted, progress = parsed
    drift = serves is False or drifted is True or progress is False
    return DriftCheckResult(
        serves, drifted, progress, drift, text, unparseable=not drift and None in parsed
    )


def _coerce(value: object, truthy: frozenset[str], falsy: frozenset[str]) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        token = value.strip().upper()
        if token in truthy:
            return True
        if token in falsy:
            return False
    return None


def _try_json(text: str) -> tuple[bool | None, bool | None, bool | None] | None:
    blob = _json_object(text)
    if blob is None:
        return None
    return (
        _coerce(blob.get("serves_objective"), _TRUTHY, _FALSY),
        _coerce(blob.get("class_a_drifted"), _DRIFT, _FALSY),
        _coerce(blob.get("progress_real"), _TRUTHY, _NOT_PROGRESS),
    )


def _json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            stripped = "\n".join(lines[1:-1]).strip()
    try:
        data: object = json.loads(stripped)
    except json.JSONDecodeError:
        start, end = stripped.find("{"), stripped.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            data = json.loads(stripped[start : end + 1])
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


def _try_lines(text: str) -> tuple[bool | None, bool | None, bool | None] | None:
    found = [m for line in text.splitlines() if (m := _LINE_ANSWER.match(line))]
    numbered = {n: {_token(m) for m in found if m.group("number") == n} for n in ("1", "2", "3")}
    if any(numbered.values()):
        # None for a question with no answer, or answered both ways.
        tokens = [next(iter(t)) if len(t) == 1 else "" for t in numbered.values()]
    elif len(found) >= 3:
        tokens = [_token(m) for m in found]
    else:
        return None
    return (
        _coerce(tokens[0], _TRUTHY, _FALSY),
        _coerce(tokens[1], _DRIFT, _FALSY),
        _coerce(tokens[2], _TRUTHY, _NOT_PROGRESS),
    )


def _token(match: re.Match[str]) -> str:
    return " ".join(match.group("word").upper().split())


def attach_drift_check(
    session: Session,
    *,
    config: ModelConfig,
    client_for: ClientFactory,
    tracker: CostTracker,
) -> None:
    """Wire the validator client, its budget and ``check_every`` onto *session*."""
    from ..context.calibration import process_calibration_store
    from ..local_worker import effective_tier

    session.autonomy_check_every = config.autonomy.check_every
    session.autonomy_checked_at = session.autonomy_checked_at or time.time()
    tier = effective_tier(config, "validator", cu_heavy=False)
    session.autonomy_check_limit = (
        review_counter(process_calibration_store(), tier),
        review_budget(tier, config.autonomy.verify_max_prompt_tokens),
    )

    async def _call(prompt: str) -> str:
        return await invoke_validator(
            prompt, config=config, client_for=client_for, tracker=tracker, session=session
        )

    session.validator_call = _call


async def invoke_validator(
    prompt: str,
    *,
    config: ModelConfig,
    client_for: ClientFactory,
    tracker: CostTracker | None,
    session: Session,
) -> str:
    """Call the validator tier. Not a user turn — do not touch the router."""
    from ..local_worker import effective_tier

    tier_cfg = effective_tier(config, "validator", cu_heavy=False)
    client = await client_for(tier_cfg)
    resp = await client.chat_completion(
        ChatCompletionRequest(
            model=tier_cfg.require_slug(),
            messages=[
                ChatMessage(role="system", content=CHECK_SYSTEM_PROMPT),
                ChatMessage(role="user", content=prompt),
            ],
            max_tokens=tier_cfg.max_output_tokens,
            temperature=0.0,
            extra_body=tier_cfg.extra_body,
        )
    )
    if isinstance(resp, ProviderError):
        log.warning(
            "validator drift check provider error",
            extra={"extra_fields": {"session_id": session.id, "error": resp.message}},
        )
        return ""
    if resp.usage is not None and tracker is not None:
        tracker.record_off_turn("validator", resp.usage, tier_cfg)
        await session.event_log.add(tracker.emit_cost_update(session.id))
    return resp.message.content or ""


async def maybe_check_drift(session: Session) -> DriftCheckResult | None:
    """Run a check when due. Interactive sessions never check."""
    if not session.autonomy or session.charter is None or session.validator_call is None:
        return None
    if not should_check(
        autonomy=True,
        turns=session.autonomy_turns,
        class_b=session.autonomy_class_b,
        check_every=session.autonomy_check_every,
    ):
        return None
    checked_to = session.autonomy_last_check_sha, session.autonomy_ledger_seen
    checked_at = session.autonomy_checked_at
    result = await run_drift_check(session)
    if result.unparseable:
        # Nobody judged this span, so the next check covers it too (TD-5520).
        session.autonomy_last_check_sha, session.autonomy_ledger_seen = checked_to
        session.autonomy_checked_at = checked_at
    session.last_drift_check = result
    session.autonomy_class_b = False
    log.info(
        "drift check",
        extra={
            "extra_fields": {
                "session_id": session.id,
                "turn": session.autonomy_turns,
                "serves_objective": result.serves_objective,
                "class_a_drifted": result.class_a_drifted,
                "progress_real": result.progress_real,
                "drift_detected": result.drift_detected,
                "unparseable": result.unparseable,
            }
        },
    )
    return result


async def run_drift_check(session: Session) -> DriftCheckResult:
    """Assemble context, call the validator, parse. Fail closed on errors."""
    call = session.validator_call
    if call is None:
        return parse_drift_answer("")
    prompt = await assemble_check_prompt(session)
    try:
        raw = await call(prompt)
    except Exception:
        log.exception("validator drift check call failed")
        raw = ""
    return parse_drift_answer(raw)


async def assemble_check_prompt(session: Session) -> str:
    """Charter + live source_of_truth + diff + new ledger + tests.

    Held to the validator's budget as the review after a write is (TD-5579):
    the oldest changes go first, and the names of all of them stay.
    """
    charter = session.charter
    if charter is None:
        return _INSTRUCTIONS
    workspace = Path(session.workspace_path)
    sources = await asyncio.to_thread(
        _read_sources_sync, session.workspace_path, list(charter.source_of_truth)
    )
    looked_at = time.time()
    diff, tip = await _diff_since(session)
    if tip is not None:
        session.autonomy_last_check_sha = tip
        session.autonomy_checked_at = looked_at
    ledger = await asyncio.to_thread(_new_ledger, session)
    steering = await _tier_context(workspace)

    async def assemble(diff: str, tests: str) -> str:
        return "\n\n".join(
            [
                _INSTRUCTIONS,
                "## Charter\n" + _charter_text(charter),
                "## Source of truth\n" + sources,
                "## Diff\n" + diff,
                "## Ledger\n" + ledger,
                "## Tests\n" + tests,
                steering,
                "\n".join(_QUESTIONS),
                _JSON_HINT,
            ]
        )

    diffs = await asyncio.to_thread(_each_file, diff, workspace)
    tests = _test_output(session)
    if session.autonomy_check_limit is None:
        return await assemble("\n\n".join(diffs), tests)
    fitted = await fit_review_prompt(assemble, diffs, [tests], *session.autonomy_check_limit)
    log_review_fit(session.id, fitted)
    text, left_out = str(fitted.messages[0].content), fitted.material.note()
    return f"{text}\n\n{left_out}" if left_out else text


#: The lines of a new file that are shown; its name says the rest.
_NEW_FILE_LINES = 200
_FILE_DIFF = re.compile(r"^(?=diff --git )", re.MULTILINE)
_KINDS = (("\nnew file mode ", "new"), ("\ndeleted file mode ", "deleted"))


def _each_file(diff: str, workspace: Path) -> list[str]:
    """*diff* as one part for each file, the newest change last, then all their names."""
    parts: list[tuple[float, str]] = []
    names: list[str] = []
    for part in _FILE_DIFF.split(diff):
        if not part.strip():
            continue
        head, _, _ = part.partition("\n@@")
        name = head.partition("\n")[0].rpartition(" b/")[2].strip('"')
        kind = next((word for sign, word in _KINDS if sign in head), "changed")
        names.append(f"{kind}: {name}")
        lines = part.splitlines()
        if kind == "new" and len(lines) > _NEW_FILE_LINES:
            left = len(lines) - _NEW_FILE_LINES
            part = "\n".join([*lines[:_NEW_FILE_LINES], f"({left} later lines of this file)"])
        try:
            written = (workspace / name).stat().st_mtime
        except (OSError, ValueError):
            written = 0.0
        parts.append((written, part))
    parts.sort(key=lambda part: part[0])
    return [part for _, part in parts] + (["Files:\n" + "\n".join(names)] if names else [])


def _charter_text(charter: Any) -> str:
    done = "\n".join(f"- {item}" for item in charter.definition_of_done)
    truths = "\n".join(f"- {p}" for p in charter.source_of_truth) or "- (none)"
    stops = "\n".join(f"- {s}" for s in charter.stop_conditions) or "- (none)"
    return (
        f"objective: {charter.objective}\n"
        f"definition_of_done:\n{done}\n"
        f"source_of_truth:\n{truths}\n"
        f"stop_conditions:\n{stops}"
    )


def _read_sources_sync(workspace: str, paths: list[str]) -> str:
    """Re-read ``source_of_truth`` from disk. Skip paths that fail the wall."""
    # Local import: tools.boundary → tools package → dispatch → autonomy.
    from ..tools.boundary import PathGuard, RefusalError
    from .classifier import Boundary

    if not paths:
        return "(none)"
    guard = PathGuard(Boundary(workspace_root=Path(workspace).resolve()))
    parts: list[str] = []
    for raw in paths:
        try:
            target = guard.check_read(raw)
        except RefusalError:
            continue
        if not target.is_file():
            continue
        try:
            parts.append(f"### {raw}\n{target.read_text(encoding='utf-8')}")
        except (OSError, UnicodeDecodeError):
            continue
    return "\n\n".join(parts) if parts else "(none readable)"


def _new_ledger(session: Session) -> str:
    entries, unread = DecisionLedger(session.workspace_path).read_counted()
    new = entries[session.autonomy_ledger_seen :]
    session.autonomy_ledger_seen = len(entries)
    shown = [format_entry(entry) for entry in new] or ["(no new ledger entries)"]
    if unread:
        shown.append(f"({unread} of the ledger's entries could not be read and are not shown)")
    return "\n\n".join(shown)


def _test_output(session: Session) -> str:
    results = getattr(session.last_dod_poll, "results", None)
    if not results:
        return NO_TEST_OUTPUT
    lines: list[str] = []
    for item in results:
        mark = "GREEN" if item.green else "RED" if item.decided else "NOT CHECKED"
        lines.append(f"{mark} ({item.via}): {item.item}")
        if item.detail:
            lines.append(item.detail)
    return "\n".join(lines) if lines else NO_TEST_OUTPUT


async def _tier_context(workspace: Path) -> str:
    """The rules of the project that a validator is given."""
    from ..context.tier import assemble_for_tier

    try:
        ctx = await assemble_for_tier("validator", workspace_path=workspace)
    except Exception:
        log.exception("validator tier assemble failed")
        return ""
    return ctx.text


async def _diff_since(session: Session) -> tuple[str, str | None]:
    """What changed since the last check, else since the run's branch began.

    New files are in it (TD-5579): those the run's branch holds, and those a
    command made since then. The user's index knows neither, and a plain
    ``git diff`` showed the first as deleted.
    """
    workspace = Path(session.workspace_path)
    branch: str | None = None
    if session.charter is not None:
        try:
            branch = auto_branch(session.charter.slug)
        except ValueError:
            branch = None
    since = session.autonomy_last_check_sha or await _run_start(workspace, branch)
    tip = await _resolve_sha(workspace, branch)
    if since is None:
        return "", tip
    # A plain patch: diff.external and textconv drivers are commands a
    # config file names, and their output is not a patch anyway (TD-5108).
    # Reading the working tree runs clean filters, so every configured
    # filter driver is switched off for this call (TD-5157). A submodule
    # shows only as its commit: a dirty check would run git inside it
    # under its own config (filters the pins do not name), and an inline
    # submodule diff would run its diff.external.
    from ..tools.shell import sanitized_env

    env = sanitized_env()
    try:
        pins = await filter_pins(workspace, env)
        with temp_index("tstd-check-index-") as index:
            await _fill_index(workspace, index, tip or since, session.autonomy_checked_at, env)
            out = await checked_git(
                workspace,
                *pins,
                "-c",
                "core.quotePath=false",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=dirty",
                "--submodule=short",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                "--relative",
                since,
                env={**env, "GIT_INDEX_FILE": index},
                timeout=_GIT_TIMEOUT,
            )
    except (GitRawError, OSError, TimeoutError):
        # No diff, and no new watermark: the next check covers these edits.
        log.warning("no diff for the drift check", exc_info=True)
        return "", None
    return out.decode("utf-8", errors="replace"), tip


async def _fill_index(
    workspace: Path, index: str, tip: str, checked_at: float, env: dict[str, str]
) -> None:
    """Fill the throwaway *index* with *tip* and the names of files made since *checked_at*."""
    _rc, own, _err = await run_git(workspace, "rev-parse", "--git-path", "index", env=env)
    env = {**env, "GIT_INDEX_FILE": index}
    with contextlib.suppress(OSError):
        # What it knows of unchanged files saves reading each of them again.
        await asyncio.to_thread(shutil.copyfile, workspace / os.fsdecode(own.strip()), index)
    await checked_git(workspace, "read-tree", "--reset", tip, env=env)
    listed = await checked_git(
        workspace, "ls-files", "-z", "--others", "--exclude-standard", env=env
    )
    names = [os.fsdecode(name) for name in listed.split(b"\0") if name]
    made = await asyncio.to_thread(_made_since, workspace, names, checked_at)
    if made:
        await checked_git(
            workspace,
            "--literal-pathspecs",
            "add",
            "--intent-to-add",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            env=env,
            stdin=b"\0".join(os.fsencode(name) for name in made),
        )


#: So much older than it is may a file look: its time goes in ticks, on Windows of 16 ms
#: (as ``file_wait.py``, e4eced7b).
_TICK_SECS = 0.02


def _made_since(workspace: Path, names: list[str], checked_at: float) -> list[str]:
    """Those of *names* that are files made or changed after *checked_at*."""
    made: list[str] = []
    for name in names:
        try:
            found = (workspace / name).lstat()
        except OSError:
            continue
        if (
            stat.S_ISREG(found.st_mode)
            and max(found.st_mtime, found.st_ctime) >= checked_at - _TICK_SECS
        ):
            made.append(name)
    return made


async def _run_start(workspace: Path, branch: str | None) -> str | None:
    """The commit that the run's branch began at, else HEAD."""
    if branch:
        rc, out = await _git(workspace, "merge-base", "HEAD", f"refs/heads/{branch}")
        if rc == 0 and out.strip():
            return out.strip()
    return await _resolve_sha(workspace, None)


async def _resolve_sha(workspace: Path, branch: str | None) -> str | None:
    if branch:
        rc, out = await _git(workspace, "rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        if rc == 0 and out.strip():
            return out.strip()
    rc, out = await _git(workspace, "rev-parse", "--verify", "-q", "HEAD")
    return out.strip() if rc == 0 and out.strip() else None


async def _git(workspace: Path, *args: str) -> tuple[int, str]:
    from ..tools.shell import sanitized_env

    try:
        proc = await asyncio.create_subprocess_exec(
            *git_command("-C", str(workspace), *args),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=sanitized_env(),
        )
    except OSError:
        return 1, ""
    try:
        out_b, _err = await finish_subprocess(proc, timeout=_GIT_TIMEOUT)
    except TimeoutError:
        return 1, ""
    rc = proc.returncode if proc.returncode is not None else 1
    return rc, out_b.decode("utf-8", errors="replace")
