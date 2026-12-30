// Notices stay off what waits for an answer (TD-5529).
//
// The toast stack sits in the window's bottom corner, over the cards that ask
// (TD-5611), the line that asks about a project's own files, and their buttons.
// An element marked `data-toasts-above` moves the stack above itself while it is
// on screen.

/** How far up the stack must start: from the window's bottom edge to the top
 *  of the highest marked element. 0 when nothing is marked. */
export function clearance(windowHeight: number, tops: readonly number[]): number {
	return tops.length === 0 ? 0 : Math.max(0, Math.round(windowHeight - Math.min(...tops)));
}

function marked(): HTMLElement[] {
	return [...document.querySelectorAll<HTMLElement>("[data-toasts-above]")].filter(
		(el) => el.getClientRects().length > 0,
	);
}

/** Tell *onchange* the clearance now, and again whenever a marked element or one
 *  beside it changes size, or a card comes or goes under the chat, which then
 *  has less room or more. Returns the stop. */
export function watchClearance(onchange: (px: number) => void): () => void {
	const measure = () =>
		onchange(clearance(window.innerHeight, marked().map((el) => el.getBoundingClientRect().top)));
	measure();
	if (typeof ResizeObserver === "undefined") return () => {};
	const observer = new ResizeObserver(measure);
	observer.observe(document.body);
	for (const beside of document.querySelector("main")?.children ?? []) observer.observe(beside);
	for (const el of marked()) for (const beside of el.parentElement?.children ?? []) observer.observe(beside);
	return () => observer.disconnect();
}
