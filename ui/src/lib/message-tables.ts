// Table cells that stay on one line (TD-5567).
//
// CSS cannot tell "28 March 2026" from a sentence, and on a phone a date cut
// in two is hard to read down a column. So the short cells of a finished
// message are marked, and Modern's rules in looks/message.css keep them whole.

/** The longest cell that is still a name, a date or a number: about half of
 *  a phone's width. */
export const SHORT_CELL = 28;

export function markShortCells(message: ParentNode): void {
	for (const cell of message.querySelectorAll<HTMLElement>("th, td")) {
		if ((cell.textContent ?? "").trim().length <= SHORT_CELL) cell.dataset.short = "";
	}
}
