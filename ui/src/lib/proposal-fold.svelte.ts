// Several cards that wait for the person: one stands open, the others are a
// line each (TD-5567, Modern and Retro).
//
// A request for a yes, a question, a plan and the three kinds of proposal each
// have a bar of their own, and several open cards left no room to read any of
// them: on a phone the answers of the first were out of sight under the second.
// So all the cards share one place. A folded card has no answers, only what it
// is and its title, on a button that opens it and folds the one that was open.
// What was typed or picked in it stays.
//
// What the work stops for goes first: a request for a yes, then a question,
// then a plan, then the proposals; of one kind the one that waits longest. The
// requests are one card here, as each says which one it is, "1 of 3".
//
// A card that comes later and goes first takes the place, unless the person is
// in the open one: opened it, has typed or picked something in it, or has the
// keyboard there. Then the new one stands as a line.
//
// A card takes its place when it comes on the page and gives it up when it
// goes, so this needs no word from the stores.
//
// Classic shows every card whole, as ever.

import { onDestroy, tick } from "svelte";
import { look } from "./looks/store.svelte.js";

const ORDER = ["approval", "question", "plan", "proposal"] as const;

interface Place {
	id: string;
	kind: (typeof ORDER)[number];
	/** The card on the page: the keyboard may be in it. */
	card: () => HTMLElement | undefined;
	/** Something in it is typed or picked. */
	touched: () => boolean;
}

/** All requests for a yes: they open and fold together. */
export const APPROVALS = "approvals";

/** The cards on the page, the longest waiting first. */
let waiting = $state.raw<readonly Place[]>([]);
/** The one the person opened, or was in when another came. */
let picked = $state<string | null>(null);

function openId(): string | null {
	const [first] = ORDER.flatMap((kind) => waiting.filter((place) => place.kind === kind));
	return picked ?? first?.id ?? null;
}

function personIsIn(id: string): boolean {
	return waiting.some(
		(place) => place.id === id && (place.touched() || place.card()?.contains(document.activeElement) === true),
	);
}

/** True when this card is only a line for now. */
export function isFolded(id: string): boolean {
	return look.current !== "classic" && waiting.some((place) => place.id === id) && openId() !== id;
}

/** Give a card its place, for as long as the component that calls it lives.
 *  *instead* names the proposal that a fresh diff replaces: it opens where the
 *  old one stood open. */
export function takePlace(place: Place, instead: string | null = null): void {
	const open = openId();
	waiting = [...waiting, place];
	if (instead !== null && open === instead) picked = place.id;
	else if (open !== null && openId() !== open && personIsIn(open)) picked = open;
	onDestroy(() => {
		waiting = waiting.filter((other) => other !== place);
		if (picked === place.id && !waiting.some((other) => other.id === place.id)) picked = null;
	});
}

/** Open a folded card. Its line, which had the focus, is gone then, so the
 *  focus goes to the card. */
export async function unfold(id: string, card: HTMLElement | undefined): Promise<void> {
	picked = id;
	await tick();
	card?.focus();
}
