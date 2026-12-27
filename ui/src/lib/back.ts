// Android's Back button (TD-5535).
//
// The phone app asks the page first: Back closes what is open, one layer per
// press, and only leaves the app from the bare chat. A dialog closes as its
// own Close does, a menu as Escape closes it. Back never answers a card and
// never stops a turn: that Escape starts at the menu or at the page itself,
// not in the card or the message box that has the focus.

import { closeTopModal } from "./modal";

const presses = new WeakSet<Event>();

/** True for the Escape that a Back press sends: the shell never cancels a
 *  turn on it. */
export function isBackPress(event: Event): boolean {
	return presses.has(event);
}

/** What is open under the dialogs and menus, in the order Back closes it. */
export interface BackStep {
	open: () => boolean;
	close: () => void;
}

/** Close the top layer. False when there was nothing to close. */
export function goBack(steps: readonly BackStep[], root: Document = document): boolean {
	if (closeTopModal()) return true;
	const dialogs = root.querySelectorAll<HTMLElement>('[aria-modal="true"]');
	const top = dialogs[dialogs.length - 1];
	const menu = root.activeElement?.closest('[role="menu"], [role="listbox"]');
	const press = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
	presses.add(press);
	(top ?? menu ?? root.body).dispatchEvent(press);
	if (press.defaultPrevented) return true;
	// A dialog that Escape does not close (the phone's own connect form) is
	// the bottom layer: nothing under it closes unseen.
	if (top !== undefined) return false;
	const step = steps.find((candidate) => candidate.open());
	step?.close();
	return step !== undefined;
}

/** The way back from a form or a preview that has taken its list's place
 *  (TD-5567): it is only on the screen where one of the two fits. */
export const pageStep: BackStep = {
	open: () => pageBack() !== null,
	close: () => pageBack()?.click(),
};

function pageBack(): HTMLElement | null {
	const button = document.querySelector<HTMLElement>('[data-part~="page-back"]');
	return button !== null && button.getClientRects().length > 0 ? button : null;
}

interface BackGlobals {
	__tstDeskOnBack?: () => boolean;
}

/** Let the phone app call it. Returns the remover. */
export function installBack(steps: readonly BackStep[], scope: object = globalThis): () => void {
	const target = scope as BackGlobals;
	const onBack = (): boolean => goBack(steps);
	target.__tstDeskOnBack = onBack;
	return () => {
		if (target.__tstDeskOnBack === onBack) delete target.__tstDeskOnBack;
	};
}
