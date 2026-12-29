// The status of the chat this window shows (TD-5522): `workStatus` over the
// chat pane's state. Null while the title bar follows another chat than the
// pane, or the engine is not connected: what it last said may be over, and the
// connection's own pill is what is true then.

import { chat } from "./chat-store.svelte.js";
import { ws } from "./connection-status.svelte.js";
import { session } from "./session-status.svelte.js";
import { askedNow } from "./waiting-cards.svelte.js";
import { workStatus, type WorkStatus } from "./work-status";

export function chatStatus(): WorkStatus | null {
	if (chat.sessionId === null || chat.sessionId !== session.sessionId) return null;
	if (ws.state !== "connected") return null;
	return workStatus(chat, askedNow());
}
