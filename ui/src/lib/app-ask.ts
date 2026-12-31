// The app's own questions at the end of a turn, and the answers that are only a
// line for the app.
//
// Before a turn ends, the daemon can ask the agent whether the message wants work
// that is still open from before, whether the goal is met, or to do now what its
// reply only promised. "Not asked for", "Goal: met" and "Nothing to do now" answer
// that and say nothing to the person: the reply before stands, and the daemon
// withdraws the line. The person sees neither, so the start of a reply that can
// still become such a line is held here until it says something else.

import type { TodoLoopKind } from "./protocol";

const ANSWERS = [
  "not asked for",
  "goal met",
  "the goal is met",
  "goal achieved",
  "goal completed",
  "goal done",
  "objetivo cumplido",
  "nothing to do now",
];

/** The `assistant_retract` reasons of those answers, and of a reply that repeats the
 *  one before it or the app's own words. */
const REASONS = new Set(["not_asked_for", "goal_met", "nothing_to_do", "nothing_new"]);

/** The questions the chat shows no line for. */
const SILENT = new Set<TodoLoopKind>(["older_asked", "compared", "promise_asked"]);

/** The daemon withdrew a reply that says nothing to the person: nothing is asked again. */
export function wasForApp(reason: string): boolean {
  return REASONS.has(reason);
}

/** The chat shows no line for this step of the todo loop. */
export function isSilent(kind: TodoLoopKind): boolean {
  return SILENT.has(kind);
}

/** The reply to this step of the todo loop can be such a line. */
export function asksTheAgent(kind: TodoLoopKind): boolean {
  return SILENT.has(kind) || kind === "review_started" || kind === "sent_back";
}

/** *text* is such a line, or the start of one, whatever its case, full stop or
 *  markdown. */
export function mayBeForApp(text: string): boolean {
  const said = text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  return ANSWERS.some((answer) => answer.startsWith(said));
}

export interface AppAsk {
  /** A question was asked: hold the start of every reply until `clear`. */
  asked(): void;
  /** What the chat shows for this piece of the response `responseId`. */
  pass(responseId: string | null | undefined, delta: string): string;
  /** The text still held, once something else follows it: it was no such
   *  answer, so the chat shows it after all. */
  rest(): string;
  /** The daemon withdrew the response `responseId`: what is held of it goes. */
  drop(responseId: string): void;
  /** The turn is over, or another chat is open. */
  clear(): void;
}

export function createAppAsk(): AppAsk {
  let asked = false;
  let current: string | null = null;
  let held = "";
  // The current response said something else: the rest of it passes.
  let shown = false;

  function rest(): string {
    const text = held;
    held = "";
    return text;
  }

  return {
    asked(): void {
      asked = true;
    },
    pass(responseId, delta): string {
      if (!asked || responseId === null || responseId === undefined) return delta;
      let before = "";
      if (responseId !== current) {
        before = rest();
        if (before !== "") before += "\n\n";
        current = responseId;
        shown = false;
      }
      if (shown) return delta;
      held += delta;
      if (mayBeForApp(held)) return before;
      shown = true;
      return before + rest();
    },
    rest(): string {
      if (held !== "") shown = true;
      return rest();
    },
    drop(responseId): void {
      if (responseId === current) held = "";
    },
    clear(): void {
      asked = shown = false;
      current = null;
      held = "";
    },
  };
}
