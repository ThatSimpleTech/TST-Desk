// The choice "Ask me / Work freely" of the chat on screen (TD-5586), and the
// line that is said once, when a person first lets a chat work freely.

import { whyNotFree, type Above } from "./chat-permissions";
import { isTauri } from "./open-file";
import { isGranted, permissionCopy } from "./phone-permissions";
import type { ChatPermissions } from "./protocol";
import { session, sendPermissions } from "./session-status.svelte.js";
import { settings } from "./settings.svelte.js";

const TOLD = "tst-desk.work-freely-told";

/** The chat the line stands under, or null when it is not said. */
export const firstFree = $state({ sessionId: null as string | null });

function told(): boolean {
	try {
		return localStorage.getItem(TOLD) === "1";
	} catch {
		// No storage: said again another time, which costs a line.
		return false;
	}
}

/** What stands above the choice in this window. Read inside a `$derived`. */
export function above(): Above {
	return {
		skipAll: settings.skipAllApprovals,
		managed: settings.managed,
		mayFree:
			isTauri() ||
			settings.thisDeviceFullTrust ||
			isGranted(settings.phonePermissions, "approval_switches", Date.now()),
	};
}

export function freeClosed(): string {
	return whyNotFree(above());
}

/** Why a job the agent proposed can't be let follow the switch for all chats here, or "". */
export function tickClosed(): string {
	return above().mayFree ? "" : (permissionCopy("approval_switches")?.offOnPhone ?? "");
}

/** Set the chat on screen. The control follows the engine's answer, not the click. */
export function choosePermissions(chosen: ChatPermissions): void {
	if (session.sessionId === null || !sendPermissions(chosen)) return;
	if (chosen !== "free") closeFirstFree();
	if (chosen !== "free" || told()) return;
	firstFree.sessionId = session.sessionId;
	try {
		localStorage.setItem(TOLD, "1");
	} catch {
		// Read above: nothing to keep it in.
	}
}

export function closeFirstFree(): void {
	firstFree.sessionId = null;
}
