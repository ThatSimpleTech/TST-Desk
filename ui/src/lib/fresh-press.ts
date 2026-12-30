// A press counts for what a button says, not for what it said before (TD-5611).
//
// The list of a card changes while the finger is on its way, a turn ends and Stop
// becomes Send: the same place does something else then, and nobody has read it. A
// press that began before the change, or within a double press's time after it, is
// held back. The next one counts.

import type { Attachment } from "svelte/attachments";
import { DOUBLE_PRESS_MS } from "./composer-focus";

export class FreshPress {
	#changedAt = -Infinity;
	#downAt: number | null = null;
	readonly #keys: boolean;

	/** *keys*: also Enter and Space on a button that keeps the focus while it
	 *  changes. One that is taken away has lost it. */
	constructor(keys = false) {
		this.#keys = keys;
	}

	/** The buttons do something else from now on, and no press on them made it so. */
	changed(): void {
		this.#changedAt = performance.now();
	}

	/** On what holds the buttons, or on each of them. */
	watch: Attachment<HTMLElement> = (box) => {
		const onDown = (event: PointerEvent): void => {
			this.#downAt = event.timeStamp;
		};
		const onClick = (event: MouseEvent): void => {
			if (event.detail === 0 && !this.#keys) return;
			// A key's click has no press before it.
			const began = event.detail > 0 ? (this.#downAt ?? event.timeStamp) : event.timeStamp;
			this.#downAt = null;
			if (began - this.#changedAt >= DOUBLE_PRESS_MS) return;
			event.preventDefault();
			event.stopPropagation();
		};
		box.addEventListener("pointerdown", onDown, { capture: true });
		box.addEventListener("click", onClick, { capture: true });
		return () => {
			box.removeEventListener("pointerdown", onDown, { capture: true });
			box.removeEventListener("click", onClick, { capture: true });
		};
	};
}
