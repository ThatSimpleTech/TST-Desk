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
	/** The field's `data-undo-scope` when recorded: one field can serve several
	 *  drafts (the composer, one per chat), and a step never crosses them. */
	scope: string;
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

/** Types whose selection can be set; a number field throws on it (review of TD-5407). */
const SELECTABLE = new Set(["text", "search", "url", "tel", "password", ""]);

function select(el: Field, start: number, end: number): void {
	if (el instanceof HTMLInputElement && !SELECTABLE.has(el.type)) return;
	el.setSelectionRange(start, end);
}

function snap(el: Field): Snapshot {
	return { value: el.value, start: el.selectionStart ?? el.value.length, end: el.selectionEnd ?? el.value.length };
}

function historyOf(el: Field): History {
	let h = histories.get(el);
	const scope = el.dataset.undoScope ?? "";
	if (h === undefined || h.after !== el.value || h.scope !== scope) {
		// New, the app changed the value itself (a sent draft cleared), or the
		// field now holds another chat's draft: the old steps no longer
		// describe this text (review of TD-5407).
		h = { undo: [], redo: [], after: el.value, typedAt: 0, run: "", scope };
		histories.set(el, h);
	}
	return h;
}

/** Record the field as it is, before the edit *event* describes. */
export function beforeEdit(el: Field, inputType: string, data: string | null, now = Date.now()): void {
	const h = historyOf(el);
	// WebKit commits or cancels a composition with these: they belong to the
	// composition's own step, never one of their own (round 3 review).
	if ((inputType === "insertFromComposition" || inputType === "deleteCompositionText") && h.run === "insertCompositionText") {
		h.redo = [];
		return;
	}
	// Typing a word, or deleting a run of characters, is one step, as in a
	// browser's own undo; a space or a pause ends it.
	const runnable =
		(inputType === "insertText" && data !== null && !/\s/.test(data)) ||
		inputType === "deleteContentBackward" ||
		inputType === "deleteContentForward" ||
		// An IME's updates to one composition are one step.
		inputType === "insertCompositionText";
	const continues =
		runnable &&
		h.run === inputType &&
		(inputType === "insertCompositionText" || now - h.typedAt < RUN_MS);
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
	select(el, to.start, to.end);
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

let last: { source: "menu" | "key"; at: number } | null = null;

/** Run *command* on the focused field. GTK's accelerator normally takes the
 *  key before the page sees it; should both the menu and the key report one
 *  press, the second, from the other source, is dropped. A held key repeats
 *  from one source and every repeat counts (review of TD-5407). */
export function runEditCommand(command: EditCommand, source: "menu" | "key" = "key", now = Date.now()): boolean {
	const el = document.activeElement;
	if (!isField(el) || !document.hasFocus()) return false;
	const echo = last !== null && last.source !== source && now - last.at < 100;
	// A dropped echo is not a press: the next one is measured from the press
	// it echoed (round 2 review of TD-5407).
	if (echo) {
		last = null;
		return true;
	}
	last = { source, at: now };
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

/** A finished composition ends its step; the next one is a step of its own. */
function onCompositionEnd(event: Event): void {
	if (!isField(event.target)) return;
	const h = histories.get(event.target);
	if (h !== undefined) h.run = "";
}

function onKeydown(event: KeyboardEvent): void {
	const command = editCommandFor(event);
	if (command === null || !isField(event.target)) return;
	// Our history is the only one here: keep the engine out of it.
	event.preventDefault();
	runEditCommand(command, "key");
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
	document.addEventListener("compositionend", onCompositionEnd, true);
	let unlisten = (): void => {};
	const { isTauri } = await import("./open-file");
	if (isTauri()) {
		const { listen } = await import("@tauri-apps/api/event");
		unlisten = await listen<EditCommand>("edit-command", (event) => {
			if (event.payload === "undo" || event.payload === "redo") runEditCommand(event.payload, "menu");
		});
	}
	return () => {
		document.removeEventListener("beforeinput", onBeforeInput, true);
		document.removeEventListener("input", onInput, true);
		document.removeEventListener("keydown", onKeydown, true);
		document.removeEventListener("compositionend", onCompositionEnd, true);
		unlisten();
	};
}
