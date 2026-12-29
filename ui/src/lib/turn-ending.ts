// How a job ended (TD-5521), for the chat, the desktop notice and a screen
// reader.
//
// Pure helpers: the daemon decides the ending and sends it on
// `turn_complete`; this only words it. A turn that was no job has none, but
// can still name steps of the list.

import type { ChatMessage, TurnEnding } from "./chat-message";
import type { TurnComplete, TurnNeed, TurnOutcome } from "./protocol";

const TITLES: Record<TurnOutcome, string> = {
  checked: "Done and checked",
  unchecked: "Done, not checked",
  needs_you: "Needs you",
};

export function endingFromEvent(event: TurnComplete): TurnEnding | null {
  const needs = event.needs ?? [];
  const before = event.before ?? [];
  if (event.outcome == null && needs.length === 0 && before.length === 0) return null;
  return { outcome: event.outcome ?? null, needs, before };
}

/** Whether the newest message is a job's reply that says how the job ended. */
export function jobEnded(messages: readonly Pick<ChatMessage, "parts">[]): boolean {
  const parts = messages[messages.length - 1]?.parts ?? [];
  return parts.some((part) => part.kind === "ending" && part.ending.outcome !== null);
}

export function endingTitle(ending: { outcome: TurnOutcome }): string {
  // An outcome a newer daemon added reads as its own name, not as nothing.
  return TITLES[ending.outcome] ?? String(ending.outcome);
}

const NEEDS: Record<TurnNeed["kind"], string> = {
  goal: "No goal",
  blocked: "Blocked",
  open: "Not done",
  check: "Check still fails",
  unsettled: "Has not passed",
  changed: "Files changed after the last check passed",
  short: "Left as done",
  dropped: "Dropped",
  left: "Left open",
  unclear: "Not clear",
  ask: "Waits for your answer",
};

export function needLabel(need: TurnNeed): string {
  return NEEDS[need.kind] ?? "Left";
}

/** A check's report can run over many lines; the last says how it ended. */
function inBrackets(need: TurnNeed): string {
  const reason = (need.reason ?? "").trim().split("\n").pop() ?? "";
  return reason === "" ? "" : ` (${reason})`;
}

function withReason(need: TurnNeed): string {
  return `${need.text}${inBrackets(need)}`;
}

/** `needs` with the checks that failed first, for a text that is cut short. */
export function failedFirst(needs: readonly TurnNeed[]): TurnNeed[] {
  const failed = (need: TurnNeed) =>
    need.kind === "check" || (need.kind === "unsettled" && (need.reason ?? "").startsWith("exited with"));
  return [...needs.filter(failed), ...needs.filter((need) => !failed(need))];
}

/** One need on one line, for a notice. */
export function needLine(need: TurnNeed): string {
  return `${needLabel(need)}: ${withReason(need)}`;
}

/** Whether a need is a command, which the chat shows as code. */
export function isCheck(need: TurnNeed): boolean {
  return need.kind === "check" || need.kind === "unsettled";
}

/** What an earlier job left as the chat lists it: each check on its own, and the
 *  work that is still open on one line together. */
export function listedBefore(before: readonly TurnNeed[]): { checks: TurnNeed[]; open: string } {
  const open = before.filter((need) => !isCheck(need));
  return { checks: before.filter(isCheck), open: open.map(withReason).join("; ") };
}

/** The checks an earlier job left, for a notice. The work it left open is no news
 *  of this job. */
export function beforeLine(before: readonly TurnNeed[]): string {
  const checks = failedFirst(before.filter(isCheck));
  const left = checks.map((need) => `${need.text} has not passed${inBrackets(need)}`);
  return left.length === 0 ? "" : `From before: ${left.join("; ")}`;
}
