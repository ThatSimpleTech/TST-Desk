// Quick-entry overlay store (TD-4702).
//
// Separate from the main chat pane: connects, binds to the last workspace,
// sends one message, then hides. Does not mount AppShell or initChat.

import {
	attachToSession,
	connect,
	onDaemonEvent,
	sendToDaemon,
	ws,
} from "./connection-status.svelte.js";
import { toWire } from "./chat-delivery";
import { hub } from "./hub.svelte.js";
import { createMessageOutbox } from "./message-outbox";
import { hideQuickEntryOverlay, readLastWorkspace } from "./last-workspace";
import { pickQuickEntrySession } from "./quick-entry";
import type { DaemonEventUnion } from "./protocol";

export const quickEntry = $state({
	phase: "connecting" as "connecting" | "ready" | "error",
	workspacePath: null as string | null,
	sessionId: null as string | null,
	error: null as string | null,
	draft: "",
});

let targetPath: string | null = null;
let waitingOpen = false;
let started = false;

// TD-5504: the overlay hides the moment it has sent, so a message the engine
// never got would vanish with it. It is stored until confirmed, where the main
// window sees it: that window sends it again at its reconnect, and gives back
// a refused one in the chat it was meant for.
const outbox = createMessageOutbox();

/** Take the engine's word on a message this window sent. */
function noteDelivery(event: DaemonEventUnion): void {
	if (event.type === "user_message_accepted") outbox.done(event.message_id);
	else if (event.type === "error" && event.message_id != null) {
		outbox.refuse(event.message_id, event.code, event.message);
	}
}

function resetQuickEntry(): void {
	quickEntry.phase = "connecting";
	quickEntry.workspacePath = null;
	quickEntry.sessionId = null;
	quickEntry.error = null;
	quickEntry.draft = "";
	targetPath = null;
	waitingOpen = false;
}

function reduce(event: DaemonEventUnion): void {
	noteDelivery(event);
	if (quickEntry.phase === "error") return;

	if (event.type === "session_list") {
		const pick = pickQuickEntrySession(event.sessions, targetPath);
		if (pick.action === "none") {
			quickEntry.phase = "error";
			quickEntry.error = "Open a workspace in TST Desk first.";
			return;
		}
		if (pick.action === "attach") {
			quickEntry.sessionId = pick.sessionId;
			attachToSession(pick.sessionId);
			quickEntry.phase = "ready";
			return;
		}
		if (pick.action === "open" && targetPath !== null) {
			waitingOpen = true;
			sendToDaemon({ type: "open_workspace", path: targetPath });
		}
		return;
	}

	if (event.type === "session_state" && waitingOpen) {
		quickEntry.sessionId = event.session_id;
		attachToSession(event.session_id);
		waitingOpen = false;
		quickEntry.phase = "ready";
	}
}

/** Connect and bind to the last workspace. Idempotent; returns unsubscribe. */
export async function bootQuickEntry(): Promise<() => void> {
	if (started) return () => {};
	started = true;
	resetQuickEntry();

	await connect();
	targetPath = await readLastWorkspace();
	if (targetPath === null) {
		quickEntry.phase = "error";
		quickEntry.error = "Open a workspace in TST Desk first.";
		return () => {
			started = false;
		};
	}
	quickEntry.workspacePath = targetPath;

	const offEvents = onDaemonEvent(reduce);
	sendToDaemon({ type: "list_sessions" });

	return () => {
		started = false;
		offEvents();
	};
}

/** Send the draft to the bound session and hide the overlay. */
export function sendQuickEntry(): boolean {
	const text = quickEntry.draft.trim();
	if (quickEntry.sessionId === null || text === "" || quickEntry.phase !== "ready") {
		return false;
	}
	if (ws.state !== "connected") return false;
	const message = outbox.add(quickEntry.sessionId, text, "turn", []);
	const sent = sendToDaemon(toWire(message, []));
	// An older engine confirms nothing: sent is all there is to know, as before.
	if (!sent || !hub.messageIds) outbox.done(message.id);
	if (!sent) return false;
	quickEntry.draft = "";
	void hideQuickEntryOverlay();
	return true;
}

/** Hide without sending (Esc / close). */
export function dismissQuickEntry(): void {
	void hideQuickEntryOverlay();
}

/** Reset for tests. */
export function resetQuickEntryStore(): void {
	started = false;
	resetQuickEntry();
}
