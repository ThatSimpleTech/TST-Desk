// Opening the composer's model picker from elsewhere (TD-5530): a failed
// turn's "Pick another model". A leaf module, so the picker and whoever asks
// for it do not import each other.

export const modelPicker = $state({
	open: false,
	/** Raised by each ask, so the picker takes the cursor with it. */
	asked: 0,
});

/** What waits for the picker to close: whether a model was picked. */
let onClosed: ((picked: boolean) => void) | null = null;

/** Open the picker. `closed` is told, once, when it closes. */
export function openModelPicker(closed: ((picked: boolean) => void) | null = null): void {
	onClosed = closed;
	modelPicker.open = true;
	modelPicker.asked += 1;
}

export function closeModelPicker(picked = false): void {
	modelPicker.open = false;
	const tell = onClosed;
	onClosed = null;
	tell?.(picked);
}
