// The todo loop's steps on the reply they belong to (TD-5459). The daemon
// sends a `todo_loop` event each time it asks for a list, sends the model
// back to an open item, or starts or ends a review round (before TD-5580 also
// when it paused the turn), and when the agent writes or changes its goal
// (TD-5466). A `goal_check` event is the agent's answer about a step, an item
// or the whole work against that goal.

import type { GoalNote, TodoNote } from "./chat-message";
import type { GoalCheck, TodoLoop } from "./protocol";

export function todoFromEvent(event: TodoLoop): TodoNote {
  return {
    kind: event.kind,
    round: event.round ?? 0,
    openItems: event.open_items ?? 0,
    nextItem: event.next_item ?? null,
    goal: event.goal ?? null,
    ...(event.by_app ? { byApp: true } : {}),
    ...(event.blocked_items?.length ? { blocked: event.blocked_items } : {}),
    ...(event.check ? { check: event.check } : {}),
    ...(event.model ? { model: event.model } : {}),
    ...(event.advice ? { advice: event.advice } : {}),
  };
}

export function goalFromEvent(event: GoalCheck): GoalNote {
  return {
    scope: event.scope,
    answer: event.answer,
    reason: event.reason ?? null,
    item: event.item ?? null,
    kept: event.kept ?? false,
    undone: event.undone ?? [],
    undoNote: event.undo_note ?? null,
  };
}

function why(note: GoalNote): string {
  return note.reason ? `: ${note.reason}` : "";
}

/** The comparison of the whole work with the goal, before the turn ends. */
function comparedLabel(note: GoalNote): string {
  switch (note.answer) {
    case "closer":
      return "Compared with the goal: met";
    case "not_closer":
      return `Compared with the goal: not met, now on the list${why(note)}`;
    case "needs_user":
      return `Compared with the goal: needs you${why(note)}`;
    case "not_sure":
      return `Compared with the goal: not sure${why(note)}`;
    case "unanswered":
      return "Not compared with the goal: the agent did not answer";
  }
}

/** The answer's one line. */
export function goalLabel(note: GoalNote): string {
  if (note.scope === "goal") return comparedLabel(note);
  if (note.answer === "unanswered") {
    return note.scope === "step"
      ? "Step not compared with the goal: the agent did not answer"
      : "Finished items not checked against the goal: the agent did not answer";
  }
  if (note.scope === "item") {
    const name = note.item ? `“${note.item}”` : "Item";
    if (note.answer === "closer") return `${name} does its part of the goal${why(note)}`;
    const short = note.answer === "not_closer";
    if (note.kept) {
      const left = "left as done (no change seen since it was reopened)";
      return `${name} ${short ? "falls short" : "not sure"}, ${left}${why(note)}`;
    }
    return `${name} ${short ? "falls short, reopened" : "not sure, reopened to check"}${why(note)}`;
  }
  if (note.answer === "closer") return `Step brought it closer to the goal${why(note)}`;
  if (note.answer === "not_sure") {
    const next = note.kept
      ? "still not sure, left as it is (nothing changed since)"
      : "not checked yet; the check runs next";
    return `Step ${next}${why(note)}`;
  }
  if (note.kept) return `Step not closer, kept${why(note)}`;
  if (note.undone.length > 0) {
    return `Step not closer, undone: ${note.undone.join(", ")}${why(note)}`;
  }
  return `Step not closer${note.undoNote ? `; nothing undone (${note.undoNote})` : ""}${why(note)}`;
}

function items(n: number): string {
  return `${n} ${n === 1 ? "item" : "items"}`;
}

/** What the review could not finish, after its one line (TD-5520). */
function blocked(note: TodoNote): string {
  if (!note.blocked?.length) return "";
  return `; blocked: ${note.blocked.map((name) => `“${name}”`).join(", ")}`;
}

/** Why the last review round was the end: it still changed files, or the
 *  agent stopped with work open (TD-5521). */
function atLimit(note: TodoNote): string {
  const rounds = `${note.round} ${note.round === 1 ? "round" : "rounds"}`;
  const left = note.openItems > 0 ? `${items(note.openItems)} still open` : "the last round still changed files";
  return `Review stopped at the limit of ${rounds}; ${left}${blocked(note)}`;
}

function goalSet(note: TodoNote): string {
  const lead = note.byApp ? "The agent wrote no goal, so the app wrote it from your message" : "Goal set";
  return note.goal ? `${lead}: ${note.goal.request}` : lead;
}

/** The note's one line. */
export function todoLabel(note: TodoNote): string {
  const adviser = note.model ?? "the stronger model";
  switch (note.kind) {
    case "list_asked":
      return "Asked the agent to write its todo list before going on";
    case "sent_back":
      return note.nextItem
        ? `Sent back to work: ${items(note.openItems)} still open, next “${note.nextItem}”`
        : `Sent back to work: ${items(note.openItems)} still open`;
    case "review_started":
      return `Review round ${note.round}: re-running each item's check`;
    case "review_clean":
      return `Review round ${note.round} found nothing to fix${blocked(note)}`;
    case "review_failed":
      return `Review round ${note.round} ended with a check that still fails${note.check ? `: ${note.check}` : ""}${blocked(note)}`;
    case "review_unchecked":
      return note.check
        ? `Review round ${note.round} not checked: ${note.check} has not passed${blocked(note)}`
        : `Review round ${note.round} not checked: no check gave a clear result${blocked(note)}`;
    case "review_limit":
      return atLimit(note);
    case "advice_asked":
      return `Still not right, so the app asked ${adviser} for advice`;
    case "advice_given":
      return `Advice from ${adviser}${note.advice ? `: ${note.advice}` : ""}`;
    case "advice_failed":
      return `No advice came from ${adviser}`;
    case "older_asked":
    case "compared":
    case "promise_asked":
      return ""; // Never on the reply (chat-events.ts).
    case "paused":
      return `Paused: the agent stopped twice with ${items(note.openItems)} open`;
    case "goal_set":
      return goalSet(note);
    case "goal_changed":
      return note.goal ? `Goal changed: ${note.goal.request}` : "Goal changed";
  }
}
