// The conversation scrolls from the keyboard (TD-5410, A11Y-04, the UI
// inspection of 2026-11-28). The transcript was a plain div, so with focus
// in the composer or on the page no key moved it, and the middle of a reply
// taller than the window could not be reached without a mouse.
//
// The list registers its scroller here. The scroller itself takes focus and
// handles the arrow, page and Home/End keys; the composer forwards Page Up
// and Page Down, and Ctrl+Home or Ctrl+End when the caret is already at that
// end of the draft, as chat apps do.

export type ScrollAction = "line-up" | "line-down" | "page-up" | "page-down" | "top" | "bottom";

import { BOTTOM_THRESHOLD_PX } from "./autoscroll.svelte";

/** One arrow press, in pixels: about three lines of body text. It has to
 *  clear the auto-scroll's bottom threshold, or one press up from the end
 *  of a streaming reply stays "at the bottom" and the next token pulls the
 *  view back (review of TD-5410). */
const LINE = Math.max(56, BOTTOM_THRESHOLD_PX + 8);

let scroller: HTMLElement | null = null;
let leaving: ((top: number) => void) | null = null;

/** *onLeave* hears where a key is about to take the transcript. */
export function registerTranscript(
	el: HTMLElement | null,
	onLeave: ((top: number) => void) | null = null,
): () => void {
	scroller = el;
	leaving = onLeave;
	return () => {
		if (scroller !== el) return;
		scroller = null;
		leaving = null;
	};
}

/** Where *action* moves a scroller of this shape, clamped to its range. */
export function scrollTarget(
	action: ScrollAction,
	el: Pick<HTMLElement, "scrollTop" | "scrollHeight" | "clientHeight">,
): number {
	const max = Math.max(0, el.scrollHeight - el.clientHeight);
	// A page keeps a little of the last view on screen, so the eye has an anchor.
	const page = Math.max(LINE, Math.round(el.clientHeight * 0.9));
	const next = {
		"line-up": el.scrollTop - LINE,
		"line-down": el.scrollTop + LINE,
		"page-up": el.scrollTop - page,
		"page-down": el.scrollTop + page,
		top: 0,
		bottom: max,
	}[action];
	return Math.min(max, Math.max(0, next));
}

export function scrollBy(action: ScrollAction, el: HTMLElement | null = scroller): boolean {
	if (el === null) return false;
	const top = scrollTarget(action, el);
	if (el === scroller) leaving?.(top);
	el.scrollTop = top;
	// Auto-scroll and the virtualizer follow the scroll event, as for a wheel.
	el.dispatchEvent(new Event("scroll"));
	return true;
}

type KeyLike = Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey">;

/** The scroll a key pressed on the focused transcript asks for, or null. */
export function transcriptKey(event: KeyLike): ScrollAction | null {
	if (event.altKey || event.ctrlKey || event.metaKey) {
		if (event.key === "Home") return "top";
		if (event.key === "End") return "bottom";
		return null;
	}
	switch (event.key) {
		case "ArrowUp":
			return "line-up";
		case "ArrowDown":
			return "line-down";
		case "PageUp":
			return "page-up";
		case "PageDown":
			return "page-down";
		case " ":
			return event.shiftKey ? "page-up" : "page-down";
		case "Home":
			return "top";
		case "End":
			return "bottom";
		default:
			return null;
	}
}

/** The scroll a key pressed in the composer forwards to the transcript, or null. */
export function composerKey(
	event: KeyLike,
	field: Pick<HTMLTextAreaElement, "selectionStart" | "selectionEnd" | "value">,
): ScrollAction | null {
	if (event.altKey || event.shiftKey) return null;
	const mod = event.ctrlKey || event.metaKey;
	if (!mod && event.key === "PageUp") return "page-up";
	if (!mod && event.key === "PageDown") return "page-down";
	const collapsed = field.selectionStart === field.selectionEnd;
	if (mod && collapsed && event.key === "Home" && field.selectionStart === 0) return "top";
	if (mod && collapsed && event.key === "End" && field.selectionEnd === field.value.length) {
		return "bottom";
	}
	return null;
}
