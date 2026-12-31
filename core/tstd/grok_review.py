"""Review rounds for Grok ACP chats (TD-5604).

Grok runs its own tool loop inside ``grok agent stdio``, without TST Desk's
``task_list`` tool or per-call tool policy. After a turn that changed project
files (seen through :class:`tstd.work_points.WorkPoints`), TST Desk sends the
review follow-up prompt up to ``loop.review_rounds`` times until Grok answers
``Goal: met`` without further changes, never stopping early for want of
progress. Replies are filtered through :mod:`tstd.quiet_reply` so progress and
goal lines stay out of shown chat (TD-5607).
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from .before_files import CHANGED, COMPARE, FOLDER, _made_anew, _may_lie_there
from .clip_text import one_line
from .config import LoopReview
from .file_changes import not_there
from .goal_end import (
    _GO_AHEAD,
    MET_BUT_NOT_DONE,
    MET_BUT_NOT_FOUND,
    NAMED_NOT_DONE,
    STILL_MISSING,
    GoalSaid,
    _answer,
    met_without,
    read_goal,
    saved_files,
)
from .named_secrets import without_named_secrets
from .result_files import result_files, said_in, told_before
from .scratch import SCRATCH_PARTS
from .todo_notes import _NOTHING_AGAIN, _WHAT_FIRST, MADE_UP, NOT_TWICE, NOTE_PREFIX
from .turn_card import file_name
from .undo_steps import OWN
from .undo_store import Change
from .work_checks import named_files
from .work_points import WorkPoints, ignored_by_git

if TYPE_CHECKING:
    from .session import Session

#: Same name limits as ``before_files.py`` (TD-5600).
_NAMED, _CHARS = 20, 600
_HOW = {"added": " (new)", "removed": " (removed)", "changed": ""}
_HOW_LATER = {"added": "added", "changed": "changed", "removed": "deleted"}

_GROK_WHOLE = (
    "1. Judge the whole of it before any part:\n"
    "- Visual (a picture, an app or web screen, a 3D scene, slides or a laid-out page): take a "
    "fresh screenshot of the view a person opens on, as it opens, once it is drawn, at 1280x720 "
    "and on a large screen, a website also at phone size, unless the request names a size. Compare "
    "it with your last one of that view, if there is one. Ask what is weakest about it as a "
    "picture: composition, light and colour, depth, and everything around the main subject. The "
    "surroundings count even where the request does not spell them out.\n"
    "- App or website: do the main thing from the first screen to the end.\n"
    "- Report: read it as its reader, top to bottom. Does the conclusion follow? Which open number "
    "could turn it?\n"
    "- Code: read all changes as one and call it as it is really called.\n"
    "Fix each change that would make it clearly better first; after each one, look at the same "
    "place again and keep the better version. Then do steps 2 to 4 in this same round. If the "
    "request was only a small change to something that exists, make no such changes: only see "
    "whether it fits the rest.\n"
)

_GROK_PUNCH_STEPS = (
    f"look at the whole, then go through the user's request as a punch list. {_NOTHING_AGAIN}.\n"
    + _GROK_WHOLE
    + "2. Re-read the user's request. Check every concrete thing it names (a part, a detail, a "
    "placement, what rests on what) so nothing named is dropped.\n"
    "3. Check the work as it is now, with fresh results. Use the checks that fit the work:\n"
    "- Visual, UI or 3D: fresh screenshots, then close-ups of each named part from several "
    "angles, compared with your earlier screenshots. For 3D, also script the scene to report "
    "gaps and contacts between objects (bounding boxes): what should rest on or attach to "
    "something must touch it, and what should not intersect must not. Look closely at any "
    "shape meant to look natural.\n"
    "- Code: run the tests that cover each change.\n"
    "- App: launch it, use each flow and read its output.\n"
    "- Anything else: look at the result, with a real check if that changes nothing.\n"
    f"4. Fix every problem you find. {_WHAT_FIRST}\n"
)


def grok_review_note(
    round_num: int,
    review: LoopReview,
    *,
    changed: str = "",
    compares: bool = True,
    sent_on: bool = False,
    replied: bool = True,
) -> str:
    """The review follow-up prompt sent to Grok after a turn or round that changed files."""
    if review == "basic":
        body = (
            f"{NOTE_PREFIX} Review round {round_num}: before you finish:\n"
            "1. Check the work as it is now. Actually run the tests, take fresh "
            "screenshots or rerun the experiment; do not rely on earlier results. "
            f"{_NOTHING_AGAIN}.\n"
            "2. Compare what you see with the user's request, point by point.\n"
            "3. Fix every problem you find.\n"
            "If this round finds nothing to fix, end the turn."
        )
    else:
        body = (
            f"{NOTE_PREFIX} Review round {round_num}: before you finish, {_GROK_PUNCH_STEPS}"
            "If this round finds nothing to fix and nothing that would make the whole clearly "
            "better, end the turn."
        )
    if changed:
        body = f"{body}\n\n{changed}"
    if not compares:
        return (
            f"{body}\nTell the user only what is different since your last reply, "
            "and what does not work."
        )
    return (
        f"{body}\nBefore you end the turn, compare the work as it is now with the user's request. "
        f"{_GO_AHEAD}\n{_answer(sent_on, replied=replied)}"
    )


def grok_end_check_note(review: LoopReview) -> str:
    """Single end-check prompt when ``loop.enforcement == 'end_check'``."""
    if review == "basic":
        return (
            f"{NOTE_PREFIX} Before you finish, check the work once against the user's request: "
            f"check the work as it is now and compare the result with the request, "
            f"but {NOT_TWICE}. Fix what falls short, then give your final reply: what you made or "
            "found, and what does not work or is missing."
        )
    return (
        f"{NOTE_PREFIX} Before you finish, check the work once: {_GROK_PUNCH_STEPS}"
        f"Then give your final reply: what you made or found, {MADE_UP}, and what does not work "
        "or is missing."
    )


def grok_not_met_note(
    round_num: int,
    what: str,
    *,
    sent_on: bool = False,
    replied: bool = True,
) -> str:
    """Follow-up when Grok replied ``Goal: not met, <what>`` and review rounds remain."""
    missing = what or STILL_MISSING
    return (
        f"{NOTE_PREFIX} Review round {round_num}: the goal is not met yet. "
        f"Still missing: {missing}. Do what is missing now, then check the work as it is now. "
        f"{_GO_AHEAD}\n{_answer(sent_on, replied=replied)}"
    )


def grok_ask_again_note(*, sent_on: bool = False, replied: bool = True) -> str:
    """Follow-up when Grok ended a review round without a ``Goal:`` line."""
    return (
        f"{NOTE_PREFIX} Your reply does not say whether the goal is met. Compare the work as it "
        f"is now with the user's request.\n{_answer(sent_on, replied=replied)}"
    )


def grok_met_but_note(said: GoalSaid, *, not_done: str | None = None) -> str:
    """Follow-up when Grok said ``Goal: met`` alongside missing files or a 'Not done' part."""
    what = said.what or not_done or ""
    if said.gone:
        return MET_BUT_NOT_FOUND.format(what=what, gone=said.gone)
    return MET_BUT_NOT_DONE.format(what=what)


def grok_named_not_done_note(what: str) -> str:
    """Follow-up when Grok named unfinished work without a ``Goal:`` line."""
    return NAMED_NOT_DONE.format(what=what)


async def read_grok_goal(session: Session, reply: str) -> GoalSaid | None:
    """Parse the ``Goal:`` line of *reply* and verify any files named on a ``Goal: met`` line."""
    said = read_goal(reply)
    files = saved_files(reply) if said == GoalSaid("met") else []
    if not files or not session.workspace_path:
        return said
    root = Path(session.workspace_path)
    gone = await asyncio.to_thread(not_there, files, root)
    return met_without(reply, gone) if gone else said


async def work_changes(
    session: Session,
    points: WorkPoints,
    before: str | None,
    after: str | None,
) -> list[Change]:
    """Non-ignored project file changes made by this chat between *before* and *after*."""
    changes = await points.changed(before, after)
    if not changes:
        return []
    own = [
        change
        for change in changes
        if change.kind != "folder" and not OWN.isdisjoint(change.parts or (change.by,))
    ]
    if not own or not session.workspace_path:
        return own
    ignored = await asyncio.to_thread(
        ignored_by_git, [change.path for change in own], session.workspace_path
    )
    return [change for change in own if change.path not in ignored]


async def grok_before_text(
    session: Session,
    points: WorkPoints,
    prev_point: str | None,
    cur_point: str | None,
) -> str:
    """Describe files changed since the previous review round and lay out older versions."""
    if prev_point is None or cur_point is None or not session.workspace_path:
        return ""
    changes = await work_changes(session, points, prev_point, cur_point)
    if not changes:
        return ""
    names = [f"{change.path}{_HOW[change.how]}" for change in changes]
    text = CHANGED.format(files=named_files(names, _CHARS, most=_NAMED))
    older = [change.path for change in changes if _may_lie_there(change)]
    if not older:
        return text
    top = Path(session.workspace_path)
    folder = await asyncio.to_thread(_made_anew, session.scratch_path, top)
    if folder is None or not await points.lay_out(prev_point, older, folder):
        return text
    shown = "/".join((*SCRATCH_PARTS, session.scratch_id, FOLDER))
    return text + COMPARE.format(folder=shown)


async def grok_first_version(
    session: Session,
    changes: Sequence[Change],
    turn_seq: int,
) -> list[str]:
    """Result files to announce once on ``review_started`` round 1 (TD-5600)."""
    events = session.event_log.all_events
    if not session.workspace_path or told_before(events, session.work_goal, goes_on=False):
        return []
    root = Path(session.workspace_path)
    there = [change.path for change in changes if change.kind == "file" and change.how != "removed"]
    if not there:
        return []
    since = [event for event in events if event.seq >= turn_seq]
    reply = said_in(since)
    ignored = partial(ignored_by_git, folder=str(root))
    return await asyncio.to_thread(
        result_files, there, root, session.work_goal, [], ignored=ignored, reply=reply
    )


async def grok_changed_later(
    session: Session,
    points: WorkPoints,
    first_point: str | None,
    now_point: str | None,
) -> str | None:
    """Card sentence for 'Good enough, stop here' naming files changed after the first version."""
    later = await work_changes(session, points, first_point, now_point)
    if len(later) > 1:
        return f"{len(later)} files were changed after the first version."
    if len(later) == 1:
        name = without_named_secrets(file_name(later[0].path))
        return f"{name} was {_HOW_LATER[later[0].how]} after the first version."
    return None


def need_text(text: str) -> str:
    """Clamp a ``TurnNeed.text`` value safely after scrubbing secrets."""
    return one_line(text, 200)


def need_reason(text: str) -> str | None:
    """Clamp a ``TurnNeed.reason`` value safely after scrubbing secrets."""
    cleaned = one_line(text, 500)
    return cleaned or None


__all__ = [
    "grok_ask_again_note",
    "grok_before_text",
    "grok_changed_later",
    "grok_end_check_note",
    "grok_first_version",
    "grok_met_but_note",
    "grok_named_not_done_note",
    "grok_not_met_note",
    "grok_review_note",
    "need_reason",
    "need_text",
    "read_grok_goal",
    "work_changes",
]
