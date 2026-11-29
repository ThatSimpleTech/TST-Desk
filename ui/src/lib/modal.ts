// One modal behaviour for every overlay (TD-5405, A11Y-02, the UI inspection
// of 2026-11-28). Settings, the first-run wizard, Doctor, Decisions, Restore
// files, Pair a phone and the command palette were role="dialog" in name
// only: Tab walked the page underneath, nothing behind was inert, and on
// close focus was left on the body.
//
// `use:modal` on the dialog's root:
// - makes everything outside it inert, and restores exactly what it changed;
// - moves focus in: to `initial` (a selector inside the dialog), else the
//   first element marked [data-autofocus] or [autofocus], else the first
//   focusable one, else the dialog's heading or the dialog itself;
// - keeps Tab and Shift+Tab cycling inside it;
// - on close gives focus back to the control that opened it, or to the
//   composer when that control is gone.
// Escape stays the shell's (shortcuts.ts): it closes the top modal.

export interface ModalOptions {
	/** A selector inside the dialog for the first focus. */
	initial?: string;
}

const FOCUSABLE = [
	"a[href]",
	"button:not([disabled])",
	"input:not([disabled]):not([type='hidden'])",
	"select:not([disabled])",
	"textarea:not([disabled])",
	"[tabindex]:not([tabindex='-1'])",
	"[contenteditable='true']",
].join(",");

export function focusables(root: HTMLElement): HTMLElement[] {
	return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(
		(el) => !el.closest("[inert]") && el.getAttribute("aria-hidden") !== "true",
	);
}

/** Open modals, innermost last: only the top one traps and restores. */
const stack: HTMLElement[] = [];

function inertOutside(node: HTMLElement): HTMLElement[] {
	const changed: HTMLElement[] = [];
	let at: HTMLElement | null = node;
	while (at !== null && at !== document.body && at.parentElement !== null) {
		for (const sibling of at.parentElement.children) {
			if (sibling === at || !(sibling instanceof HTMLElement)) continue;
			if (sibling.inert || sibling.tagName === "SCRIPT" || sibling.tagName === "STYLE") continue;
			sibling.inert = true;
			changed.push(sibling);
		}
		at = at.parentElement;
	}
	return changed;
}

function firstFocus(node: HTMLElement, initial: string | undefined): HTMLElement {
	const named = initial !== undefined ? node.querySelector<HTMLElement>(initial) : null;
	if (named !== null) return named;
	const marked = node.querySelector<HTMLElement>("[data-autofocus],[autofocus]");
	if (marked !== null) return marked;
	const first = focusables(node)[0];
	if (first !== undefined) return first;
	const heading = node.querySelector<HTMLElement>("h1,h2,h3,[role='heading']");
	const target = heading ?? node;
	if (!target.hasAttribute("tabindex")) target.tabIndex = -1;
	return target;
}

function fallbackFocus(): HTMLElement | null {
	return document.querySelector<HTMLElement>(".composer textarea");
}

export function modal(node: HTMLElement, options: ModalOptions = {}): { destroy(): void } {
	const active = document.activeElement;
	const opener = active instanceof HTMLElement && !node.contains(active) && active !== document.body ? active : null;
	const changed = inertOutside(node);
	stack.push(node);

	const onKeydown = (event: KeyboardEvent): void => {
		if (event.key !== "Tab" || stack.at(-1) !== node) return;
		const items = focusables(node);
		if (items.length === 0) {
			event.preventDefault();
			return;
		}
		const first = items[0];
		const last = items[items.length - 1];
		const here = document.activeElement;
		if (event.shiftKey && (here === first || !node.contains(here))) {
			event.preventDefault();
			last.focus();
		} else if (!event.shiftKey && (here === last || !node.contains(here))) {
			event.preventDefault();
			first.focus();
		}
	};
	node.addEventListener("keydown", onKeydown);
	document.addEventListener("keydown", onKeydown, true);

	// The dialog's children render with it; focus once they are in.
	queueMicrotask(() => {
		if (node.isConnected && !node.contains(document.activeElement)) firstFocus(node, options.initial).focus();
	});

	return {
		destroy() {
			node.removeEventListener("keydown", onKeydown);
			document.removeEventListener("keydown", onKeydown, true);
			for (const el of changed) el.inert = false;
			const index = stack.lastIndexOf(node);
			if (index >= 0) stack.splice(index, 1);
			if (stack.length > 0) return; // the modal underneath keeps focus
			const back = opener !== null && opener.isConnected && !opener.closest("[inert]") ? opener : fallbackFocus();
			back?.focus();
		},
	};
}

/** An inline confirm that is not modal (a rail row's Delete or Close
 *  worktree): focus *node* when it appears, and when it goes, give focus back
 *  to what had it before, if focus was left nowhere (TD-5405). */
export function autofocus(node: HTMLElement): { destroy(): void } {
	const active = document.activeElement;
	const before = active instanceof HTMLElement && active !== document.body ? active : null;
	queueMicrotask(() => {
		if (node.isConnected) node.focus();
	});
	return {
		destroy() {
			queueMicrotask(() => {
				const lost = document.activeElement === null || document.activeElement === document.body;
				if (lost && before !== null && before.isConnected) before.focus();
			});
		},
	};
}
