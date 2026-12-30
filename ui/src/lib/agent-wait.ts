// A turn that waits for a background command, a file or a time (TD-5602), in words.
//
// The card in the chat, the status line and a screen reader say it alike.

import type { TurnWaitsFor } from "./protocol";
import { waitClock } from "./server-wait";

/** "for job-2 or sales.csv", "until 14:20", or both: the first of them ends the wait. */
export function agentWaitFor(waiting: TurnWaitsFor, now: number): string {
	const until = waiting.until == null ? "" : `until ${waitClock(waiting.until * 1000, now)}`;
	const file = waiting.file?.split("/").pop();
	const either = [waiting.job_id, file].filter(Boolean).join(" or ");
	if (either === "") return until;
	return until === "" ? `for ${either}` : `for ${either}, ${until} at most`;
}

export function agentWaitTitle(waiting: TurnWaitsFor, now: number): string {
	return `Waiting ${agentWaitFor(waiting, now)}`.trim();
}

/** What for: the agent's own words, else the command. */
export function agentWaitLine(waiting: TurnWaitsFor): string {
	return (waiting.why ?? "").trim() || (waiting.command ?? "").trim();
}
