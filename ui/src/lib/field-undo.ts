// Undo and Redo in every text field on Linux (TD-5407, PKG-06, the UI
// inspection of 2026-11-28). Tauri's predefined Undo/Redo menu items are
// dropped on Linux (muda: "Linux: Unsupported"), and WebKitGTK binds no
// Ctrl+Z for web content, so a deleted draft could not be brought back.
//
// Each <input> and <textarea> keeps a short history, recorded before every
// edit the person makes (typing in a run is one step). Ctrl+Z undoes,
// Ctrl+Shift+Z and Ctrl+Y redo, and so do the Edit menu's own Undo and Redo,
// which the host sends as an "edit-command" event. Other platforms keep the
// engine's own undo; this is installed on Linux only.

type Field = HTMLInputElement | HTMLTextAreaElement;
type Snapshot = { value: string; start: number; end: number };

interface History {
	undo: Snapshot[];
	redo: Snapshot[];
	/** The value after the last edit we saw: a different one means the app set it. */
	after: string;
	/** When the last typed character landed, to fold a run of typing into one step. */
	typedAt: number;
	/** The kind of edit in the current run ("insertText", "deleteContentBackward", …), or "". */
	run: string;
}

/** A pause this long, or a space, starts a new undo step in a run of typing or deleting. */
const RUN_MS = 1000;
const LIMIT = 200;

const histories = new WeakMap<Field, History>();

function isField(el: EventTarget | null): el is Field {
	if (el instanceof HTMLTextAreaElement) return !el.readOnly;
	if (!(el instanceof HTMLInputElement) || el.readOnly) return false;
	return ["text", "search", "url", "email", "tel", "password", "number", ""].includes(el.type);
}

function snap(el: Field): Snapshot {
	return { value: el.value, start: el.selectionStart ?? el.value.length, end: el.selectionEnd ?? el.value.length };
}

function historyOf(el: Field): History {
	let h = histories.get(el);
	if (h === undefined || h.after !== el.value) {
		// New, or the app changed the value itself (a sent draft cleared): the
		// old steps no longer describe this text.
		h = { undo: [], redo: [], after: el.value, typedAt: 0, run: "" };
		histories.set(el, h);
	}
	return h;
}

/** Record the field as it is, before the edit *event* describes. */
export function beforeEdit(el: Field, inputType: string, data: string | null, now = Date.now()): void {
	const h = historyOf(el);
	// Typing a word, or deleting a run of characters, is one step, as in a
	// browser's own undo; a space or a pause ends it.
	const runnable =
		(inputType === "insertText" && data !== null && !/\s/.test(data)) ||
		inputType === "deleteContentBackward" ||
		inputType === "deleteContentForward";
	const continues = runnable && h.run === inputType && now - h.typedAt < RUN_MS;
	if (!continues) {
		h.undo.push(snap(el));
		if (h.undo.length > LIMIT) h.undo.shift();
	}
	h.redo = [];
	h.run = runnable ? inputType : "";
	h.typedAt = now;
}

/** Note the value an edit left, so a later change by the app is told apart. */
export function afterEdit(el: Field): void {
	const h = histories.get(el);
	if (h !== undefined) h.after = el.value;
}

function restore(el: Field, to: Snapshot, h: History, inputType: string): void {
	el.value = to.value;
	el.setSelectionRange(to.start, to.end);
	h.after = el.value;
	h.run = "";
	// Bound state (Svelte's bind:value, oninput handlers) follows the field.
	el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType }));
}

export function undo(el: Field): boolean {
	const h = historyOf(el);
	const to = h.undo.pop();
	if (to === undefined) return false;
	h.redo.push(snap(el));
	restore(el, to, h, "historyUndo");
	return true;
}

export function redo(el: Field): boolean {
	const h = historyOf(el);
	const to = h.redo.pop();
	if (to === undefined) return false;
	h.undo.push(snap(el));
	restore(el, to, h, "historyRedo");
	return true;
}

export type EditCommand = "undo" | "redo";

/** The command a key press asks for, or null. */
export function editCommandFor(event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey">): EditCommand | null {
	if (!(event.ctrlKey || event.metaKey) || event.altKey) return null;
	const key = event.key.toLowerCase();
	if (key === "z") return event.shiftKey ? "redo" : "undo";
	if (key === "y" && !event.shiftKey) return "redo";
	return null;
}

let lastRun = 0;

/** Run *command* on the focused field. The menu and the key may both report one press. */
export function runEditCommand(command: EditCommand, now = Date.now()): boolean {
	const el = document.activeElement;
	if (!isField(el) || !document.hasFocus()) return false;
	if (now - lastRun < 100) return true;
	lastRun = now;
	return command === "undo" ? undo(el) : redo(el);
}

function onBeforeInput(event: Event): void {
	const e = event as InputEvent;
	if (!isField(e.target)) return;
	if (e.inputType === "historyUndo" || e.inputType === "historyRedo") return;
	beforeEdit(e.target, e.inputType, e.data);
}

function onInput(event: Event): void {
	if (isField(event.target)) afterEdit(event.target);
}

function onKeydown(event: KeyboardEvent): void {
	const command = editCommandFor(event);
	if (command === null || !isField(event.target)) return;
	// Our history is the only one here: keep the engine out of it.
	event.preventDefault();
	runEditCommand(command);
}

export function onLinux(): boolean {
	return typeof navigator !== "undefined" && /Linux/.test(navigator.userAgent) && !/Android/.test(navigator.userAgent);
}

/** Install for this window's life. A no-op off Linux. */
export async function startFieldUndo(): Promise<() => void> {
	if (!onLinux()) return () => {};
	document.addEventListener("beforeinput", onBeforeInput, true);
	document.addEventListener("input", onInput, true);
	document.addEventListener("keydown", onKeydown, true);
	let unlisten = (): void => {};
	const { isTauri } = await import("./open-file");
	if (isTauri()) {
		const { listen } = await import("@tauri-apps/api/event");
		unlisten = await listen<EditCommand>("edit-command", (event) => {
			if (event.payload === "undo" || event.payload === "redo") runEditCommand(event.payload);
		});
	}
	return () => {
		document.removeEventListener("beforeinput", onBeforeInput, true);
		document.removeEventListener("input", onInput, true);
		document.removeEventListener("keydown", onKeydown, true);
		unlisten();
	};
}
