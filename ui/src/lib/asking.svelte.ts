// What the work stands still for right now (TD-5567): a request for a yes, a
// question, a plan. Each comes from one call and has a card on the page that
// says in words all that the call says.

import { pending as approvals } from "./approval-store.svelte.js";
import { pending as plans } from "./plan-review-store.svelte.js";
import { pending as questions } from "./question-store.svelte.js";

export function cardsAsking(): boolean {
	return approvals.length + questions.length + plans.length > 0;
}

/** True while a card asks about this very call: Modern and Retro keep the step
 *  above it folded, so the same is not there twice, once as raw arguments. */
export function cardAsksAbout(toolCallId: string): boolean {
	return [approvals, questions, plans].some((cards) => cards.some((card) => card.toolCallId === toolCallId));
}
