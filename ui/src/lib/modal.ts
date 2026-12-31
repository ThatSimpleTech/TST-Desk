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
//   focusable one, else the dialog's heading or the dialog itself; the dialog
//   itself also where the first one is not drawn;
// - keeps Tab and Shift+Tab cycling inside it, plus the one control that
//   stays usable above it, marked `data-modal-control` (TD-5538);
// - when a row of a list goes with the focus in it, gives it to the next row
//   (TD-5575), and Tab from a control that can no longer hold it goes on there;
// - on close gives focus back to the control that opened it, or to the
//   composer when that control is gone.
// Escape stays the shell's (shortcuts.ts): it closes the top modal.

export interface ModalOptions {
	/** A selector inside the dialog for the first focus. */
	initial?: string;
	/** How the dialog closes: Escape closes the top modal through this, so
	 *  the one on top closes whatever their order in the shell (round 2
	 *  review of TD-5405). */
	onclose?: () => void;
}

const FOCUSABLE = [
	"a[href]",
	"button:not([disabled])",
	"input:not([disabled]):not([type='hidden'])",
	"select:not([disabled])",
	"textarea:not([disabled])",
	"[tabindex]:not([tabindex='-1'])",
	"[contenteditable='true']",
	"summary",
].join(",");

/** Out of sight in a fold that is closed. Its own heading is not. */
function folded(el: HTMLElement): boolean {
	for (let fold = el.closest("details:not([open])"); fold; fold = fold.parentElement?.closest("details:not([open])") ?? null) {
		if (el.tagName !== "SUMMARY" || el.parentElement !== fold) return true;
	}
	return false;
}

/** What the page does not draw takes no focus either: the list of pages in
 *  Settings on a narrow window, where a select stands for it. An engine that
 *  cannot say is one that draws everything. */
function drawn(el: HTMLElement): boolean {
	return el.checkVisibility?.({ visibilityProperty: true }) ?? true;
}

export function focusables(root: HTMLElement): HTMLElement[] {
	return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(live).filter(drawn);
}

function live(el: HTMLElement): boolean {
	return !el.closest("[inert]") && el.getAttribute("aria-hidden") !== "true" && !el.matches(":disabled") && !folded(el);
}

/** Open modals, newest last. Only the top one traps Tab; inert is always
 *  worked out from it, so modals that overlap in time hand over cleanly
 *  (review of TD-5405). */
interface Open {
	node: HTMLElement;
	onclose?: () => void;
	opener: HTMLElement | null;
	/** The element raised above the modal under it, and its own z-index. */
	layer: HTMLElement;
	zIndex: string;
	/** What had the focus last. */
	last: HTMLElement | null;
}
const stack: Open[] = [];
/** What the stack made inert, so only that is undone. */
let inerted: HTMLElement[] = [];

/** A live region that must stay live over a modal (an approval waiting
 *  behind it, a toast): marked `data-modal-live` where it is mounted. */
function exempt(el: HTMLElement): boolean {
	return el.hasAttribute("data-modal-live");
}

function applyInert(): void {
	for (const el of inerted) el.inert = false;
	inerted = [];
	const top = stack.at(-1);
	if (top === undefined) return;
	let at: HTMLElement | null = top.node;
	while (at !== null && at !== document.body && at.parentElement !== null) {
		for (const sibling of at.parentElement.children) {
			if (sibling === at || !(sibling instanceof HTMLElement)) continue;
			if (sibling.inert || exempt(sibling) || sibling.tagName === "SCRIPT" || sibling.tagName === "STYLE") continue;
			sibling.inert = true;
			inerted.push(sibling);
		}
		at = at.parentElement;
	}
}

function firstFocus(node: HTMLElement, initial: string | undefined): HTMLElement {
	const named = initial !== undefined ? node.querySelector<HTMLElement>(initial) : null;
	if (named !== null) return named;
	const marked = node.querySelector<HTMLElement>("[data-autofocus],[autofocus]");
	if (marked !== null) return marked;
	const first = [...node.querySelectorAll<HTMLElement>(FOCUSABLE)].find(live);
	if (first !== undefined && drawn(first)) return first;
	if (focusables(node).length > 0) {
		// The control that comes first is not drawn, as in Settings on a phone.
		// The dialog itself takes the focus then: a reader says its name, Tab
		// goes to what is drawn, and no ring stands round a control that a tap
		// on something else has opened (TD-5567).
		node.tabIndex = -1;
		node.style.outline = "none";
		return node;
	}
	const heading = node.querySelector<HTMLElement>("h1,h2,h3,[role='heading']");
	const target = heading ?? node;
	if (!target.hasAttribute("tabindex")) target.tabIndex = -1;
	return target;
}

function fallbackFocus(): HTMLElement | null {
	const top = stack.at(-1);
	if (top !== undefined) return firstFocus(top.node, undefined);
	return document.querySelector<HTMLElement>(".composer textarea");
}

/** The positioned box a modal paints in: itself, or its overlay. */
function layerOf(node: HTMLElement): HTMLElement {
	const position = getComputedStyle(node).position;
	return position === "fixed" || position === "absolute" || node.parentElement === null ? node : node.parentElement;
}

/** The one of *items* that comes next to *from* on the page. */
function after(items: HTMLElement[], from: HTMLElement | null, back: boolean): HTMLElement | undefined {
	if (from === null || !from.isConnected) return undefined;
	const side = back ? Node.DOCUMENT_POSITION_PRECEDING : Node.DOCUMENT_POSITION_FOLLOWING;
	const there = items.filter((item) => item !== from && from.compareDocumentPosition(item) & side);
	return back ? there.at(-1) : there[0];
}

const ROW = "li, [data-part~='row']";

/** The row that held the focus is gone: the last control of the next row takes
 *  it, or of the one before, or else the heading over the list. */
function rowGone(entry: Open, changes: MutationRecord[]): void {
	const { last } = entry;
	if (last === null || last.isConnected || (document.activeElement ?? document.body) !== document.body) return;
	if (last.closest(ROW) === null) return;
	const change = changes.find((each) => each.target.isConnected && [...each.removedNodes].some((gone) => gone.contains(last)));
	if (change === undefined) return;
	const beside = (at: Node | null, step: "nextSibling" | "previousSibling"): HTMLElement | undefined => {
		for (; at !== null; at = at[step]) {
			const found = at instanceof HTMLElement && at.matches(ROW) ? focusables(at).at(-1) : undefined;
			if (found !== undefined) return found;
		}
		return undefined;
	};
	const heir = beside(change.nextSibling, "nextSibling") ?? beside(change.previousSibling, "previousSibling") ?? headingOver(change);
	heir?.focus();
}

/** The last heading before the place where something was taken out. */
function headingOver({ target, nextSibling }: MutationRecord): HTMLElement | undefined {
	const before = Node.DOCUMENT_POSITION_PRECEDING | (nextSibling === null ? Node.DOCUMENT_POSITION_CONTAINED_BY : 0);
	const heading = [...document.querySelectorAll<HTMLElement>("h1,h2,h3,[role='heading']")]
		.filter((each) => live(each) && drawn(each) && (nextSibling ?? target).compareDocumentPosition(each) & before)
		.at(-1);
	if (heading !== undefined && !heading.hasAttribute("tabindex")) heading.tabIndex = -1;
	return heading;
}

function onKeydown(event: KeyboardEvent): void {
	const top = stack.at(-1);
	if (event.key !== "Tab" || top === undefined) return;
	const node = top.node;
	// A control that stays usable over the dialog (read aloud's Stop) comes
	// after the dialog's own.
	const over = document.querySelectorAll<HTMLElement>("[data-modal-control]");
	const items = [...focusables(node), ...over];
	if (items.length === 0) {
		event.preventDefault();
		return;
	}
	const first = items[0];
	const last = items[items.length - 1];
	const here = document.activeElement;
	// The dialog itself comes before its first control and after its last.
	if (here === null || here === document.body) {
		const from = after(items, top.last, event.shiftKey);
		if (from !== undefined) {
			event.preventDefault();
			from.focus();
			return;
		}
	}
	const outside = here === node || (!node.contains(here) && !(here instanceof HTMLElement && items.includes(here)));
	if (event.shiftKey && (here === first || outside)) {
		event.preventDefault();
		last.focus();
	} else if (!event.shiftKey && (here === last || outside)) {
		event.preventDefault();
		first.focus();
	}
}

export function modal(node: HTMLElement, options: ModalOptions = {}): { destroy(): void } {
	const active = document.activeElement;
	const opener = active instanceof HTMLElement && !node.contains(active) && active !== document.body ? active : null;
	const layer = layerOf(node);
	const entry: Open = { node, opener, layer, zIndex: layer.style.zIndex, onclose: options.onclose, last: null };
	const held = (event: FocusEvent): void => void (entry.last = event.target as HTMLElement);
	node.addEventListener("focusin", held);
	const rows = new MutationObserver((changes) => rowGone(entry, changes));
	rows.observe(node, { childList: true, subtree: true });
	// A modal opened over another paints over it, wherever it sits in the DOM.
	if (stack.length > 0) {
		const below = Number.parseInt(getComputedStyle(stack.at(-1)!.layer).zIndex, 10);
		const own = Number.parseInt(getComputedStyle(layer).zIndex, 10);
		if (Number.isFinite(below) && (!Number.isFinite(own) || own <= below)) layer.style.zIndex = String(below + 1);
	}
	if (stack.length === 0) document.addEventListener("keydown", onKeydown, true);
	stack.push(entry);
	applyInert();

	// The dialog's children render with it; focus once they are in.
	queueMicrotask(() => {
		if (node.isConnected && !node.contains(document.activeElement)) firstFocus(node, options.initial).focus();
	});

	return {
		destroy() {
			node.removeEventListener("focusin", held);
			rows.disconnect();
			const index = stack.indexOf(entry);
			// Only the top modal's close moves focus: closing one underneath
			// leaves the person where they are in the one on top (round 2).
			const wasTop = index === stack.length - 1;
			if (index >= 0) stack.splice(index, 1);
			layer.style.zIndex = entry.zIndex;
			if (stack.length === 0) document.removeEventListener("keydown", onKeydown, true);
			applyInert();
			if (!wasTop) return;
			// Back to the opener when it is still there and live (in the modal
			// underneath, or the page); else into the modal underneath, else
			// the composer.
			const live = opener !== null && opener.isConnected && !opener.closest("[inert]");
			const top = stack.at(-1);
			const inTop = top === undefined || (opener !== null && top.node.contains(opener));
			(live && inTop ? opener : fallbackFocus())?.focus();
		},
	};
}

/** Close the modal on top, if it says how. False when none is open or it
 *  closes some other way, and the caller falls back. */
export function closeTopModal(): boolean {
	const top = stack.at(-1);
	if (top?.onclose === undefined) return false;
	top.onclose();
	return true;
}

/** Close every open modal, the top one first: what the "approval is waiting"
 *  strip does before it shows the card (TD-5535). */
export function closeAllModals(): void {
	for (const entry of [...stack].reverse()) entry.onclose?.();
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
