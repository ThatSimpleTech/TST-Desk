// Settings → About → "Undo" (TD-5585): what undo takes on this computer's
// disk for all projects together, and a button that frees it. Freeing takes
// the way back of every chat with it, so the panel asks once more.

import { onConnectionState, sendToDaemon } from "./connection-status.svelte.js";
import type { DaemonEventUnion } from "./protocol";

export const COMPUTER_ONLY = "This can be seen and freed up only on the computer itself.";
const NOT_CONNECTED = "No connection to the daemon.";

export const undoSpace = $state<{
	/** Bytes for all projects together; null until the engine has said. */
	size: number | null;
	/** What the last "Free up" gave back. */
	freed: number | null;
	asking: boolean;
	busy: boolean;
	error: string | null;
}>({ size: null, freed: null, asking: false, busy: false, error: null });

/** True when *event* is a refusal that this panel now shows. */
export function reduceUndoSpace(event: DaemonEventUnion): boolean {
	if (event.type === "undo_size") {
		undoSpace.size = event.size_bytes;
		undoSpace.error = null;
		if (event.freed_bytes != null) {
			undoSpace.freed = event.freed_bytes;
			undoSpace.busy = false;
		}
		return false;
	}
	if (event.type !== "error" || event.machine) return false;
	if (event.in_reply_to !== "get_undo_size" && event.in_reply_to !== "free_up_undo") return false;
	undoSpace.busy = false;
	undoSpace.error = event.code === "loopback_only" ? COMPUTER_ONLY : event.message;
	return true;
}

/** The panel opened: ask, and again whenever the connection comes back. Returns the end of it. */
export function watchUndoSpace(): () => void {
	Object.assign(undoSpace, { size: null, freed: null, asking: false, busy: false, error: null });
	const ask = () => sendToDaemon({ type: "get_undo_size" });
	ask();
	return onConnectionState((state) => {
		if (state === "connected") ask();
		else if (undoSpace.busy) {
			// The answer is lost with the connection.
			undoSpace.busy = false;
			undoSpace.error = NOT_CONNECTED;
		}
	});
}

export function askToFree(on: boolean): void {
	undoSpace.asking = on;
}

export function freeUp(): void {
	undoSpace.asking = false;
	undoSpace.freed = null;
	undoSpace.error = null;
	undoSpace.busy = sendToDaemon({ type: "free_up_undo" });
	if (!undoSpace.busy) undoSpace.error = NOT_CONNECTED;
}
