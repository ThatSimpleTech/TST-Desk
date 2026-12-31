// One row at the foot of a phone (TD-5567). Modern's foot line holds the
// folder, the size of the context, the cost and Stop computer use, and now and then more.
// Where it does not all fit, things give way in a fixed order, and no number is
// ever cut:
//
//   no-bar        the small bars go; a number near its limit has the colour. The
//                 sentence why computer use stopped is for a screen reader only
//   short-folder  the folder's name ends in dots
//   no-window     "/ 256k" goes, and "of $10.00" after the cost
//   no-done       "Done" goes: the end of the chat says it too
//   no-word       the word beside the sign of Stop computer use goes, the sign stays
//   short-words   "grok" goes before the name of its model; that name and "Stop
//                 reading" end in dots
//   two-rows      very large letters only: a second row, sooner than cut a number
//
// The steps stand in the line's `data-state`, all that apply; what each one
// takes away is said in looks/modern.css. Style rules alone cannot keep such an
// order, so the line is measured whenever a size or a word in it changes.
import { narrowMediaQuery } from "./layout-mode";

export const FOOT_STEPS = ["no-bar", "short-folder", "no-window", "no-done", "no-word", "short-words", "two-rows"] as const;

/** The folder's button is never narrower than this many of its letters' size
 *  before the next thing gives way: an arrow and some five letters. */
const FOLDER_EM = 6;

/** The bars are the first thing the line can do without, so they are there only
 *  where it stays loose: this much between the folder and the facts. */
const LOOSE_EM = 5;

/** What `data-state` says after so many steps. The last one gives "Done" back,
 *  and the words their length: with a second row there is room for them. */
export function footState(steps: number): string {
	const taken = FOOT_STEPS.slice(0, steps);
	return (steps === FOOT_STEPS.length ? taken.filter((step) => step !== "no-done" && step !== "short-words") : taken).join(" ");
}

/** The least number of steps after which everything fits; all of them if it never does. */
export function footSteps(fits: (steps: number) => boolean): number {
	let steps = 0;
	while (steps < FOOT_STEPS.length && !fits(steps)) steps += 1;
	return steps;
}

const wide = (element: Element): number => element.getBoundingClientRect().width;

/** True while one of the bars is on the screen. */
const barred = (facts: Element): boolean =>
	[...facts.querySelectorAll('[data-part~="context-button"] [data-part~="context-bar"], [data-part~="facts-cap-bar"]')].some((bar) => wide(bar) > 0);

/** Put the line in the state in which it fits. */
export function fitFoot(foot: HTMLElement): void {
	const folder = foot.querySelector<HTMLElement>('[data-part~="workspace-button"]');
	const facts = foot.querySelector<HTMLElement>('[data-part~="facts"]');
	if (folder === null || facts === null) return;
	const style = getComputedStyle(foot);
	const px = (value: string): number => Number.parseFloat(value) || 0;
	const room = foot.clientWidth - px(style.paddingLeft) - px(style.paddingRight) - px(style.columnGap);
	const em = px(getComputedStyle(folder).fontSize);
	let whole = 0;
	const steps = footSteps((taken) => {
		foot.dataset.state = footState(taken);
		if (taken === 0) whole = wide(folder);
		// Half a pixel is the browser's rounding, not a letter.
		if (taken === 0) return whole + wide(facts) + (barred(facts) ? LOOSE_EM * em : 0) <= room + 0.5;
		if (taken === 1) return whole + wide(facts) <= room + 0.5;
		if (taken <= FOOT_STEPS.indexOf("short-words")) return Math.min(whole, FOLDER_EM * em) + wide(facts) <= room + 0.5;
		return facts.scrollWidth <= facts.clientWidth + 1;
	});
	foot.dataset.state = footState(steps);
}

/** Keep the line in one row for as long as this is a phone. An attachment. */
export function footFit(foot: HTMLElement): (() => void) | undefined {
	if (typeof window.matchMedia !== "function" || typeof ResizeObserver === "undefined") return undefined;
	const phone = window.matchMedia(narrowMediaQuery());
	const fit = (): void => {
		if (phone.matches) fitFoot(foot);
		else delete foot.dataset.state;
	};
	// Words and facts that come and go are measured before they are drawn, those
	// too that are out of sight at this step and may fit again. So is the window
	// when the phone is turned. Any other size (the letters) is looked at in the
	// next frame: what fits changes sizes itself, and a browser reports that as
	// an error inside the observer.
	let frame = 0;
	const sizes = new ResizeObserver(() => {
		cancelAnimationFrame(frame);
		frame = requestAnimationFrame(fit);
	});
	for (const part of [foot, ...foot.querySelectorAll('[data-part~="workspace-button"], [data-part~="facts"]')]) sizes.observe(part);
	const words = new MutationObserver(fit);
	words.observe(foot, { subtree: true, childList: true, characterData: true });
	phone.addEventListener("change", fit);
	window.addEventListener("resize", fit);
	fit();
	return () => {
		cancelAnimationFrame(frame);
		sizes.disconnect();
		words.disconnect();
		phone.removeEventListener("change", fit);
		window.removeEventListener("resize", fit);
	};
}
