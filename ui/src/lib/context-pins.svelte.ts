// Context-column store (TD-2804).
//
// Pins come from the daemon. Search filters locally. + is a picker;
// the wall check is the daemon's.

import { onEvent, sendToDaemon } from "./connection-status.svelte.js";
import { projectInView } from "./projects.svelte.js";
import { claimInline } from "./inline-errors";
import type { ContextPinEntry, DaemonEventUnion } from "./protocol";

export const contextPins = $state({
	workspacePath: null as string | null,
	pins: [] as ContextPinEntry[],
	query: "",
	error: null as string | null,
	instructionTokens: 0,
	memoryTokens: 0,
	pinTokens: 0,
	capacityCap: 0,
	dropped: [] as string[],
});

let started = false;

export function startContextPins(): () => void {
	if (started) return () => {};
	started = true;
	const off = onEvent(reduce);
	return () => {
		started = false;
		off();
	};
}

export function resetContextPins(): void {
	started = false;
	contextPins.workspacePath = null;
	contextPins.pins = [];
	contextPins.query = "";
	contextPins.error = null;
	contextPins.instructionTokens = 0;
	contextPins.memoryTokens = 0;
	contextPins.pinTokens = 0;
	contextPins.capacityCap = 0;
	contextPins.dropped = [];
}

/** Others are refused with the same code. */
const PIN_VERBS: ReadonlySet<string> = new Set(["add_pin", "remove_pin"]);

function reduce(event: DaemonEventUnion): void {
	if (event.type === "context_pins") {
		if (contextPins.workspacePath !== event.workspace_path) return;
		contextPins.pins = event.pins;
		contextPins.instructionTokens = event.instruction_tokens ?? 0;
		contextPins.memoryTokens = event.memory_tokens ?? 0;
		contextPins.pinTokens = event.pin_tokens ?? 0;
		contextPins.capacityCap = event.capacity_cap ?? 0;
		contextPins.dropped = event.dropped ?? [];
		contextPins.error = null;
		return;
	}
	// TD-5015: an error tagged `machine` came from another computer.
	if (event.type === "error" && !event.machine && event.code === "outside_workspace") {
		contextPins.error = event.message;
		if (PIN_VERBS.has(event.in_reply_to ?? "") && projectInView(contextPins.workspacePath)) claimInline(event);
	}
}

export function loadContextPins(workspacePath: string): void {
	contextPins.workspacePath = workspacePath;
	contextPins.pins = [];
	contextPins.query = "";
	contextPins.error = null;
	sendToDaemon({ type: "list_pins", workspace_path: workspacePath });
}

export function addContextPin(path: string): boolean {
	const workspace = contextPins.workspacePath;
	if (workspace === null || path.trim() === "") return false;
	return sendToDaemon({ type: "add_pin", workspace_path: workspace, path });
}

export function removeContextPin(path: string): boolean {
	const workspace = contextPins.workspacePath;
	if (workspace === null) return false;
	return sendToDaemon({ type: "remove_pin", workspace_path: workspace, path });
}

export function setPinQuery(query: string): void {
	contextPins.query = query;
}
