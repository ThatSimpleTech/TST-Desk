// What a chat that asks once, at the end, has for the person (TD-5593), as the
// card holds it. No store and no DOM.
//
// Each thing that waits is allowed or refused, and one button sends it all.
// Everything stands on "Allow" at first, so that one press is the whole answer;
// the button says what it will do. A question that is left open goes back to the
// agent: what it assumed stands.

import { emptyDrafts, fitsCap, isAnswered, type Draft } from "./question";
import type { AnswerHeldAsks, HeldAsk, QuestionAnswer } from "./protocol";

/** What the person has set for one thing that waits. */
export interface Choice {
	allow: boolean;
	/** Of a question: one draft for each. */
	drafts: Draft[];
}

export function newChoice(ask: HeldAsk): Choice {
	const questions = ask.questions ?? [];
	return { allow: true, drafts: emptyDrafts({ sessionId: "", toolCallId: ask.id, questions }) };
}

export function isQuestion(ask: HeldAsk): boolean {
	return ask.kind === "question";
}

/** Every question of it has an answer. The engine takes all of them or none. */
export function isSettled(choice: Choice): boolean {
	return choice.drafts.length > 0 && choice.drafts.every((draft) => isAnswered(draft) && fitsCap(draft));
}

/** Some of its questions have an answer and some do not: it can't be sent so. */
export function isHalf(choice: Choice): boolean {
	return !isSettled(choice) && choice.drafts.some(isAnswered);
}

/** What the row's answer is for. An alert names the first command of several, but here a yes
 *  is given, for all that stand below it. */
export function rowName(ask: HeldAsk): string {
	return ask.parts?.length ? "Run these commands" : ask.summary;
}

/** The two answers to something that is no question. */
export function answerLabels(ask: HeldAsk): readonly { yes: boolean; label: string }[] {
	return [
		{ yes: true, label: ask.kind === "plan" ? "Approve" : "Allow" },
		{ yes: false, label: "No" },
	];
}

export function cardTitle(asks: readonly HeldAsk[]): string {
	return asks.length === 1 ? "1 thing waits for your answer" : `${asks.length} things wait for your answer`;
}

/** What the button does, in its own words. */
export function goLabel(asks: readonly HeldAsk[], choices: ReadonlyMap<string, Choice>): string {
	const calls = asks.filter((ask) => !isQuestion(ask));
	const allowed = calls.filter((ask) => choices.get(ask.id)?.allow !== false).length;
	const refused = calls.length - allowed;
	const parts = [
		allowed > 0 ? `Allow ${calls.length === 1 ? "it" : allowed}` : "",
		refused > 0 ? `${allowed > 0 ? "refuse" : "Refuse"} ${calls.length === 1 ? "it" : refused}` : "",
	].filter(Boolean);
	if (parts.length === 0) return "Go on";
	return parts.length === 1 ? `${parts[0]} and go on` : `${parts.join(", ")}, go on`;
}

export function answerMessage(
	sessionId: string,
	asks: readonly HeldAsk[],
	choices: ReadonlyMap<string, Choice>,
): AnswerHeldAsks {
	const allow: string[] = [];
	const deny: string[] = [];
	const answers: Record<string, QuestionAnswer[]> = {};
	for (const ask of asks) {
		const choice = choices.get(ask.id) ?? newChoice(ask);
		if (isQuestion(ask)) {
			answers[ask.id] = isSettled(choice)
				? choice.drafts.map((draft) => ({ selected: [...draft.selected], text: draft.text.trim() }))
				: [];
		} else {
			(choice.allow ? allow : deny).push(ask.id);
		}
	}
	return { type: "answer_held_asks", session_id: sessionId, allow, deny, answers };
}
