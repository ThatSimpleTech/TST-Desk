// OS notification copy (TD-1702).
//
// Pure: given a daemon event, either there is something the OS should say
// or there is not. Focus and permission live in the store — this file
// does not know about Tauri.

import { machineOf } from "./bridged-id";
import { callWords, WHOLE_CHARS, withArguments } from "./call-words";
import { namedTurnFailureCopy } from "./error-copy";
import { withoutNamedSecrets } from "./named-secrets";
import type { DaemonEventUnion, JobEntry } from "./protocol";
import { redact, REDACTED } from "./redact";
import { hasHidden } from "./reveal";
import { jobCard } from "./scheduled";
import { GOES_ON, SERVER_WAIT } from "./server-wait";
import { FIRST_VERSION, firstVersionLine } from "./todo-loop";
import { belowTitle, cardOf, cardTitle } from "./turn-ending";

/** The name a paired computer is shown under, by its `mch_` handle
 *  (TD-5015). Null for a handle the list doesn't name yet. */
export type MachineNamer = (machine: string) => string | null;

/** "Approval needed", or "Approval needed on Studio" for another computer's
 *  session. A handle with no name yet still says it is elsewhere. */
function onWhere(base: string, sessionId: string | undefined, nameOf: MachineNamer | undefined): string {
	const machine = machineOf(sessionId);
	if (machine === null) return base;
	return `${base} on ${nameOf?.(machine) ?? "another computer"}`;
}

export interface OsNotice {
	title: string;
	body: string;
	kind: "approval" | "question" | "turn" | "scheduled";
	sessionId?: string;
	toolCallId?: string;
	/** Class B approvals can Approve/Deny from the banner. Class C must open the card,
	 *  and so must a call whose banner does not show all of it: "Open" for "Approve". */
	actions?: ReadonlyArray<{ id: "approve" | "open" | "deny"; title: string }>;
}

/** What the OS should say for this event, or null if it is not a notify. */
export function noticeFor(event: DaemonEventUnion, nameOf?: MachineNamer): OsNotice | null {
	if (event.type === "approval_request") {
		const classB = event.decision_class === "B";
		// The daemon redacts at event-log insertion; this is the same belt
		// the diagnostics report gets — a notification banner is a human-
		// facing surface too (TD-4801).
		const said = clean(event.summary);
		const summary = callWords(said);
		// What the card warns of stands here too: Approve is below it (TD-5605).
		const sandbox = event.sandbox && event.sandbox.level !== "full" ? event.sandbox.line : "";
		const body = [summary, sandbox].filter((text) => text !== "").join(". ");
		const onASite =
			event.reason.includes(_ON_A_SITE) || Boolean(event.always_allow_label?.trim());
		let all: string | null = body;
		if (onASite) {
			all = null;
		} else if (summary === said) {
			if (body.length > WHOLE_CHARS || event.diff || !standsWhole(event.arguments, summary)) all = null;
		} else {
			// What a tool does in plain words says nothing of its arguments, nor of the site for
			// which the yes counts too.
			all = event.diff || sandbox ? null : withArguments(said, event.arguments ?? {});
		}
		const whole = all !== null;
		return {
			title: onWhere("Approval needed", event.session_id, nameOf),
			body: (all ?? body) || `The agent wants to run ${event.tool_name}`,
			kind: "approval",
			sessionId: event.session_id,
			toolCallId: event.tool_call_id,
			actions: classB
				? [
						whole ? { id: "approve", title: "Approve" } : { id: "open", title: "Open" },
						{ id: "deny", title: "Deny" },
					]
				: undefined,
		};
	}
	if (event.type === "question_request") {
		// TD-5121: the turn waits for an answer the way it waits for an
		// approval. The banner only says so; the card is where it's answered.
		const first = event.questions[0]?.question ?? "";
		const more = event.questions.length - 1;
		return {
			title: onWhere("Question from the agent", event.session_id, nameOf),
			body: banner(first + (more > 0 ? ` (+${more} more)` : "")) || "The agent is waiting for your answer",
			kind: "question",
			sessionId: event.session_id,
			toolCallId: event.tool_call_id,
		};
	}
	if (event.type === "plan_review") {
		// TD-5123: plan mode ended with a plan; the turn waits for its review.
		const first = event.plan.split("\n").map((line) => line.replace(/^[#*\-\s]+/, "").trim()).find((line) => line !== "") ?? "";
		return {
			title: onWhere("Plan ready for review", event.session_id, nameOf),
			body: banner(first) || "The agent is waiting for you to review its plan",
			kind: "question",
			sessionId: event.session_id,
			toolCallId: event.tool_call_id,
		};
	}
	if (event.type === "provider_retry") {
		// Once per outage: the turn goes on by itself, so nobody has to act.
		if (event.waiting?.tries !== 1) return null;
		return {
			title: onWhere(SERVER_WAIT, event.session_id, nameOf),
			body: `${banner(event.waiting.failure)} ${GOES_ON}`.trim(),
			kind: "turn",
		};
	}
	if (event.type === "todo_loop") {
		// TD-5601: something to look at already. The engine names a file once in a job.
		const result = event.kind === "review_started" ? event.result?.[0] : undefined;
		if (result === undefined) return null;
		return {
			title: onWhere(FIRST_VERSION, event.session_id, nameOf),
			body: banner(firstVersionLine(result)),
			kind: "turn",
		};
	}
	if (event.type === "turn_complete") {
		// TD-5607: a job says how it ended as its card does, a title and one sentence. What
		// never ran (TD-5579) stands in the Plan pane.
		const card = event.failed ? null : cardOf(event);
		// TD-5602: a command goes on from here, and the turn that it wakes rings.
		if (card?.wakes) return null;
		if (card !== null) {
			// Without a sentence: all is said, or an older engine sent none.
			const alone = card.state === "done" ? "The agent finished the job" : "The agent finished a turn";
			return {
				title: onWhere(cardTitle(card.state), event.session_id, nameOf),
				body: banner(belowTitle(card)) || alone,
				kind: "turn",
			};
		}
		return {
			title: onWhere(event.failed ? "Turn failed" : "Turn complete", event.session_id, nameOf),
			body: event.failed ? failedTurnBody(event.error_code) : "The agent finished a turn",
			kind: "turn",
		};
	}
	return null;
}

/** How the reason begins of a call on a site where the person is signed in. */
const _ON_A_SITE = "The model wants to act on ";

/** *text* as a notice may show it: a banner is read by whoever sees the screen, so a password
 *  goes also when only its name says what it is. */
function clean(text: string): string {
	return withoutNamedSecrets(redact(text));
}

/** Whether *line* shows all that the call does: one short line with every text of
 *  the call in it, none of it hidden. A text counts only at a place of its own: "a"
 *  is in every path, and an empty text in every line, so a file that was to be
 *  emptied read as shown (TD-5605). */
function standsWhole(args: unknown, line: string): boolean {
	if (line === "" || line.length > WHOLE_CHARS || /[\r\n]/.test(line)) return false;
	if (line.includes(REDACTED) || hasHidden(line)) return false;
	const texts = Object.values(args ?? {})
		.filter((value) => value !== null && value !== false && typeof value !== "number")
		.map((value) => (typeof value === "string" ? value : JSON.stringify(value)))
		.sort((a, b) => b.length - a.length);
	// Without the engine's own first word, which is no part of the call.
	let rest = line.replace(/^\w+ /, "");
	return texts.every((text) => {
		const at = placeOf(text === "" ? '""' : text, rest);
		if (at < 0) return false;
		rest = `${rest.slice(0, at)}\u0000${rest.slice(at + (text.length || 2))}`;
		return true;
	});
}

/** Where *text* stands in *line* as a whole, not as a piece of a longer word. */
function placeOf(text: string, line: string): number {
	const word = /[\p{L}\p{N}_]/u;
	for (let at = line.indexOf(text); at >= 0; at = line.indexOf(text, at + 1)) {
		const before = word.test(text[0]!) && word.test(line[at - 1] ?? "");
		const after = word.test(text.at(-1)!) && word.test(line[at + text.length] ?? "");
		if (!before && !after) return at;
	}
	return -1;
}

/** A failed turn's banner names the cause in the words the window's own
 *  notice uses (TD-5233). A code with no written copy (and stopped or
 *  cancelled) stays the code itself, redacted. */
function failedTurnBody(code: string | null): string {
	if (code === null) return "The turn did not finish";
	return namedTurnFailureCopy(code)?.title ?? clean(code);
}

/** A banner is a glance, not a transcript. The daemon caps a run summary
 *  at 2000 characters; that is a paragraph too many for a notification. */
const _BANNER_CHARS = 200;

function banner(text: string): string {
	const said = clean(text).trim();
	if (said.length <= _BANNER_CHARS) return said;
	return `${said.slice(0, _BANNER_CHARS - 1).trimEnd()}…`;
}

/** Receipt identity. A parked approval settles without moving `last_run`,
 *  so the stamp also carries status and summary. */
export function runStamps(jobs: readonly JobEntry[]): Map<string, string> {
	return new Map(jobs.map((job) => [job.id, runStamp(job)]));
}

function runStamp(job: JobEntry): string {
	return `${job.last_run ?? ""}\u0000${job.last_status ?? ""}\u0000${job.last_summary ?? ""}`;
}

/**
 * Notices for scheduled runs that finished since `before` (TD-3807).
 *
 * A scheduled job runs precisely when nobody is watching, so stamping the
 * receipt on a pane is not delivery — this is what makes `deliver_to:
 * "window"` mean anything while the window is in the background. The other
 * channels deliver themselves and are left alone here, or every slack job
 * would arrive twice.
 *
 * A job absent from `before` never notifies: it may carry a run from before
 * this connection, and ringing for history is worse than missing one fire.
 */
export function scheduledNotices(
	before: ReadonlyMap<string, string>,
	jobs: readonly JobEntry[],
): OsNotice[] {
	const notices: OsNotice[] = [];
	for (const job of jobs) {
		if (job.deliver_to !== "window" || !job.last_run) continue;
		// A retry still in progress updates the receipt so the pane can
		// show the latest try. That is not delivery: the slot notifies
		// once, when it succeeds or the tries run out (attempt back to 0).
		if ((job.attempt ?? 0) > 0) continue;
		// A calendar skip is expected. The pane shows it; the window does not.
		if (job.last_status === "skipped") continue;
		const seen = before.get(job.id);
		if (seen === undefined || seen === runStamp(job)) continue;
		notices.push({
			title: scheduledTitle(job),
			body: banner(job.last_summary ?? job.instruction),
			kind: "scheduled",
		});
	}
	return notices;
}

function scheduledTitle(job: JobEntry): string {
	const status = job.last_status;
	if (status === "failed") return "Scheduled job failed";
	if (status === "missed") return "Scheduled job missed";
	if (status === "waiting") return "Scheduled job is waiting for approval";
	const card = jobCard(job);
	if (card === "needs_you") return "Scheduled job needs you";
	if (card === "not_finished") return "Scheduled job is not finished";
	if (card === "waiting") return "Scheduled job is waiting";
	return "Scheduled job ran";
}

/** OS notifications fire only when the window is not the front one.
 *  A hidden window is unfocused, so approval and turn-complete still
 *  notify while the window is gone (TD-2902). */
export function shouldNotify(focused: boolean): boolean {
	return !focused;
}

/** Map a notification action onto the existing approve/deny verbs. `via`
 *  tells the audit log the answer came from the notification, not the card
 *  (TD-5421); the daemon believes it only from this computer's window. */
export function noticeActionMessage(
	action: "approve" | "deny",
	sessionId: string,
	toolCallId: string,
): { type: "approve" | "deny"; session_id: string; tool_call_id: string; via: "os_notification" } {
	return { type: action, session_id: sessionId, tool_call_id: toolCallId, via: "os_notification" };
}
