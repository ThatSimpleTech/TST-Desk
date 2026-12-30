// What stands on the cards that stop the work of the chat on screen (TD-5611).
//
// One answer of the model can hold several calls. Which of them asks is known
// from the cards only: the chat's own list says that they have no result yet, and
// a helper's call isn't in it at all.

import { pending as approvals } from "./approval-store.svelte.js";
import { pending as plans } from "./plan-review-store.svelte.js";
import { pending as questions } from "./question-store.svelte.js";
import type { Asked } from "./work-status";

/** What waits for the person now, or null when no card does. */
export function askedNow(): Asked | null {
	const cards: Asked["card"][] = [
		...approvals.map((card) => ({ kind: "call" as const, name: card.toolName, arguments: card.arguments })),
		...questions.filter((card) => !card.sent).map(() => ({ kind: "question" as const })),
		...plans.filter((card) => !card.sent).map(() => ({ kind: "plan" as const })),
	];
	return cards.length === 0 ? null : { count: cards.length, card: cards[0] };
}
