// The step an update waits for, as far as this window knows it (TD-5603).

import { chat } from "./chat-store.svelte.js";
import { isToolLive } from "./reasoning-disclosure.svelte.js";
import { toolTarget } from "./tool-step";

/** What the open chat's step works on: a command, a file. */
export function runningStep(): string | null {
	const last = chat.messages.at(-1);
	if (last === undefined || last.role !== "assistant" || last.complete) return null;
	const live = last.tools?.findLast((tool) => isToolLive(tool, false));
	return live === undefined ? null : toolTarget(live.name, live.arguments) || live.name;
}
