// Only the sheets of the look that is on take part (TD-5567).
//
// A rule of a look that is off never matches, but the browser still tries it
// on every element: with Modern's and Retro's two thousand, Settings took ten
// times as long to open in Classic as it had without them. So app.css lays
// each look's sheets in an `@media` of their own that always holds, and here
// the ones of the other looks are told not to. A window that has not got this
// far draws the same, only slower: a look's rules also ask for the look.

import type { LookId } from "./looks";

const OFF = "not all";
const NAMED = /^:root\[data-look="([a-z]+)"\]/;

/** The look the rules in *group* are for, as the first of them says. A block
 *  that starts with anything else is not a look's. */
function lookIn(group: CSSGroupingRule): string | null {
	for (const rule of group.cssRules) {
		if ("selectorText" in rule) return NAMED.exec(String(rule.selectorText))?.[1] ?? null;
	}
	return null;
}

export function useSheetsOf(id: LookId, doc: Document | undefined = globalThis.document): void {
	for (const sheet of doc?.styleSheets ?? []) {
		for (const rule of sheet.cssRules) {
			if (!("media" in rule)) continue;
			const group = rule as CSSMediaRule;
			const look = lookIn(group);
			// Classic has no sheets: such a block is a rule of a component, and
			// what it waits for (a phone, a contrast theme) is its own (TD-5575).
			if (look === null || look === "classic") continue;
			const wanted = look === id ? "all" : OFF;
			if (group.media.mediaText !== wanted) group.media.mediaText = wanted;
		}
	}
}
