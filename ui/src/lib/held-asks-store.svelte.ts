// What waits for the person in the chat on screen (TD-5593): the runes layer
// over held-asks.ts. `asks_waiting` is the whole list each time, an empty one
// when all of it is answered, so a replay ends where the engine stands.
//
// What the person has set is kept here and in card-answers.ts, not in the card,
// which goes with its view (TD-5611). It goes when its thing leaves the list.

import { SvelteMap } from "svelte/reactivity";
import {
	ANSWERS_KEY_PREFIX,
	answersBack,
	answersFor,
	answersSent,
	forgetAnswers,
	keepAnswer,
	keptAnswer,
	keptCards,
	markOf,
} from "./card-answers";
import { isReplaying } from "./chat-opening.svelte.js";
import { onDaemonEvent, sendToDaemon } from "./connection-status.svelte.js";
import { claimInline } from "./inline-errors";
import { FreshPress } from "./fresh-press";
import { answerMessage, canGo, isOpen, newChoice, shownOf, type Choice } from "./held-asks";
import { sessionMachineUp } from "./machines.svelte.js";
import type { HeldAsk } from "./protocol";

const NOT_SENT = "Not sent: TST Desk is not connected. Try again when it is.";
const ANSWERED_ELSEWHERE = "Not sent: something on the list was answered meanwhile. Look at it once more.";

export const held = $state({
	sessionId: null as string | null,
	asks: [] as HeldAsk[],
	/** An answer is on its way. */
	sent: false,
	/** Why the last answer was not taken. */
	notice: null as string | null,
});

const choices = new SvelteMap<string, Choice>();
/** What is set for each thing on the list, by its id. */
export const heldChoices: ReadonlyMap<string, Choice> = choices;

/** Of the card's buttons: the list can change while a finger is on its way. */
export const heldPress = new FreshPress(true);

/** What went out with the answer that is on its way. */
let answering: ReadonlySet<string> = new Set();

/** What left the list without the person's answer, until the card has said so. */
const goneSince = new Set<string>();

const cardOf = (id: string): string => `held:${id}`;

function show(asks: HeldAsk[]): void {
	held.asks = asks;
	held.sent = false;
	held.notice = null;
}

onDaemonEvent((event) => {
	if (event.type === "asks_waiting") {
		if (event.session_id !== held.sessionId) return;
		show(event.asks);
		// A chat's past has other lists in it too, ahead of the one that waits now.
		if (!isReplaying()) forgetGone();
	} else if (event.type === "replay_done") {
		if (event.session_id !== held.sessionId) return;
		forgetGone();
		answersFor(held.sessionId, "held", held.asks.map((ask) => ask.id));
	} else if (event.type === "error" && event.in_reply_to === "answer_held_asks") {
		if (event.session_id != null && event.session_id !== held.sessionId) return;
		held.sent = false;
		held.notice = event.code === "no_held_ask" ? ANSWERED_ELSEWHERE : event.message;
		answersBack(held.sessionId, [...answering].map(cardOf));
		answering = new Set();
		claimInline(event);
	}
});

/** Point the card at a chat, or at nothing. The same chat: no-op. */
export function bindHeldAsks(sessionId: string | null): void {
	if (sessionId === held.sessionId) return;
	held.sessionId = sessionId;
	choices.clear();
	answering = new Set();
	goneSince.clear();
	show([]);
}

const idOf = (card: string): string => card.slice(cardOf("").length);

/** Take what left the list out of what is kept. */
function forgetGone(): void {
	if (held.sessionId === null) return;
	const now = new Set(held.asks.map((ask) => cardOf(ask.id)));
	const gone = keptCards(held.sessionId, "held").filter((card) => !now.has(card));
	forgetAnswers(held.sessionId, gone);
	for (const id of gone.map(idOf)) if (!answering.has(id)) goneSince.add(id);
}

function keep(ask: HeldAsk, choice: Choice): void {
	choices.set(ask.id, choice);
	if (held.sessionId !== null) keepAnswer(held.sessionId, cardOf(ask.id), markOf(shownOf(ask)), choice);
}

function kept(ask: HeldAsk): Choice | null {
	const sample = newChoice(ask);
	const was = held.sessionId === null ? null : keptAnswer(held.sessionId, cardOf(ask.id), markOf(shownOf(ask)), sample);
	return was !== null && was.drafts.length === sample.drafts.length ? was : null;
}

/** The card stands open with the list as it is now. *before*: the ids it showed
 *  last, null when it has just come. Returns how many things came to a list that
 *  the person had, and how many went without their answer. */
export function listShown(before: ReadonlySet<string> | null): { came: number; gone: number } {
	const known = held.sessionId === null ? [] : keptCards(held.sessionId, "held");
	forgetGone();
	const gone = goneSince.size;
	goneSince.clear();
	const had = before ?? new Set(known.map(idOf));
	const isNew = before === null && !held.asks.some((ask) => had.has(ask.id));
	let came = 0;
	for (const ask of held.asks) {
		const was = kept(ask);
		if (was === null) {
			if (!isNew) came += 1;
			keep(ask, newChoice(ask, !isNew));
		} else {
			// Left on the list by the person's own answer: it asks for one of its own.
			const left = answering.size > 0 && isOpen(was) && !was.later;
			if (left) keep(ask, { ...was, later: true });
			else choices.set(ask.id, was);
		}
	}
	for (const id of [...choices.keys()]) if (!held.asks.some((ask) => ask.id === id)) choices.delete(id);
	answering = new Set();
	return isNew ? { came: 0, gone: 0 } : { came, gone };
}

/** What the person sets for *ask*, or that it came into view. */
export function setChoice(ask: HeldAsk, change: Partial<Choice>): void {
	const now = choices.get(ask.id);
	if (now !== undefined) keep(ask, { ...now, ...change });
}

/** False while the chat is on a computer that isn't connected. */
export function canAnswerHeld(): boolean {
	return held.sessionId !== null && sessionMachineUp(held.sessionId);
}

/** Send what is answered. The card stays until the engine says what waits now. */
export function sendAnswers(): void {
	if (held.sessionId === null || held.sent || !canAnswerHeld() || !canGo(held.asks, choices)) return;
	const answer = answerMessage(held.sessionId, held.asks, choices);
	if (!sendToDaemon(answer)) {
		held.notice = NOT_SENT;
		return;
	}
	answering = new Set([...(answer.allow ?? []), ...(answer.deny ?? []), ...Object.keys(answer.answers ?? {})]);
	answersSent(held.sessionId, [...answering].map(cardOf));
	held.sent = true;
	held.notice = null;
}

/** What the person set, without what was in view. */
const setOn = (choice: Choice): string => JSON.stringify([choice.allow, choice.said, choice.drafts]);

/** Another window of this computer set something: a "No" there is a "No" here.
 *  Returns whether it changed this list. */
export function takeFromOtherWindow(event: StorageEvent): boolean {
	if (held.sessionId === null || event.key !== `${ANSWERS_KEY_PREFIX}${held.sessionId}`) return false;
	let changed = false;
	for (const ask of held.asks) {
		const [was, now] = [kept(ask), choices.get(ask.id)];
		if (was === null || now === undefined || setOn(was) === setOn(now)) continue;
		choices.set(ask.id, { ...was, seen: was.seen || now.seen });
		changed = true;
	}
	return changed;
}
