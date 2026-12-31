// What a chat that asks once, at the end, has for the person (TD-5593), as the
// card holds it. No store and no DOM.
//
// Each thing that waits is allowed or refused, and one button sends what is
// answered; the button says what it will do. The list as the person first sees it
// stands on "Allow", so that one press is the whole answer. That holds for what
// was in view only: the rest, and what the agent adds later, has no answer until
// the person gives one, and stays on the list (TD-5611). A question of the first
// list that is left open goes back to the agent: what it assumed stands.

import { emptyDrafts, fitsCap, isAnswered, type Draft } from "./question";
import type { AnswerHeldAsks, HeldAsk, QuestionAnswer } from "./protocol";

/** What the person has set for one thing that waits. */
export interface Choice {
	allow: boolean;
	/** Of a question: one draft for each. */
	drafts: Draft[];
	/** `allow` is the person's own word. Of a question: it is left to the agent. */
	said: boolean;
	/** It came when the person had the list already, or was left on it by their answer. */
	later: boolean;
	/** It was in view. */
	seen: boolean;
}

export function newChoice(ask: HeldAsk, later = false): Choice {
	const questions = ask.questions ?? [];
	const drafts = emptyDrafts({ sessionId: "", toolCallId: ask.id, questions });
	return { allow: true, drafts, said: false, later, seen: false };
}

/** What of it the card shows: another call under the same id has no answer yet. */
export function shownOf(ask: HeldAsk): unknown {
	return [
		ask.kind,
		ask.tool_name,
		ask.summary,
		ask.arguments,
		ask.diff ?? null,
		ask.questions,
		ask.plan,
		ask.worker?.id ?? null,
		ask.ahead ?? false,
		ask.parts ?? [],
	];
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

/** The person has not answered it: it is not sent, and stays on the list. */
export function isOpen(choice: Choice): boolean {
	return !choice.said && !isSettled(choice) && (choice.later || !choice.seen);
}

/** The person has done something with it. */
export function isTouched(choice: Choice): boolean {
	return choice.said || choice.drafts.some(isAnswered);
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

/** Which of the two is marked: none while it is not answered yet. */
export function marked(choice: Choice): boolean | null {
	return choice.said || !choice.later ? choice.allow : null;
}

const things = (n: number): string => (n === 1 ? "1 thing" : `${n} things`);

export function cardTitle(asks: readonly HeldAsk[]): string {
	return `${things(asks.length)} ${asks.length === 1 ? "waits" : "wait"} for your answer`;
}

type Choices = ReadonlyMap<string, Choice>;

function choiceOf(choices: Choices, ask: HeldAsk): Choice {
	return choices.get(ask.id) ?? newChoice(ask, true);
}

function answered(asks: readonly HeldAsk[], choices: Choices): HeldAsk[] {
	return asks.filter((ask) => !isOpen(choiceOf(choices, ask)));
}

/** Nothing is half answered, and something is answered. */
export function canGo(asks: readonly HeldAsk[], choices: Choices): boolean {
	return answered(asks, choices).length > 0 && !asks.some((ask) => isHalf(choiceOf(choices, ask)));
}

/** What the button does, in its own words. */
export function goLabel(asks: readonly HeldAsk[], choices: Choices): string {
	const calls = answered(asks, choices).filter((ask) => !isQuestion(ask));
	const allowed = calls.filter((ask) => choiceOf(choices, ask).allow).length;
	const refused = calls.length - allowed;
	const only = asks.filter((ask) => !isQuestion(ask)).length === 1;
	const parts = [
		allowed > 0 ? `Allow ${only ? "it" : allowed}` : "",
		refused > 0 ? `${allowed > 0 ? "refuse" : "Refuse"} ${only ? "it" : refused}` : "",
	].filter(Boolean);
	if (parts.length === 0) return "Go on";
	return parts.length === 1 ? `${parts[0]} and go on` : `${parts.join(", ")}, go on`;
}

/** What the button leaves on the list; "" when that is nothing. */
export function openLine(asks: readonly HeldAsk[], choices: Choices): string {
	const open = asks.length - answered(asks, choices).length;
	if (open === 0) return "";
	return open === 1 ? "1 thing has no answer yet and stays on the list." : `${open} things have no answer yet and stay on the list.`;
}

/** What is different from the list the person had: so many came, so many went. */
export function changeLine(came: number, gone: number): string {
	const parts = [
		came > 0 ? `${came} new` : "",
		gone > 0 ? `${gone} no longer ${gone === 1 ? "waits" : "wait"}` : "",
	].filter(Boolean);
	return parts.length === 0 ? "" : `The list has changed: ${parts.join(", ")}.`;
}

export function answerMessage(sessionId: string, asks: readonly HeldAsk[], choices: Choices): AnswerHeldAsks {
	const allow: string[] = [];
	const deny: string[] = [];
	const answers: Record<string, QuestionAnswer[]> = {};
	for (const ask of answered(asks, choices)) {
		const choice = choiceOf(choices, ask);
		if (!isQuestion(ask)) {
			(choice.allow ? allow : deny).push(ask.id);
		} else if (isSettled(choice)) {
			answers[ask.id] = choice.drafts.map((draft) => ({ selected: [...draft.selected], text: draft.text.trim() }));
		} else {
			// Left to the agent: what it assumed stands. The engine refuses the whole
			// message over an empty answer (TD-5611).
			deny.push(ask.id);
		}
	}
	return { type: "answer_held_asks", session_id: sessionId, allow, deny, answers };
}
