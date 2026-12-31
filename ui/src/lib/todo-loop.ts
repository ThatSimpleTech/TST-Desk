// The todo loop's steps on the reply they belong to (TD-5459). The daemon
// sends a `todo_loop` event each time it asks for a list, sends the model
// back to an open item, or starts or ends a review round (before TD-5580 also
// when it paused the turn), and when the agent writes or changes its goal
// (TD-5466). A `goal_check` event is the agent's answer about a step, an item
// or the whole work against that goal: it is for the app (TD-5607).

import type { ChatMessage, GoalNote, TodoNote } from "./chat-message";
import { resultName } from "./job-result";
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
    ...(event.result?.length ? { result: event.result[0] } : {}),
  };
}

export function goalFromEvent(event: GoalCheck): GoalNote {
  return {
    scope: event.scope,
    answer: event.answer,
    reason: event.reason ?? null,
    item: event.item ?? null,
    kept: event.kept ?? false,
    ...(event.waits ? { waits: true } : {}),
    undone: event.undone ?? [],
    undoNote: event.undo_note ?? null,
  };
}

/** That a step was undone (TD-5466): the person's files changed. It is all that the chat
 *  shows of the agent's answers about its work (TD-5607). */
export function undoneLabel(note: GoalNote): string {
  return `Took the last step back: ${note.undone.join(", ")}${note.reason ? ` (${note.reason})` : ""}`;
}

const COMPARED: Record<GoalNote["answer"], string> = {
  closer: "Met",
  not_closer: "Not met",
  needs_user: "Needs you",
  not_sure: "Not sure",
  unanswered: "The agent did not answer",
};

/** How the work stood against the goal when the agent last compared the two (TD-5607), for
 *  the Plan pane. Null when it did not, or a new goal was set since. */
export function comparedWith(messages: readonly Pick<ChatMessage, "parts">[]): string | null {
  for (const part of messages.flatMap((message) => message.parts ?? []).reverse()) {
    if (part.kind === "todo" && part.todo.kind.startsWith("goal_")) return null;
    if (part.kind !== "goal" || part.goal.scope !== "goal") continue;
    const { answer, waits, reason } = part.goal;
    const word = waits ? "Waiting" : COMPARED[answer];
    return answer !== "closer" && reason ? `${word}: ${reason}` : word;
  }
  return null;
}

/** What the row, a notice and a screen reader say once, when the first round starts (TD-5601). */
export const FIRST_VERSION = "A first version is ready";

export function firstVersionLine(result: string): string {
  return `${resultName(result)}. It is still being checked.`;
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
      if (note.result) return `A first version was ready: ${resultName(note.result)}`;
      return `Review round ${note.round}: checking each item again`;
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
