// Whether a scheduled job asks before it acts (TD-5586), as its form and its
// card hold it. No store and no DOM.
//
// Three values for two choices. A job nobody chose for (`""`) asks, until the
// switch for all chats is on. "Ask me" on a job the agent proposed keeps that
// switch away from it too (`allow_skip_all`, TD-5263).

import type { JobEntry, SaveJob } from "./protocol";

export type JobChoice = "" | "ask" | "free";

/** What the control shows. `all` is the switch for all chats, not a choice of the job. */
export type ShownChoice = "ask" | "free" | "all";

type Chosen = Pick<JobEntry, "origin" | "allow_skip_all" | "permissions">;

/** The choice *job* holds. */
export function jobChoice(job: Chosen): JobChoice {
	if (job.permissions === "free") return "free";
	return job.origin === "agent" && job.allow_skip_all !== true ? "ask" : "";
}

export function shownChoice(choice: JobChoice, skipAll: boolean): ShownChoice {
	return choice === "" ? (skipAll ? "all" : "ask") : choice;
}

/** Whether "Ask me" would hold now: only a job the agent proposed can stand out of the switch. */
export function mayAsk(origin: JobEntry["origin"], skipAll: boolean): boolean {
	return !skipAll || origin === "agent";
}

/** The fields that save *choice*. For a new job `origin` is left out: it is the person's. */
export function choiceFields(
	choice: JobChoice,
	origin?: JobEntry["origin"],
): Pick<SaveJob, "permissions" | "allow_skip_all"> {
	const permissions = choice === "free" ? "free" : "ask";
	return origin === "agent" ? { permissions, allow_skip_all: choice !== "ask" } : { permissions };
}
