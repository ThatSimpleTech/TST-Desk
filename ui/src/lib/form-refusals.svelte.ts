// What the computer answered to a Settings form (TD-5537).
//
// A form used to empty itself as it sent, so a refused server, key or
// password had to be typed again, and the reason came as a pop-up reading
// "Daemon error: bad_request". Now a form says it has sent (`awaitAnswer`),
// keeps its text until the computer really has it, and shows a refusal beside
// the field the computer named.
//
// Answers name the message they answer (`in_reply_to`). An older computer
// names no refusal: then nothing is claimed here and the pop-up shows as before.

import { claimInline } from "./inline-errors";
import { dismissKey } from "./notifications.svelte.js";
import type { DaemonEventUnion } from "./protocol";

export interface Refusal {
	/** For the form as a whole; "" when every reason sits beside a field. */
	message: string;
	/** The computer's name for a field, and why it was refused. */
	fields: Record<string, string>;
}

interface Answer {
	form: string;
	/** The message sent, as `in_reply_to` names it. */
	kind: string;
	/** The fields this form has a control for. */
	fields: readonly string[];
	/** Whether the settings store now shows what was sent. */
	landed: () => boolean;
	saved: () => void;
}

interface Waiting extends Answer {
	/** The store showed it before it was sent: a new key for a stored one. */
	replaces: boolean;
	/** The computer said yes, by the message's name. */
	answered: boolean;
}

export const NOT_CONNECTED = "Not saved: TST Desk is not connected. Try again when it is.";
export const NOT_A_WHOLE_NUMBER = "Must be a whole number.";

const NONE: Refusal = { message: "", fields: {} };

const refusals = $state<Record<string, Refusal>>({});
let waiting: Waiting[] = [];

/** The events that show what is saved. A password that replaces a stored one
 *  looks stored in all of them, so that form waits for its own answer. */
const SAVED = new Set(["setup_state", "preset_roles", "boundary_update"]);

/** Saved with a `boundary_update`, which names no form. */
const UNNAMED = new Set(["set_spend_cap"]);

export function refusalOf(form: string): Refusal {
	return refusals[form] ?? NONE;
}

export function showRefusal(form: string, refusal: Partial<Refusal>): void {
	refusals[form] = { ...NONE, ...refusal };
}

export function clearRefusal(form: string): void {
	delete refusals[form];
}

/**
 * *form* sent a *kind* message, or could not (`sent` false). `saved` runs when
 * the computer's own list shows it, so that is where a form empties itself.
 */
export function awaitAnswer(sent: boolean, answer: Answer): void {
	clearRefusal(answer.form);
	waiting = waiting.filter((w) => w.form !== answer.form || w.kind !== answer.kind);
	if (sent) waiting.push({ ...answer, replaces: answer.landed(), answered: false });
	else {
		showRefusal(answer.form, { message: NOT_CONNECTED });
		dismissKey("unsent"); // said beside the field, so not in a pop-up as well
	}
}

/** Forget every form of a page that closed: its typed text is gone too. */
export function forgetForms(page: string): void {
	const mine = (form: string): boolean => form === page || form.startsWith(`${page}:`);
	waiting = waiting.filter((w) => !mine(w.form));
	for (const form of Object.keys(refusals)) if (mine(form)) clearRefusal(form);
}

/** The wait an answer to *kind* is for: the computer answers in the order asked. */
function oldest(kind: string | null | undefined): Waiting | undefined {
	return waiting.find((w) => w.kind === kind && !w.answered);
}

/** Runs after the settings store has taken *event* in. */
export function reduceFormAnswers(event: DaemonEventUnion): void {
	if (event.type === "error") {
		if (event.machine) return;
		const refused = oldest(event.in_reply_to);
		if (refused === undefined) return;
		waiting = waiting.filter((w) => w !== refused);
		claimInline(event);
		const reasons = Object.entries(event.fields ?? {});
		const placed = reasons.filter(([name]) => refused.fields.includes(name));
		const complete = placed.length > 0 && placed.length === reasons.length;
		showRefusal(refused.form, {
			message: complete ? "" : event.message,
			fields: Object.fromEntries(placed),
		});
		return;
	}
	if (!SAVED.has(event.type)) return;
	let old = false;
	if (event.type === "setup_state") {
		// An older computer names no answer, so any list that shows it counts.
		old = event.in_reply_to === undefined;
		const saved = oldest(event.in_reply_to);
		if (saved !== undefined) saved.answered = true;
	}
	const done = waiting.filter(
		(w) => w.landed() && (!w.replaces || w.answered || old || UNNAMED.has(w.kind)),
	);
	if (done.length === 0) return;
	waiting = waiting.filter((w) => !done.includes(w));
	for (const answer of done) answer.saved();
}
