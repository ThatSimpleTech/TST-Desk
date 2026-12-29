// A tapped alert opens its chat (TD-5599).
//
// The phone has often slept: the window's connection comes back only now, and
// a chat that a scheduled job began meanwhile isn't in the list yet. So the
// tap waits for the computer's next list. If that doesn't have the chat
// either, it is gone, and the window says so.

import { onEvent, ws } from "./connection-status.svelte.js";
import { closeAllModals } from "./modal";
import { notify } from "./notifications.svelte.js";
import { closePalette } from "./palette-store.svelte.js";
import { onAlertTapped } from "./phone-alerts";
import { showHome } from "./projects.svelte.js";
import { refresh, selectRow, sessions } from "./sessions.svelte.js";

/** Returns the stop function. */
export function startAlertTaps(): () => void {
	let wanted: string | null = null;
	const open = (): boolean => {
		const row = sessions.rows.find((r) => r.sessionId === wanted);
		if (row === undefined) return false;
		wanted = null;
		closeAllModals();
		closePalette();
		selectRow(row.sessionId);
		showHome();
		return true;
	};
	const offTap = onAlertTapped((sessionId) => {
		wanted = sessionId;
		// Not connected: the list is asked for once the connection is back.
		if (!open() && ws.state === "connected") refresh();
	});
	const offList = onEvent((event) => {
		if (event.type !== "session_list" || wanted === null) return;
		// Read after the reducers ran: one of them may open the last chat first.
		queueMicrotask(() => {
			if (wanted === null || open()) return;
			wanted = null;
			notify("alert-chat", { severity: "toast", title: "That chat is gone", body: "It is no longer on the computer." });
		});
	});
	return () => {
		offTap();
		offList();
	};
}
