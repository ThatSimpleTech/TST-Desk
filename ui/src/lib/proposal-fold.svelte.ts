// Several proposals at once: one stands open, the others are a line each
// (TD-5567, Modern and Retro).
//
// A steering edit, a scheduled job and a change to memory each have a bar of
// their own, and three open cards left no room to read any of them: of the
// change its first line was in view, over a full row of answers. So the cards
// of all three kinds share one place. A folded card has no answers, only its
// name on a button that opens it and folds the one that was open.
//
// A card takes its place when it comes and gives it up when it goes, so this
// needs no word from the three stores. The one that waits longest is open. A
// new card never folds it, only the person does, by opening another.
//
// What the work stops for goes first: while a request for a yes, a question or
// a plan is on the page, the proposals wait as lines, and that card has the
// room to show what it asks. A proposal the person has opened, or has gone into
// (its editor, a button), stays open all the same.
//
// Classic shows every card whole, as ever.

import { onDestroy, tick } from "svelte";
import { cardsAsking } from "./asking.svelte.js";
import { look } from "./looks/store.svelte.js";

/** The proposals whose cards are on the page, the longest waiting first. */
const waiting = $state<string[]>([]);
/** The one the person opened or went into, while it waits. */
let picked = $state<string | null>(null);

function openId(): string | null {
	return picked ?? (cardsAsking() ? null : (waiting[0] ?? null));
}

/** True when this proposal is only a line for now. */
export function isFolded(proposalId: string): boolean {
	return look.current !== "classic" && waiting.includes(proposalId) && openId() !== proposalId;
}

/** Give a card its place, for as long as the component that calls it lives.
 *  *instead* names the proposal that a fresh diff replaces: it opens where the
 *  old one stood open. */
export function takePlace(proposalId: string, instead: string | null = null): void {
	if (instead !== null && openId() === instead) picked = proposalId;
	waiting.push(proposalId);
	onDestroy(() => {
		waiting.splice(waiting.indexOf(proposalId), 1);
		if (picked === proposalId) picked = null;
	});
}

/** The focus came into a card. On a folded one it is on the line, and passes by. */
export function wentInto(proposalId: string): void {
	if (!isFolded(proposalId)) picked = proposalId;
}

/** Open a folded card. Its line, which had the focus, is gone then, so the
 *  focus goes to the card. */
export async function unfold(proposalId: string, card: HTMLElement | undefined): Promise<void> {
	picked = proposalId;
	await tick();
	card?.focus();
}
