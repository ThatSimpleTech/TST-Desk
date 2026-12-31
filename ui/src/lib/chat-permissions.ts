// Whether a chat or a scheduled job asks before it acts (TD-5586): the words,
// and what stands above the choice. No store and no DOM.

import { isManaged, managedNote } from "./managed";
import { permissionCopy } from "./phone-permissions";
import type { ChatPermissions, ManagedState } from "./protocol";

export const PERMISSION_CHOICES: readonly { id: ChatPermissions; label: string; sub: string }[] = [
	{ id: "ask", label: "Ask me", sub: "Asks before commands and other risky steps" },
	{ id: "at_end", label: "Ask me once, at the end", sub: "Does the rest first, then lists what it needs from you" },
	{ id: "free", label: "Work freely", sub: 'Runs without asking. "Never" rules and limits still hold' },
];

/** What the computer-wide switch makes of either choice. */
export const FREE_FOR_ALL = "Work freely (all chats)";

/** Said once, when a person first lets a chat work freely, and in the job form. */
export const FREE_LINE =
	"The agent runs commands without asking you. You can undo file changes in this project, " +
	"except in folders that tools make again, such as node_modules. What happens in other folders " +
	"or online can't be undone. Where undo doesn't work, TST Desk says so.";

/** A choice as this window shows it; one it does not know asks, as the engine reads it. */
export function permissionLabel(chosen: ChatPermissions): string {
	const known = PERMISSION_CHOICES.find((choice) => choice.id === chosen) ?? PERMISSION_CHOICES[0];
	return known.label;
}

/** Why "Ask me once, at the end" cannot be picked in a chat on this engine, or ""
 *  (TD-5593). The engine refuses it for the same reason. */
export function whyNotAtEnd(engine: "native" | "grok" | null): string {
	return engine === "grok" ? "Not with the Grok engine: it stops at each question" : "";
}

/** What this window knows of the things above the choice. */
export interface Above {
	/** The switch for all chats is on. */
	skipAll: boolean;
	managed: ManagedState | null | undefined;
	/** The computer itself, or a phone it lets turn approvals off. */
	mayFree: boolean;
}

/**
 * Why "Work freely" cannot be picked here, or "" when it can. The engine
 * refuses it for the same reasons; this only says so before the click.
 */
export function whyNotFree(above: Above): string {
	// Pinned on, the policy lets every chat work freely and closes nothing.
	if (!above.skipAll && isManaged(above.managed, "policy.skip_all")) return managedNote(above.managed);
	return above.mayFree ? "" : (permissionCopy("approval_switches")?.offOnPhone ?? "");
}
