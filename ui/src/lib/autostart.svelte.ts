// Start with the computer (TD-5603). The host keeps the entry in the system's
// own list, and whether the person was asked.

import { isTauri } from "./open-file";

export interface Autostart {
	/** False where this app can't be started with the computer. */
	available: boolean;
	asked: boolean;
	enabled: boolean;
}

export const autostart = $state({
	state: null as Autostart | null,
	/** Why the last change was refused. */
	refused: "",
});

async function call(command: string, args?: Record<string, unknown>): Promise<void> {
	const { invoke } = await import("@tauri-apps/api/core");
	const state = await invoke<Autostart | null>(command, args);
	if (state !== null) autostart.state = state;
}

export async function setAutostart(enabled: boolean): Promise<void> {
	autostart.refused = "";
	try {
		await call("set_autostart", { enabled });
	} catch (err) {
		autostart.refused = String(err);
	}
}

/** Asks as Quit does while agents work, and then nothing goes on. */
export async function stopEverything(): Promise<void> {
	const { invoke } = await import("@tauri-apps/api/core");
	await invoke("stop_everything");
}

/** Listen for the life of the window. */
export async function startAutostart(): Promise<() => void> {
	if (!isTauri()) return () => {};
	try {
		const { listen } = await import("@tauri-apps/api/event");
		const off = await listen<Autostart>("autostart-state", (event) => {
			autostart.state = event.payload;
		});
		await call("autostart_state");
		return off;
	} catch {
		// The phone's host has no such thing.
		return () => {};
	}
}
