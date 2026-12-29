// Whether a scheduled job asks before it acts (TD-5586), as its form and its
// card hold it. No store and no DOM.
//
// A job nobody chose for (`""`) asks, until the switch for all chats is on.
// "Ask me", and "Ask me once, at the end", on a job the agent proposed keep that
// switch away from it too (`allow_skip_all`, TD-5263).

import type { JobEntry, SaveJob } from "./protocol";

export type JobChoice = "" | "ask" | "at_end" | "free";

/** What the control shows. `all` is the switch for all chats, not a choice of the job. */
export type ShownChoice = "ask" | "at_end" | "free" | "all";

type Chosen = Pick<JobEntry, "origin" | "allow_skip_all" | "permissions">;

/** The choice *job* holds. */
export function jobChoice(job: Chosen): JobChoice {
	if (job.permissions === "free" || job.permissions === "at_end") return job.permissions;
	return job.origin === "agent" && job.allow_skip_all !== true ? "ask" : "";
}

export function shownChoice(choice: JobChoice, skipAll: boolean, origin?: JobEntry["origin"]): ShownChoice {
	if (choice === "at_end" && !mayAsk(origin, skipAll)) return "all";
	return choice === "" ? (skipAll ? "all" : "ask") : choice;
}

/** What an edit would save, as far as it says what the job works on. */
interface Work {
	instruction: string;
	workspace: string;
	permissions: JobChoice;
}

/**
 * Whether saving *draft* takes a leave off *job*: "Work freely", or that a job of the
 * agent's follows the switch for all chats. A phone that may not let a job work freely
 * (`mayFree`) can't give one that has such a leave other work either: the engine takes
 * the leave off. The form says so before the save.
 */
export function endsFree(draft: Work, job: Chosen & Pick<JobEntry, "instruction" | "workspace">, mayFree: boolean): boolean {
	const other = (typed: string, held: string) => typed.trim() !== "" && typed.trim() !== held.trim();
	const held = jobChoice(job);
	return (
		!mayFree &&
		(held === "free" || (job.origin === "agent" && job.allow_skip_all === true)) &&
		draft.permissions === held &&
		(other(draft.instruction, job.instruction) || other(draft.workspace, job.workspace))
	);
}

/** Said in the form then. `had` is the leave that ends; `follows`: the job is the person's, and the switch for all chats is on. */
export function endsFreeNote(had: JobChoice, follows: boolean): string {
	const why = "This phone may not let a job work freely, so with your change";
	if (had !== "free") return `${why} the job no longer follows the switch for all chats.`;
	return follows
		? `${why} the job follows the switch for all chats.`
		: `${why} the job goes back to asking.`;
}

/** Whether a choice that asks would hold now: only a job the agent proposed can stand out of the switch. */
export function mayAsk(origin: JobEntry["origin"], skipAll: boolean): boolean {
	return !skipAll || origin === "agent";
}

/** The fields that save *choice*. For a new job `origin` is left out: it is the person's. */
export function choiceFields(
	choice: JobChoice,
	origin?: JobEntry["origin"],
): Pick<SaveJob, "permissions" | "allow_skip_all"> {
	const permissions = choice === "" ? "ask" : choice;
	const allowSwitch = choice === "" || choice === "free";
	return origin === "agent" ? { permissions, allow_skip_all: allowSwitch } : { permissions };
}
