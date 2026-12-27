// Arrow keys in a radio group drawn with buttons: the picture tiles and the
// Strength pills in Settings → Appearance.

const STEPS: Record<string, number> = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };

/** Where a key moves the choice in a radio group of `count`: the arrows
 *  step and wrap, Home and End jump. Null for any other key. */
export function moveTo(event: KeyboardEvent, index: number, count: number): number | null {
	let next: number | null = null;
	if (event.key in STEPS) next = (index + STEPS[event.key] + count) % count;
	else if (event.key === "Home") next = 0;
	else if (event.key === "End") next = count - 1;
	if (next !== null) event.preventDefault();
	return next;
}
