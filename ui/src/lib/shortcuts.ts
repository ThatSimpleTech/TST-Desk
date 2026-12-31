// Global keyboard shortcuts (TD-1609).
//
// Pure and rune-free so the mapping is unit-testable in the node vitest
// environment; AppShell wires it to the stores via <svelte:window>. Escape
// peels layers from the top down — an open menu or modal eats it before it
// can cancel a turn — so one key never has two visible effects at once.

export interface ShortcutEvent {
	key: string;
	/** The key is held and this is an auto-repeat (TD-5417, INTERACT-01 b). */
	repeat?: boolean;
	/** A layer below the window (a popover, the slash list, a filter) already
	 *  handled the key with preventDefault (TD-5406). */
	defaultPrevented?: boolean;
	metaKey: boolean;
	ctrlKey: boolean;
	/** ⌘⇧D / Ctrl+Shift+D toggles Design mode (TD-3403). */
	shiftKey?: boolean;
	/** ⌘⌥↑ / ⌘⌥↓ step between sessions (navigation round, 2026-09). */
	altKey?: boolean;
	/** The physical key (`Digit1`). Option changes what a digit key types on
	 *  a Mac, so the model slots read this (TD-5236). */
	code?: string;
	/** AltGr is down (`getModifierState('AltGraph')`). On Windows it arrives
	 *  as Ctrl+Alt, and on many layouts it types the characters on the
	 *  digit row: never a shortcut (INTERACT-03). */
	altGraph?: boolean;
}

export interface ShortcutContext {
	/** The title-bar workspace recents menu is open. */
	workspaceMenuOpen: boolean;
	/** The command palette is open (TD-1707) — a modal layer of its own. */
	paletteOpen: boolean;
	/** A modal pane (wizard, doctor, decisions, settings, palette) is open. */
	modalOpen: boolean;
	/** A turn is running or parked awaiting approval (chat-store showCancel). */
	turnLive: boolean;
	/** A rail row's actions, or its confirm, move or rename, are open. */
	rowMenuOpen?: boolean;
	/** The title bar's More menu is open. */
	moreOpen?: boolean;
	/** Focus is in the composer: the one place Escape cancels a turn (TD-5406). */
	composerFocused?: boolean;
	/** A reply is being read aloud. */
	readingAloud?: boolean;
}

export type ShortcutAction =
	| "close-menu"
	| "close-palette"
	| "close-modal"
	| "close-row-menu"
	| "close-more"
	| "cancel-turn"
	| "stop-reading"
	| "open-settings"
	| "open-palette"
	| "toggle-design"
	| "stop-computer-use"
	| "new-session"
	| "prev-session"
	| "next-session"
	| "pick-session"
	| "pick-model"
	| "safe-restart";

/** The 1-based rail slot a ⌘1…⌘9 / Ctrl+1…9 press names, or null. Shift
 *  and Option are excluded so ⌘⇧1-style system combos and the characters
 *  Option types on a Mac keyboard stay out of it. */
export function sessionSlot(event: ShortcutEvent): number | null {
	if (!(event.metaKey || event.ctrlKey)) return null;
	if (event.shiftKey === true || event.altKey === true) return null;
	if (!/^[1-9]$/.test(event.key)) return null;
	return Number(event.key);
}

/** The 1-based model slot a ⌘⌥1…⌘⌥9 / Ctrl+Alt+1…9 press names, or null
 *  (TD-5236). Option is what sets it apart from ⌘1…9, the session slots.
 *  Read from `code`, with `key` for an event that has none: on a Mac,
 *  Option+1 types "¡". Shift stays out of it. */
export function modelSlot(event: ShortcutEvent): number | null {
	if (!(event.metaKey || event.ctrlKey) || event.altKey !== true) return null;
	if (event.shiftKey === true || event.altGraph === true) return null;
	// Ctrl+Alt off a Mac is AltGr on many layouts (INTERACT-03): AltGr+7 is
	// `{` on a German one. A press that types something other than the digit
	// itself is that character, not a shortcut. On a Mac ⌘ is held, and
	// Option alone changes what the digit types (TD-5236).
	if (!event.metaKey && !/^[1-9]$/.test(event.key)) return null;
	const digit = /^Digit([1-9])$/.exec(event.code ?? "")?.[1] ?? event.key;
	return /^[1-9]$/.test(digit) ? Number(digit) : null;
}

/** Map a keydown to one app-level action, or null when nothing applies. */
export function resolveShortcut(
	event: ShortcutEvent,
	context: ShortcutContext,
): ShortcutAction | null {
	if (event.key === "Escape" && !event.metaKey && !event.ctrlKey) {
		// A held Escape is one press: its repeats peeled every layer, then the
		// turn, in under half a second (INTERACT-01 b).
		if (event.repeat === true) return null;
		if (event.defaultPrevented === true) return null;
		if (context.workspaceMenuOpen) return "close-menu";
		// The palette dismisses itself (TD-1707) — it is a modal layer, so it
		// eats the key rather than letting it reach the turn behind it.
		if (context.paletteOpen) return "close-palette";
		// A pane (wizard / doctor / decisions / settings) closes next, so
		// Escape never reaches a running turn behind it (TD-1013).
		if (context.modalOpen) return "close-modal";
		if (context.rowMenuOpen === true) return "close-row-menu";
		if (context.moreOpen === true) return "close-more";
		// The voice first, wherever the cursor is: from the message box Escape stopped
		// the running turn, and the voice read on (TD-5605). The next one stops the turn.
		if (context.readingAloud === true) return "stop-reading";
		// Escape cancels a turn only from the composer (TD-5406, A11Y-03).
		// Pressed anywhere else it is a dismissal key: assistive technology
		// users press it to close a tooltip or a popover, and it used to
		// throw away a running, paid turn. The Stop button cancels from
		// anywhere.
		return context.turnLive && context.composerFocused === true ? "cancel-turn" : null;
	}
	// ⌘, on macOS, Ctrl+, elsewhere — opens settings (TD-1703). It used to
	// reopen the wizard; the wizard is first-run only now, so the key that
	// every app spends on preferences points at preferences.
	if (event.key === "," && (event.metaKey || event.ctrlKey)) return "open-settings";
	// ⌘K / Ctrl+K — the command palette (TD-1707). Works from anywhere,
	// including on top of an open modal; opening it twice just clears it.
	if (event.key.toLowerCase() === "k" && (event.metaKey || event.ctrlKey))
		return "open-palette";
	// ⌘N / Ctrl+N — a new chat (TD-5527). One per press, and not behind an
	// open dialog. In a browser tab the browser keeps this key for itself.
	if (
		event.key.toLowerCase() === "n" &&
		(event.metaKey || event.ctrlKey) &&
		event.shiftKey !== true &&
		event.altKey !== true
	) {
		return event.repeat === true || context.modalOpen ? null : "new-session";
	}
	// ⌘⇧D / Ctrl+Shift+D — Design mode on the Screen pane (TD-3403).
	if (
		event.key.toLowerCase() === "d" &&
		(event.metaKey || event.ctrlKey) &&
		event.shiftKey === true
	) {
		return "toggle-design";
	}
	// ⌘⌥⇧R / Ctrl+Alt+Shift+R — restart without reopening the last chat
	// (CHAT-01). Handled at the window, so it works when a message has
	// hidden the page and nothing can take focus.
	// Read from `code` first: on a Mac, Option changes the character R types.
	if (
		(event.code === "KeyR" || (event.code === undefined && event.key.toLowerCase() === "r")) &&
		(event.metaKey || event.ctrlKey) &&
		event.altKey === true &&
		event.shiftKey === true
	) {
		return "safe-restart";
	}
	// ⌘. / Ctrl+. — engage the computer-use kill-switch (TD-3404). A
	// panic key must work over a modal; resume is palette / title bar.
	if (event.key === "." && (event.metaKey || event.ctrlKey))
		return "stop-computer-use";
	// ⌘⌥↓ / ⌘⌥↑ — the next or previous session in rail order. Option is
	// in the chord so a bare arrow, and ⌘↑ / ⌘↓ (start and end of a text
	// field), keep their text meaning in the composer.
	if ((event.metaKey || event.ctrlKey) && event.altKey === true) {
		if (event.key === "ArrowDown") return "next-session";
		if (event.key === "ArrowUp") return "prev-session";
	}
	// ⌘⌥1…⌘⌥9 — the model in that quick-switch slot (TD-5236). Not over a
	// modal: the chat it would switch is behind it.
	if (modelSlot(event) !== null) return context.modalOpen ? null : "pick-model";
	// ⌘1…⌘9 — straight to a rail slot, counted from the top. The shell
	// reads the digit back with `sessionSlot`.
	if (sessionSlot(event) !== null) return "pick-session";
	return null;
}

/** Swallow a held Escape's auto-repeats before any layer sees them (TD-5417,
 *  INTERACT-01 b): each layer handles its own Escape, so a held key closed
 *  them one after another. Installed on window, capture phase, the first
 *  stop for every key event. Returns the remover. */
export function swallowEscapeRepeats(target: Window = window): () => void {
	const onKeydown = (event: KeyboardEvent): void => {
		if (event.key !== "Escape" || !event.repeat) return;
		event.preventDefault();
		event.stopImmediatePropagation();
	};
	target.addEventListener("keydown", onKeydown, true);
	return () => target.removeEventListener("keydown", onKeydown, true);
}
