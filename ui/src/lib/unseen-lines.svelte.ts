// The end of a long text that a person is asked to approve (TD-5575).
//
// A long command or change stands in a box that scrolls, in a bar that scrolls,
// over answers that stay in view. This counts the lines that were not in view
// yet, so that the card can say how many there are. It says it and no more: the
// answers work as ever.

import type { Attachment } from "svelte/attachments";

/** One for each card. Its box carries `{@attach unseen.watch}`. */
export class UnseenLines {
	/** Lines after the last one that was in view; 0 from when the end was. */
	count = $state(0);
	/** Some were out of view with the answers in it: the words about them keep
	 *  their place, or the answers would move when the end is reached. */
	long = $state(false);
	#ended = false;

	watch: Attachment<HTMLElement> = (box) => {
		if (this.#ended) return;
		let seen = 0;
		let height = 0;
		const look = (): void => {
			const all = box.scrollHeight - parseFloat(getComputedStyle(box).paddingBottom || "0");
			// Another width breaks its lines elsewhere: from the start again.
			if (all !== height) seen = 0;
			height = all;
			const now = inView(box);
			seen = Math.max(seen, now.down);
			const count = linesIn(box, all - seen);
			this.count = count;
			if (count > 0) {
				if (now.answers || box.scrollHeight > box.clientHeight + 1) this.long = true;
			} else if (all > 0) {
				this.#ended = true;
				stop();
			}
		};
		const sizes = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(look);
		const stop = (): void => {
			sizes?.disconnect();
			document.removeEventListener("scroll", look, { capture: true });
		};
		const bar = box.closest("article")?.parentElement;
		for (const each of [box, bar]) if (each) sizes?.observe(each);
		// The box, its bar, or what they stand in: a scroll does not bubble.
		document.addEventListener("scroll", look, { capture: true, passive: true });
		look();
		return stop;
	};
}

/** How far down its text a box shows it, on the page as it stands, and whether
 *  the answers of its card are there too. */
function inView(box: HTMLElement): { down: number; answers: boolean } {
	const at = box.getBoundingClientRect();
	const top = at.top + box.clientTop;
	let end = window.innerHeight;
	for (let outer = box.parentElement; outer !== null; outer = outer.parentElement) {
		if (getComputedStyle(outer).overflowY !== "visible") end = Math.min(end, outer.getBoundingClientRect().bottom);
	}
	const feet = answersOf(box).map((part) => part.getBoundingClientRect());
	const answers = feet.some((foot) => foot.top < end && foot.bottom > 0);
	end = Math.min(end, top + box.clientHeight);
	// The answers stand over the end of what scrolls behind them.
	for (const foot of feet) if (foot.left < at.right && foot.right > at.left) end = Math.min(end, foot.top);
	return { down: end - top + box.scrollTop, answers };
}

/** What stands still under *box*: the whole foot of its card, or on a phone only
 *  the answers and the words over them, the rest of it scrolls. */
function answersOf(box: HTMLElement): Element[] {
	const foot = box.closest("article")?.querySelector("footer");
	if (!foot) return [];
	if (getComputedStyle(foot).display !== "contents") return [foot];
	const buttons = foot.querySelector<HTMLElement>('[data-part~="approval-buttons"]');
	// With large letters the answers take two rows; the words stand over both.
	foot.style.setProperty("--answers-height", `${buttons?.offsetHeight ?? 0}px`);
	return [...foot.querySelectorAll('[data-part~="approval-more"], [data-part~="approval-buttons"]')];
}

/** *height* in lines. Half a line that is missing is none: it can be read. */
function linesIn(box: HTMLElement, height: number): number {
	const line = parseFloat(getComputedStyle(box).lineHeight) || 16;
	return Math.max(0, Math.ceil(height / line - 0.5));
}
