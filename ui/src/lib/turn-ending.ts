// How a job ended (TD-5521), for the chat, the desktop notice and a screen
// reader.
//
// Pure helpers: the daemon decides the ending and sends it on
// `turn_complete`; this only words it. A turn that was no job has none.

import type { TurnEnding } from "./chat-message";
import type { TurnComplete, TurnNeed, TurnOutcome } from "./protocol";

const TITLES: Record<TurnOutcome, string> = {
  checked: "Done and checked",
  unchecked: "Done, not checked",
  needs_you: "Needs you",
};

export function endingFromEvent(event: TurnComplete): TurnEnding | null {
  if (event.outcome == null) return null;
  return { outcome: event.outcome, needs: event.needs ?? [] };
}

export function endingTitle(ending: Pick<TurnEnding, "outcome">): string {
  // An outcome a newer daemon added reads as its own name, not as nothing.
  return TITLES[ending.outcome] ?? String(ending.outcome);
}

const NEEDS: Record<TurnNeed["kind"], string> = {
  goal: "No goal",
  blocked: "Blocked",
  open: "Not done",
  check: "Check still fails",
  unsettled: "Has not passed",
};

export function needLabel(need: TurnNeed): string {
  return NEEDS[need.kind] ?? "Left";
}

/** `needs` with the checks that failed first, for a text that is cut short. */
export function failedFirst(needs: readonly TurnNeed[]): TurnNeed[] {
  const failed = (need: TurnNeed) =>
    need.kind === "check" || (need.kind === "unsettled" && (need.reason ?? "").startsWith("exited with"));
  return [...needs.filter(failed), ...needs.filter((need) => !failed(need))];
}

/** One need on one line, for a notice. A check's report can run over many
 *  lines; the last says how it ended. */
export function needLine(need: TurnNeed): string {
  const reason = (need.reason ?? "").trim().split("\n").pop() ?? "";
  return `${needLabel(need)}: ${need.text}${reason === "" ? "" : ` (${reason})`}`;
}
