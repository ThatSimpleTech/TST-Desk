// A press counts for what a button says, not for what it said before (TD-5611).
//
// The list of a card changes while the finger is on its way, a turn ends and Stop
// becomes Send: the same place does something else then, and nobody has read it.

import type { Attachment } from "svelte/attachments";
import { DOUBLE_PRESS_MS } from "./composer-focus";

/** Hear the presses in *box* before its buttons do. */
function ahead(box: HTMLElement, onDown: (event: PointerEvent) => void, onClick: (event: MouseEvent) => void): () => void {
	box.addEventListener("pointerdown", onDown, { capture: true });
	box.addEventListener("click", onClick, { capture: true });
	return () => {
		box.removeEventListener("pointerdown", onDown, { capture: true });
		box.removeEventListener("click", onClick, { capture: true });
	};
}

function holdBack(event: MouseEvent): void {
	event.preventDefault();
	event.stopPropagation();
}

/** What a button does, as far as the page says it, and where it is. */
interface Look {
	does: string;
	x: number;
	y: number;
}

interface Press {
	button: HTMLButtonElement;
	look: Look;
	/** It was the same button, in this place, a moment before. */
	known: boolean;
}

/** A button that moved less far is under the finger that was meant for it. */
const MOVED_PX = 8;

function lookOf(button: HTMLButtonElement): Look {
	const { left, top } = button.getBoundingClientRect();
	return { does: [button.value, button.getAttribute("aria-pressed"), button.textContent].join("\n"), x: left, y: top };
}

function alike(a: Look | undefined, b: Look): boolean {
	return a !== undefined && a.does === b.does && Math.abs(a.x - b.x) < MOVED_PX && Math.abs(a.y - b.y) < MOVED_PX;
}

const buttonAt = (target: EventTarget | null): HTMLButtonElement | null =>
	target instanceof Element ? target.closest("button") : null;

/** For a list or a dialog that changes by itself. A press that began before the
 *  change, or within a double press's time after it, does nothing on a button that
 *  is another one now, or in another place. One that was left as it was takes it. */
export class FreshPress {
	readonly #keys: boolean;
	readonly #boxes = new Set<HTMLElement>();
	/** The last changes, with the buttons as they were before. */
	#changes: { at: number; before: Map<HTMLButtonElement, Look> }[] = [];
	#down: Press | null = null;

	/** *keys*: also Enter and Space on a button that keeps the focus while it
	 *  changes. One that is taken away has lost it. */
	constructor(keys = false) {
		this.#keys = keys;
	}

	/** Something changes now, and no press on these buttons made it so. Said before
	 *  the page is drawn anew. */
	changed(): void {
		const at = performance.now();
		const before = new Map<HTMLButtonElement, Look>();
		for (const box of this.#boxes) {
			const buttons = box instanceof HTMLButtonElement ? [box] : box.querySelectorAll("button");
			for (const button of buttons) before.set(button, lookOf(button));
		}
		this.#changes = [...this.#changes.filter((change) => at - change.at < DOUBLE_PRESS_MS), { at, before }];
	}

	#press(button: HTMLButtonElement, at: number): Press {
		const look = lookOf(button);
		const other = this.#changes.some(
			(change) => at - change.at < DOUBLE_PRESS_MS && !alike(change.before.get(button), look),
		);
		return { button, look, known: !other };
	}

	/** On what holds the buttons, or on each of them. */
	watch: Attachment<HTMLElement> = (box) => {
		this.#boxes.add(box);
		const deaf = ahead(
			box,
			(event) => {
				const button = buttonAt(event.target);
				this.#down = button === null ? null : this.#press(button, event.timeStamp);
			},
			(event) => {
				const button = buttonAt(event.target);
				if (button === null || (event.detail === 0 && !this.#keys)) return;
				// A key's click has no press before it.
				const press = (event.detail > 0 && this.#down) || this.#press(button, event.timeStamp);
				this.#down = null;
				if (press.known && press.button === button && alike(press.look, lookOf(button))) return;
				holdBack(event);
			},
		);
		return () => {
			this.#boxes.delete(box);
			deaf();
		};
	};
}

/** For Send and Stop, which take each other's place. A press just after the change
 *  waits until a double press's time is over, and counts then if it still means the
 *  same. One that began before the change, or belongs to a double press that did,
 *  was for the other button and does nothing. */
export class LatePress {
	readonly #means: () => readonly unknown[];
	#changedAt = -Infinity;
	#downAt: number | null = null;
	/** The first and the last of the presses that follow each other as quickly as
	 *  a double press. */
	#first = -Infinity;
	#last = -Infinity;
	#waiting: ReturnType<typeof setTimeout> | undefined;

	/** *means*: what a press does now. */
	constructor(means: () => readonly unknown[]) {
		this.#means = means;
	}

	/** The turn began or ended, and the one button is the other from now on. */
	changed(): void {
		this.#changedAt = performance.now();
	}

	/** On each of the two. */
	watch: Attachment<HTMLButtonElement> = (button) =>
		ahead(
			button,
			(event) => {
				this.#downAt = event.timeStamp;
			},
			(event) => {
				if (event.detail === 0) return;
				const at = this.#downAt ?? event.timeStamp;
				this.#downAt = null;
				if (at - this.#last >= DOUBLE_PRESS_MS) this.#first = at;
				this.#last = at;
				const forThis = this.#first > this.#changedAt;
				if (forThis && at - this.#changedAt >= DOUBLE_PRESS_MS) return;
				holdBack(event);
				if (forThis) this.#wait(button);
			},
		);

	#wait(button: HTMLButtonElement): void {
		const meant = this.#means();
		clearTimeout(this.#waiting);
		this.#waiting = setTimeout(
			() => {
				const now = this.#means();
				if (!button.isConnected || now.some((each, i) => each !== meant[i])) return;
				this.#last = performance.now();
				button.click();
			},
			this.#changedAt + DOUBLE_PRESS_MS - performance.now(),
		);
	}
}
