/**
 * The hooks a look styles by (TD-5567).
 *
 * A look may not reach for a Svelte class name: those belong to one component
 * and change with it. It selects `data-part` instead, which is a list of words
 * like the `part` attribute and is matched with `~=`:
 *
 *   data-part="approval-deny button button-danger"
 *
 * The first word says where the element is: the screen, then the piece
 * (`header-title`, `rail-row`, `composer-send`). The words after it say what
 * kind of thing it is, and every screen shares them (`button`,
 * `button-primary`, `icon-button`, `switch`, `card`, `dialog`, `badge`), so one
 * rule can style every card and another only the approval's.
 *
 * `data-state` says how the element is right now, in the same way: `active`,
 * `open`, `on`, `off`, `working`, `waiting`, `failed`. What ARIA already says
 * (`aria-selected`, `aria-pressed`, `:disabled`) needs no second word, but
 * usually has one, so a look can write every state the same way.
 */

/**
 * The words that are true now, for `data-state`. `undefined` when none is, so
 * the attribute is absent rather than empty.
 */
export function states(words: Record<string, boolean | null | undefined>): string | undefined {
	const on = Object.keys(words).filter((word) => words[word] === true);
	return on.length === 0 ? undefined : on.join(" ");
}
