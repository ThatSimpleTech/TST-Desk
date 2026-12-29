// A question that opens in its row opens below what was pressed: at the lower
// edge its answers are out of sight, and the press seems to do nothing
// (TD-5567). Modern and Retro bring it into view; Classic leaves the page
// where it stands, as ever.

import { untrack } from "svelte";
import { focusables } from "../modal";
import { look } from "./store.svelte.js";

/** `{@attach intoView}` on what opens: seen once, when it comes. */
export function intoView(element: Element): void {
	if (untrack(() => look.current) !== "classic") element.scrollIntoView?.({ block: "nearest" });
}

/** `{@attach question}` on a question that opens in its row, mostly in the place
 *  of the button that asks it (TD-5575). The answer that changes nothing, marked
 *  `data-autofocus`, takes the focus: never the one that does it, or a held Enter
 *  would. When the question goes, the button that asked has it again. */
export function question(element: HTMLElement): () => void {
	intoView(element);
	const { activeElement: asker } = document;
	const { parentElement: row, nextElementSibling: after } = element;
	element.querySelector<HTMLElement>("[data-autofocus]")?.focus();
	return () =>
		queueMicrotask(() => {
			if (document.activeElement !== null && document.activeElement !== document.body) return;
			if (asker instanceof HTMLElement && asker !== document.body && asker.isConnected) return asker.focus();
			const back = after?.isConnected ? after.previousElementSibling : row?.lastElementChild;
			if (back instanceof HTMLElement) (back.matches("button") ? back : focusables(back).at(-1))?.focus();
		});
}
