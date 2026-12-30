// The one status of the chat on screen (TD-5522).
//
// The title bar used to say "Running" for as long as the chat's engine was
// up, at rest too (TD-1714: the session's state is the loop's life, not a
// turn), and nothing said which step was running. This reads what the daemon
// already reports, the turn, its calls, its review rounds and how it ended,
// and says one of a few words for it, with the step beside it. It reports; it
// never judges whether the work gets anywhere.

import type { ChatMessage, ToolBlock } from "./chat-message";
import type { ChatState } from "./chat-store";
import { agentWaitFor, agentWaitTitle } from "./agent-wait";
import type { CardState } from "./protocol";
import { SERVER_WAIT } from "./server-wait";
import { stepWords } from "./tool-step";
import { cardTitle } from "./turn-ending";

export type WorkState =
	| "working"
	| "checking"
	| "waiting"
	| "waiting_server"
	| "waiting_agent"
	| "waits"
	| "done"
	| "failed"
	| "stopped"
	| "cut_off";

export type WorkTone = "info" | "warning" | "danger" | "success" | "muted";

export const WORK_LABELS: Record<WorkState, string> = {
	working: "Working",
	checking: "Checking",
	waiting: "Waiting for you",
	waiting_server: SERVER_WAIT,
	waiting_agent: "Waiting",
	waits: cardTitle("waiting"),
	done: "Done",
	failed: "Failed",
	stopped: "Stopped",
	cut_off: "Cut off",
};

const TONES: Record<WorkState, WorkTone> = {
	working: "info",
	checking: "info",
	waiting: "warning",
	waiting_server: "info",
	waiting_agent: "info",
	waits: "muted",
	done: "success",
	failed: "danger",
	stopped: "muted",
	cut_off: "danger",
};

/** A review round the turn is in (TD-5522): `limit` 0 when nothing counts them. */
export interface ReviewRound {
	round: number;
	limit: number;
}

export interface WorkStatus {
	state: WorkState;
	label: string;
	tone: WorkTone;
	/** What is happening, or how it ended; "" when the state says it all. */
	step: string;
	/** State and step in one line, for the strip above the message box. */
	line: string;
	/** A turn, or the review after it, holds the chat. */
	live: boolean;
}

export type WorkInput = Pick<
	ChatState,
	| "turnState"
	| "awaitingFirstToken"
	| "serverWait"
	| "agentWait"
	| "reviewRunning"
	| "review"
	| "undelivered"
	| "lastTurnDuration"
	| "lastTurnError"
	| "lastTurnCard"
	| "messages"
>;

/** What waits for the person's answer (waiting-cards.svelte.ts). */
export interface Asked {
	count: number;
	/** The first of them: with one alone, the card on the screen. */
	card: { kind: "call"; name: string; arguments: Record<string, unknown> } | { kind: "question" } | { kind: "plan" };
}

/** Several cards wait: one line can't name them all. */
export function askedCount(asked: Asked): string {
	return `${asked.count} things need your OK`;
}

function lastReply(messages: readonly ChatMessage[]): ChatMessage | undefined {
	const last = messages[messages.length - 1];
	return last?.role === "assistant" && !last.complete ? last : undefined;
}

/** The call that has no result yet; the newest, when several run at once. */
export function runningCall(messages: readonly ChatMessage[]): ToolBlock | undefined {
	return lastReply(messages)?.tools?.findLast((tool) => tool.status === undefined);
}

/** "round 1 of up to 5" */
export function roundWords(review: ReviewRound): string {
	const of = review.limit > 0 ? ` of up to ${review.limit}` : "";
	return `round ${review.round}${of}`;
}

function liveStep(input: WorkInput): string {
	const call = runningCall(input.messages);
	if (call !== undefined) return stepWords(call.name, call.arguments);
	const parts = lastReply(input.messages)?.parts;
	const last = parts?.[parts.length - 1];
	if (!input.awaitingFirstToken && last?.kind === "text" && last.text !== "") return "Writing";
	return "Thinking";
}

/** The call that asks, as far as the chat's own list says: with several that
 *  have no result yet it doesn't. */
function onlyCall(messages: readonly ChatMessage[]): Asked | null {
	const open = lastReply(messages)?.tools?.filter((tool) => tool.status === undefined) ?? [];
	if (open.length !== 1) return null;
	const [{ name, arguments: args }] = open;
	const kind = name === "ask_user" ? "question" : name === "exit_plan_mode" ? "plan" : null;
	return { count: 1, card: kind === null ? { kind: "call", name, arguments: args } : { kind } };
}

function waitStep(input: WorkInput, asked: Asked | null): string {
	if (input.turnState === "paused") return "Paused";
	const now = asked ?? onlyCall(input.messages);
	if (now === null) return "";
	if (now.count > 1) return askedCount(now);
	if (now.card.kind === "question") return "A question for you";
	if (now.card.kind === "plan") return "A plan to read";
	return `Your OK for: ${stepWords(now.card.name, now.card.arguments)}`;
}

function status(state: WorkState, step: string, live: boolean, line?: string): WorkStatus {
	const label = WORK_LABELS[state];
	const words = line ?? (step === "" ? label : `${label} · ${step}`);
	return { state, label, tone: TONES[state], step, line: words, live };
}

/** How each card reads here (TD-5607): its title, drawn as the state it is
 *  most like. "Waiting" asks nothing of the person, so it has its own. */
const OF_CARD: Record<CardState, WorkState> = {
	needs_you: "waiting",
	not_finished: "failed",
	waiting: "waits",
	unchecked: "done",
	done: "done",
};

function atEnd(card: CardState): WorkStatus {
	const label = cardTitle(card);
	return { ...status(OF_CARD[card] ?? "done", "", false), label, line: label };
}

/** The status, or null when there is nothing true to say: no turn has run,
 *  or the engine does not have the message yet (TD-5508 says that). *asked*:
 *  what the cards on the screen ask. */
export function workStatus(input: WorkInput, asked: Asked | null = null): WorkStatus | null {
	const { turnState, review } = input;
	if (turnState === "awaiting_approval" || turnState === "paused") {
		return status("waiting", waitStep(input, asked), true);
	}
	if (turnState === "running" || input.awaitingFirstToken) {
		if (input.serverWait !== null) return status("waiting_server", "", true);
		if (input.agentWait !== null) {
			const now = Date.now();
			return status("waiting_agent", agentWaitFor(input.agentWait, now), true, agentWaitTitle(input.agentWait, now));
		}
		if (input.undelivered) return null;
		const step = liveStep(input);
		if (review === null) return status("working", step, true);
		const round = roundWords(review);
		return status("checking", round, true, `Checking the work, ${round} · ${step}`);
	}
	if (input.reviewRunning) return status("checking", "Reading the changes once more", true);
	if (turnState === "failed") return status("failed", "", false);
	if (turnState === "interrupted") return status("cut_off", "", false);
	const card = input.lastTurnCard?.state ?? null;
	if (input.lastTurnError === "stopped" || turnState === "cancelled") {
		// "Good enough, stop here" (TD-5601) ends the job, and its card says how.
		return card === null || turnState === "cancelled" ? status("stopped", "", false) : atEnd(card);
	}
	if (input.lastTurnError === "interrupted_by_restart") return status("cut_off", "", false);
	const done = card === null || card === "done" || card === "unchecked";
	// A job that leaves something says so also when its last check failed.
	if (card !== null && !done) return atEnd(card);
	if (input.lastTurnError !== null) return status("failed", "", false);
	if (input.lastTurnDuration === null) return null;
	return card === null ? status("done", "", false) : atEnd(card);
}
