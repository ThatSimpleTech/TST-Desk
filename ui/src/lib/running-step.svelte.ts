// The step an update waits for, as far as this window knows it (TD-5603).

import { chat } from "./chat-store.svelte.js";
import { isToolLive } from "./reasoning-disclosure.svelte.js";
import { toolTarget } from "./tool-step";
import { askedNow } from "./waiting-cards.svelte.js";
import { askedCount } from "./work-status";

/** What the open chat's step works on: a command, a file. While it waits for the
 *  person that is what they are asked, as in the line over the message box. */
export function runningStep(): string | null {
	const asked = askedNow();
	if (asked !== null) {
		if (asked.count > 1) return askedCount(asked);
		if (asked.card.kind === "question") return "a question for you";
		if (asked.card.kind === "plan") return "a plan to read";
		return toolTarget(asked.card.name, asked.card.arguments) || asked.card.name;
	}
	const last = chat.messages.at(-1);
	if (last === undefined || last.role !== "assistant" || last.complete) return null;
	const live = last.tools?.findLast((tool) => isToolLive(tool, false));
	return live === undefined ? null : toolTarget(live.name, live.arguments) || live.name;
}
