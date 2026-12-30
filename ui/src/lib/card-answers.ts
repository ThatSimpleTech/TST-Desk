// What the person has set on a card that waits, and not sent yet (TD-5611): a
// "No" on the list at the end, the picks and words of a question, a plan they
// changed, the note of a request.
//
// A card goes from the page with its view, its chat and its window, and what was
// set went with it: the "No" came back as "Allow", the changed plan as the
// agent's own, and the button in the same place did what they had refused.
//
// Kept as the words of the message box are (draft-store.ts): in localStorage, on
// this device only. The windows of one computer share it. Each card is kept with a
// mark of what it showed: what was set for one call never counts for another that
// comes under the same id.
//
// An answer can be private, so none stays there longer than its card waits for it:
// it leaves the storage as it is sent, when its card is gone, and with its chat.

import { isBridged } from "./bridged-id";
import { hub } from "./hub.svelte.js";

export const ANSWERS_KEY_PREFIX = "tst.answers.v1.";

interface Row {
	/** `markOf` what the card showed. */
	of: string;
	set: unknown;
	/** The engine that has the chat, as it names its computer; null when it doesn't. */
	on: string | null;
}
type Rows = Record<string, Row>;

/** What could not be stored, or null once nothing is left of it. With storage
 *  missing or full an answer still outlives its view and its chat. */
const inMemory = new Map<string, Rows>();

/** By chat, the cards whose answer went out, until the engine has taken it. One
 *  that it refuses is back on its card with what was set. */
const onItsWay = new Map<string, Map<string, Row | null>>();

function keyOf(sessionId: string): string {
	return `${ANSWERS_KEY_PREFIX}${sessionId}`;
}

function read(sessionId: string): Rows {
	const kept = inMemory.get(sessionId);
	if (kept !== undefined) return kept;
	try {
		const raw = localStorage.getItem(keyOf(sessionId));
		const rows: unknown = raw === null ? null : JSON.parse(raw);
		return typeof rows === "object" && rows !== null && !Array.isArray(rows) ? (rows as Rows) : {};
	} catch {
		return {};
	}
}

function write(sessionId: string, rows: Rows): void {
	const none = Object.keys(rows).length === 0;
	try {
		if (none) localStorage.removeItem(keyOf(sessionId));
		else localStorage.setItem(keyOf(sessionId), JSON.stringify(rows));
		inMemory.delete(sessionId);
	} catch {
		if (none) inMemory.delete(sessionId);
		else inMemory.set(sessionId, rows);
	}
}

/** 53 bits of what a card shows (cyrb53), so that its text is not stored twice. */
export function markOf(shown: unknown): string {
	const text = JSON.stringify(shown) ?? "";
	let a = 0xdeadbeef;
	let b = 0x41c6ce57;
	for (let i = 0; i < text.length; i++) {
		const sign = text.charCodeAt(i);
		a = Math.imul(a ^ sign, 2654435761);
		b = Math.imul(b ^ sign, 1597334677);
	}
	a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909);
	b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909);
	return `${text.length}:${(4294967296 * (2097151 & b) + (a >>> 0)).toString(36)}`;
}

/** Whether *value* is built as *sample* is: the storage is no part of this window. */
function isLike(value: unknown, sample: unknown): boolean {
	if (sample === null) return true;
	if (Array.isArray(sample)) {
		return Array.isArray(value) && (sample.length === 0 || value.every((each) => isLike(each, sample[0])));
	}
	if (typeof sample !== "object") return typeof value === typeof sample;
	if (typeof value !== "object" || value === null) return false;
	return Object.entries(sample).every(([name, each]) => isLike((value as Record<string, unknown>)[name], each));
}

/** What was set on *card* when it showed the same thing; null when nothing was.
 *  *sample* is what it may look like. */
export function keptAnswer<T>(sessionId: string, card: string, mark: string, sample: T): T | null {
	const row = onItsWay.get(sessionId)?.get(card) ?? read(sessionId)[card];
	return row !== undefined && row?.of === mark && isLike(row.set, sample) ? (row.set as T) : null;
}

/** Keep what is set on *card* now, or nothing of it any more. */
export function keepAnswer(sessionId: string, card: string, mark: string, set: unknown): void {
	const row = set === null ? null : { of: mark, set, on: hub.machineId };
	const sent = onItsWay.get(sessionId);
	if (sent?.has(card)) {
		sent.set(card, row);
		return;
	}
	const rows = read(sessionId);
	if (row === null && rows[card] === undefined) return;
	const next = { ...rows };
	if (row === null) delete next[card];
	else next[card] = row;
	write(sessionId, next);
}

/** The cards of *kind* in this chat with something set. */
export function keptCards(sessionId: string, kind: string): string[] {
	const cards = new Set([...Object.keys(read(sessionId)), ...(onItsWay.get(sessionId)?.keys() ?? [])]);
	return [...cards].filter((card) => card.startsWith(`${kind}:`));
}

function takeOut(sessionId: string, cards: readonly string[]): void {
	const rows = read(sessionId);
	if (!cards.some((card) => rows[card] !== undefined)) return;
	write(sessionId, Object.fromEntries(Object.entries(rows).filter(([card]) => !cards.includes(card))));
}

/** The answers of these cards went out: nothing of them is stored any more. */
export function answersSent(sessionId: string, cards: readonly string[]): void {
	const rows = read(sessionId);
	const sent = onItsWay.get(sessionId) ?? new Map<string, Row | null>();
	for (const card of cards) if (!sent.has(card)) sent.set(card, rows[card] ?? null);
	onItsWay.set(sessionId, sent);
	takeOut(sessionId, cards);
}

/** They were refused, or lost on the way: the cards wait for the person again. */
export function answersBack(sessionId: string | null, cards: readonly string[]): void {
	const sent = sessionId === null ? undefined : onItsWay.get(sessionId);
	if (sessionId === null || sent === undefined) return;
	const back: Rows = {};
	for (const card of cards) {
		const row = sent.get(card);
		if (row != null) back[card] = row;
		sent.delete(card);
	}
	if (sent.size === 0) onItsWay.delete(sessionId);
	if (Object.keys(back).length > 0) write(sessionId, { ...read(sessionId), ...back });
}

/** These cards are answered, or gone. */
export function forgetAnswers(sessionId: string | null, cards: readonly string[]): void {
	if (sessionId === null || cards.length === 0) return;
	const sent = onItsWay.get(sessionId);
	for (const card of cards) sent?.delete(card);
	if (sent?.size === 0) onItsWay.delete(sessionId);
	takeOut(sessionId, cards);
}

/** All that has come of an opened chat is here, and *ids* are what waits of *kind*. */
export function answersFor(sessionId: string | null, kind: string, ids: readonly string[]): void {
	if (sessionId === null) return;
	const waiting = new Set(ids.map((id) => `${kind}:${id}`));
	const kept = keptCards(sessionId, kind);
	forgetAnswers(sessionId, kept.filter((card) => !waiting.has(card)));
	answersBack(sessionId, kept);
}

/** The chat is deleted. */
export function forgetChatAnswers(sessionId: string): void {
	onItsWay.delete(sessionId);
	write(sessionId, {});
}

/** What the engine's list says of a chat. */
interface ListedChat {
	sessionId: string;
	state: string;
	busy: boolean;
	waitingForServer?: boolean;
	attention?: string | null;
	ended?: string | null;
}

/** The chats with something kept. */
function keptChats(): string[] {
	const chats = new Set([...inMemory.keys(), ...onItsWay.keys()]);
	try {
		for (const key of Object.keys(localStorage)) {
			if (key.startsWith(ANSWERS_KEY_PREFIX)) chats.add(key.slice(ANSWERS_KEY_PREFIX.length));
		}
	} catch {
		// No storage: what there is, is in memory.
	}
	return [...chats];
}

/** Take out what no card of *chats*, the engine's whole list, can wait for. *open*
 *  is the chat on screen, whose own events say it sooner. */
export function forgetSettled(chats: readonly ListedChat[], open: string | null): void {
	for (const sessionId of keptChats()) {
		if (sessionId === open) continue;
		const chat = chats.find((each) => each.sessionId === sessionId);
		if (chat === undefined) {
			// Deleted, unless it is a chat of another engine that this window was
			// connected to, or of a paired computer that is off.
			const here = hub.machineId !== null && Object.values(read(sessionId)).every((row) => row?.on === hub.machineId);
			if (here && !isBridged(sessionId)) forgetChatAnswers(sessionId);
			continue;
		}
		const atWork = chat.busy || chat.waitingForServer;
		if (atWork || chat.attention === "waiting" || chat.state === "awaiting_approval" || chat.state === "paused") continue;
		// Its turn is over, and the turn's requests with it. A list that waits makes
		// the end of any turn one that needs the person (TD-5593).
		const over = ["approval", "question", "plan"];
		if (chat.attention === null && chat.ended === null) over.push("held");
		for (const kind of over) forgetAnswers(sessionId, keptCards(sessionId, kind));
	}
}

/** For a card that holds what is set on it itself: what it was, and a way to keep
 *  what it is. */
export function cardAnswer<T>(sessionId: string, card: string, shown: unknown, sample: T) {
	const mark = markOf(shown);
	return {
		was: keptAnswer(sessionId, card, mark, sample),
		/** Null: nothing is set. */
		keep: (set: T | null): void => keepAnswer(sessionId, card, mark, set),
	};
}
