// A question that opens in its row opens below what was pressed: at the lower
// edge its answers are out of sight, and the press seems to do nothing
// (TD-5567). Modern and Retro bring it into view; Classic leaves the page
// where it stands, as ever.

import { untrack } from "svelte";
import { look } from "./store.svelte.js";

/** `{@attach intoView}` on what opens: seen once, when it comes. */
export function intoView(element: Element): void {
	if (untrack(() => look.current) !== "classic") element.scrollIntoView?.({ block: "nearest" });
}
