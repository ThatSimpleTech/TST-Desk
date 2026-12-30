// How a job ended (TD-5521), for the chat, the notice, the lists and a screen
// reader.
//
// Pure helpers. The engine works out the ending and makes its card (TD-5607): a
// title and at most one plain sentence. The window only shows it. What is
// behind it, a failed check or a file changed since, stands in the Plan pane.

import type { ChatMessage, TurnEnding } from "./chat-message";
import { leftBehind } from "./job-result";
import type { CardState, ShellJobInfo, TaskListItem, TurnCard, TurnComplete, TurnNeed, TurnOutcome } from "./protocol";

const TITLES: Record<CardState, string> = {
  needs_you: "Needs you",
  not_finished: "Not finished",
  waiting: "Waiting",
  unchecked: "Done, not checked",
  done: "Done",
};

/** An engine from before the card, or a run it kept, has the outcome alone. */
const OF_OUTCOME: Record<TurnOutcome, CardState> = {
  checked: "done",
  unchecked: "unchecked",
  needs_you: "needs_you",
};

/** The state a card shows, by *card* or else by the older *outcome*. */
export function cardState(card: CardState | null | undefined, outcome?: TurnOutcome | null): CardState | null {
  return card ?? (outcome ? (OF_OUTCOME[outcome] ?? null) : null);
}

/** The card of a turn, or null for one that has none: a plain answer, or a
 *  turn that failed, was stopped or was cut off. */
export function cardOf(event: Pick<TurnComplete, "card" | "outcome">): TurnCard | null {
  if (event.card !== undefined) return event.card;
  const state = cardState(null, event.outcome);
  return state === null ? null : { state, line: null, more: 0 };
}

export function endingFromEvent(event: TurnComplete): TurnEnding | null {
  const needs = event.needs ?? [];
  const before = event.before ?? [];
  const notRun = event.not_run ?? null;
  const card = cardOf(event);
  const nothing = card === null && needs.length === 0 && before.length === 0 && notRun === null;
  // Below a card alone: a turn that has none ended in another way (TD-5601).
  const left = card === null ? null : leftBehind(event);
  return nothing ? null : { card, needs, before, notRun, ...(left !== null && { left }) };
}

/** Whether the newest message is a reply that says how its job ended. */
export function jobEnded(messages: readonly Pick<ChatMessage, "parts">[]): boolean {
  const parts = messages[messages.length - 1]?.parts ?? [];
  return parts.some((part) => part.kind === "ending" && part.ending.card !== null);
}

export function cardTitle(state: CardState): string {
  // A state a newer engine added reads as its own name, not as nothing.
  return TITLES[state] ?? String(state);
}

/** What else is asked of the person: "2 more things". */
export function moreThings(more: number): string {
  return more === 1 ? "1 more thing" : `${more} more things`;
}

/** What stands below the title, in one line: "Which day? 2 more things." */
export function belowTitle(card: TurnCard): string {
  return [card.line ?? "", card.more > 0 ? `${moreThings(card.more)}.` : ""].filter((text) => text !== "").join(" ");
}

/** The whole card in one line, for a screen reader: "Needs you: Which day?" */
export function cardLine(card: TurnCard): string {
  const below = belowTitle(card);
  return below === "" ? cardTitle(card.state) : `${cardTitle(card.state)}: ${below}`;
}

/** Whether the agent goes on by itself after this card: a command that it waits
 *  for still runs (TD-5602). Once that was stopped, nothing wakes it. */
export function goesOnByItself(card: TurnCard | null, jobs: readonly ShellJobInfo[]): boolean {
  return card?.wakes === true && jobs.some((job) => job.awaited === true && job.status === "running");
}

/** Whether the Plan pane has more about it than the card says. */
export function hasMore(ending: TurnEnding): boolean {
  return ending.card?.state !== "done" || ending.needs.length + ending.before.length > 0 || ending.notRun !== null;
}

// ── Behind the card: the Plan pane ───────────────────────────────────────

/** One thing on the pane: what it is, its name and the reason. */
export interface LeftRow {
  label: string;
  text: string;
  /** A command, which stands there as code. */
  code: boolean;
  reason: string | null;
}

export interface LeftGroup {
  title: string;
  rows: LeftRow[];
}

const LABELS: Record<TurnNeed["kind"], string> = {
  goal: "",
  blocked: "Blocked",
  open: "Not done",
  check: "Failed",
  unsettled: "No result",
  changed: "Changed after the last test",
  short: "Falls short",
  dropped: "Dropped",
  left: "Not finished",
  unclear: "",
  ask: "Waits for your answer",
};

function isCheck(need: TurnNeed): boolean {
  return need.kind === "check" || need.kind === "unsettled";
}

function leftRow(need: TurnNeed): LeftRow {
  const failed = need.kind === "unsettled" && (need.reason ?? "").startsWith("exited with");
  const label = failed ? LABELS.check : (LABELS[need.kind] ?? "");
  return { label, text: need.text, code: isCheck(need), reason: need.reason ?? null };
}

/** The newest ending in the chat that has something to say, or null. */
export function lastEnding(messages: readonly Pick<ChatMessage, "parts">[]): TurnEnding | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const part = messages[i].parts?.findLast((one) => one.kind === "ending");
    if (part?.kind === "ending") return part.ending;
  }
  return null;
}

/** What the pane shows below the list of tasks. A step stands on that list with
 *  its reason already, so only what is not on it comes here. */
export function leftGroups(ending: TurnEnding, items: readonly TaskListItem[]): LeftGroup[] {
  const listed = new Set(items.map((item) => item.content));
  const aCheck = (need: TurnNeed) => isCheck(need) || need.kind === "changed";
  const others = ending.needs.filter((need) => !aCheck(need) && !listed.has(need.text));
  const notRun = ending.notRun === null ? [] : [{ label: "", text: ending.notRun, code: false, reason: null }];
  return [
    { title: "Checks", rows: ending.needs.filter(aCheck).map(leftRow) },
    { title: "Also left", rows: [...others.map(leftRow), ...notRun] },
    { title: "From an earlier job", rows: ending.before.map(leftRow) },
  ].filter((group) => group.rows.length > 0);
}
