// What waits for the person in the chat on screen (TD-5593): the runes layer
// over held-asks.ts. `asks_waiting` is the whole list each time, an empty one
// when all of it is answered, so a replay ends where the engine stands.

import { onDaemonEvent, sendToDaemon } from "./connection-status.svelte.js";
import { answerMessage, type Choice } from "./held-asks";
import { sessionMachineUp } from "./machines.svelte.js";
import type { HeldAsk } from "./protocol";

const NOT_SENT = "Not sent: TST Desk is not connected. Try again when it is.";

export const held = $state({
	sessionId: null as string | null,
	asks: [] as HeldAsk[],
	/** An answer is on its way. */
	sent: false,
	/** Why the last answer was not taken. */
	notice: null as string | null,
});

function show(asks: HeldAsk[]): void {
	held.asks = asks;
	held.sent = false;
	held.notice = null;
}

onDaemonEvent((event) => {
	if (event.type === "asks_waiting") {
		if (event.session_id === held.sessionId) show(event.asks);
	} else if (event.type === "error" && event.in_reply_to === "answer_held_asks") {
		if (event.session_id != null && event.session_id !== held.sessionId) return;
		held.sent = false;
		held.notice = event.message;
	}
});

/** Point the card at a chat, or at nothing. The same chat: no-op. */
export function bindHeldAsks(sessionId: string | null): void {
	if (sessionId === held.sessionId) return;
	held.sessionId = sessionId;
	show([]);
}

/** False while the chat is on a computer that isn't connected. */
export function canAnswerHeld(): boolean {
	return held.sessionId !== null && sessionMachineUp(held.sessionId);
}

/** Send the one answer. The card stays until the engine says what waits now. */
export function sendAnswers(choices: ReadonlyMap<string, Choice>): void {
	if (held.sessionId === null || held.sent || !canAnswerHeld()) return;
	if (!sendToDaemon(answerMessage(held.sessionId, held.asks, choices))) {
		held.notice = NOT_SENT;
		return;
	}
	held.sent = true;
	held.notice = null;
}
