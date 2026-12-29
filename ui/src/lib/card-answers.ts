// What the person has set on a card that waits, and not sent yet (TD-5611): a
// "No" on the list at the end, the picks and words of a question, a plan they
// changed, the note of a request.
//
// A card goes from the page with its view, its chat and its window, and what was
// set went with it: the "No" came back as "Allow", the changed plan as the
// agent's own, and the button in the same place did what they had refused.
//
// Kept as the words of the message box are (draft-store.ts): in localStorage, on
// this device only, until the card is answered. The windows of one computer share
// it. Each card is kept with a mark of what it showed: what was set for one call
// never counts for another that comes under the same id.

export const ANSWERS_KEY_PREFIX = "tst.answers.v1.";

interface Row {
	/** `markOf` what the card showed. */
	of: string;
	set: unknown;
}
type Rows = Record<string, Row>;

/** What could not be stored, or null once nothing is left of it. With storage
 *  missing or full an answer still outlives its view and its chat. */
const inMemory = new Map<string, Rows>();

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
	const row = read(sessionId)[card];
	return row !== undefined && row?.of === mark && isLike(row.set, sample) ? (row.set as T) : null;
}

/** Keep what is set on *card* now, or nothing of it any more. */
export function keepAnswer(sessionId: string, card: string, mark: string, set: unknown): void {
	const rows = read(sessionId);
	if (set === null && rows[card] === undefined) return;
	const next = { ...rows };
	if (set === null) delete next[card];
	else next[card] = { of: mark, set };
	write(sessionId, next);
}

/** The cards of *kind* in this chat with something set. */
export function keptCards(sessionId: string, kind: string): string[] {
	return Object.keys(read(sessionId)).filter((card) => card.startsWith(`${kind}:`));
}

/** These cards are answered, or gone. */
export function forgetAnswers(sessionId: string | null, cards: readonly string[]): void {
	if (sessionId === null || cards.length === 0) return;
	const rows = read(sessionId);
	if (!cards.some((card) => rows[card] !== undefined)) return;
	write(sessionId, Object.fromEntries(Object.entries(rows).filter(([card]) => !cards.includes(card))));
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
