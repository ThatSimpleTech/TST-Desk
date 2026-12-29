// A turn that waits for a background command or a time (TD-5602), in words.
//
// The card in the chat, the status line and a screen reader say it alike.

import type { TurnWaitsFor } from "./protocol";
import { waitClock } from "./server-wait";

/** "for job-2", "until 14:20", or both: the first of them ends the wait. */
export function agentWaitFor(waiting: TurnWaitsFor, now: number): string {
	const until = waiting.until == null ? "" : `until ${waitClock(waiting.until * 1000, now)}`;
	if (waiting.job_id == null) return until;
	return until === "" ? `for ${waiting.job_id}` : `for ${waiting.job_id}, ${until} at most`;
}

export function agentWaitTitle(waiting: TurnWaitsFor, now: number): string {
	return `Waiting ${agentWaitFor(waiting, now)}`.trim();
}

/** What for: the agent's own words, else the command. */
export function agentWaitLine(waiting: TurnWaitsFor): string {
	return (waiting.why ?? "").trim() || (waiting.command ?? "").trim();
}
