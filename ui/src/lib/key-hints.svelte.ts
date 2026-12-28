// When a card names its keys (TD-5567).
//
// They act only from inside the card, and a new card never takes the focus:
// Modern and Retro name them on a card only while they work there. A press on a
// button does not count, or the button would grow under it; what is named stays
// so until the focus leaves the card, for the same reason. Classic always names
// them.

import { look } from "./looks/store.svelte.js";

type OnCard = FocusEvent & { currentTarget: HTMLElement };

/** One for each card, with both handlers on its outermost element. */
export class KeyHints {
	#work = $state(false);

	get named(): boolean {
		return look.current === "classic" || this.#work;
	}

	focusin = (event: OnCard): void => {
		if (event.target === event.currentTarget || (event.target as Element).matches(":focus-visible")) this.#work = true;
	};

	focusout = (event: OnCard): void => {
		if (!event.currentTarget.contains(event.relatedTarget as Node | null)) this.#work = false;
	};
}
