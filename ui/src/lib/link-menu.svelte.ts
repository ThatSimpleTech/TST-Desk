// The one link menu open in the window (TD-5409): a second right-click, in
// any message, moves it rather than opening another (review of TD-5409).

export const linkMenu = $state<{
	owner: symbol | null;
	url: string;
	x: number;
	y: number;
	/** The link it was opened on, which gets focus back when it closes. */
	anchor: HTMLElement | null;
}>({ owner: null, url: "", x: 0, y: 0, anchor: null });

export function openLinkMenu(owner: symbol, url: string, anchor: HTMLElement, event: MouseEvent): void {
	// A menu opened from the keyboard (Menu key, Shift+F10) has no pointer
	// position: it opens under the link.
	let { clientX: x, clientY: y } = event;
	if (x === 0 && y === 0) {
		const rect = anchor.getBoundingClientRect();
		x = rect.left;
		y = rect.bottom;
	}
	Object.assign(linkMenu, { owner, url, x, y, anchor });
}

export function closeLinkMenu(returnFocus = true): void {
	const anchor = linkMenu.anchor;
	Object.assign(linkMenu, { owner: null, url: "", anchor: null });
	// Never scrolls: a menu a scroll closed must not pull the page back (round 2 review).
	if (returnFocus && anchor?.isConnected) anchor.focus({ preventScroll: true });
}

/** Where a menu of this size goes so it stays on screen, 8px from every edge. */
export function placeMenu(
	x: number,
	y: number,
	size: { width: number; height: number },
	view: { width: number; height: number },
): { left: number; top: number } {
	const margin = 8;
	return {
		left: Math.max(margin, Math.min(x, view.width - size.width - margin)),
		top: Math.max(margin, Math.min(y, view.height - size.height - margin)),
	};
}
