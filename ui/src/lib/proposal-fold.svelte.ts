// Several cards that wait for the person: one stands open, the others are a
// line each (TD-5567, Modern and Retro).
//
// A request for a yes, a question, a plan and the three kinds of proposal each
// have a bar of their own, and several open cards left no room to read any of
// them: on a phone the answers of the first were out of sight under the second.
// So all the cards share one place. A folded card has no answers, only what it
// is and its title, on a button that opens it and folds the one that was open.
// What was typed or picked in it stays.
//
// What the work stops for goes first: a request for a yes, then a question,
// then a plan. Then what a turn left for its end (TD-5593), then the proposals;
// of one kind the one that waits longest. The
// requests are one card here, as each says which one it is, "1 of 3".
//
// A card that comes later and goes first takes the place, unless the person is
// in the open one: opened it, has typed or picked something in it, or has the
// keyboard there. Then the new one stands as a line.
//
// A card takes its place when it comes on the page and gives it up when it
// goes, so this needs no word from the stores.
//
// The card that opens stands where the last one stood, or where Send or the row of
// a chat was, so its answers lie under the finger that pressed there. The second
// press of a double press is for what was there first and never answers the card
// that came: see `onPress`.
//
// Classic shows every card whole, as ever. A double press counts once there too.

import { onDestroy, tick } from "svelte";
import { DOUBLE_PRESS_MS, focusComposer, moveFocus } from "./composer-focus";
import { look } from "./looks/store.svelte.js";

const ORDER = ["approval", "question", "plan", "held", "proposal"] as const;

interface Place {
	id: string;
	kind: (typeof ORDER)[number];
	/** The card on the page: the keyboard may be in it. */
	card: () => HTMLElement | undefined;
	/** Something in it is typed or picked. */
	touched: () => boolean;
}

/** All requests for a yes: they open and fold together. */
export const APPROVALS = "approvals";

/** The cards on the page, the longest waiting first. */
let waiting = $state.raw<readonly Place[]>([]);
/** The one the person opened, or was in when another came. */
let picked = $state<string | null>(null);

/** How far apart a finger and a mouse put a double press. A hand slips further
 *  than a system's own few px, and the next line down is further still. */
const SAME_SPOT_PX = { finger: 40, mouse: 24 };

/** The last press: when and where, whether it was in a card or on the line of
 *  one, and the open card it was in. */
let last = { at: -Infinity, x: 0, y: 0, onCard: false, card: null as Place | null };
/** Since then a card gave up its place, to another or to none. */
let changed = false;

/** The second press of a double press, when another card's answers lie there now,
 *  or when the first one, on a card, took that card away from under it, and Stop
 *  is there. The next request is another card too. No press on another spot is
 *  held back, none by key, and none outside the cards after a press outside them. */
function onPress(event: MouseEvent): void {
	if (event.detail === 0) return;
	answering = false;
	// When it was pressed: a busy page comes to it later.
	const at = event.timeStamp;
	const { clientX: x, clientY: y, target } = event;
	const place = cardOf(target);
	const card = place === null || isFolded(place.id) ? null : place;
	const spot = "pointerType" in event && event.pointerType === "touch" ? SAME_SPOT_PX.finger : SAME_SPOT_PX.mouse;
	const again =
		(last.onCard ? changed : card !== null) &&
		at - last.at < DOUBLE_PRESS_MS &&
		(card === null || card !== last.card) &&
		Math.hypot(x - last.x, y - last.y) < spot;
	if (again) {
		event.preventDefault();
		event.stopPropagation();
		// Who goes on tapping has still not read what is there. Of requests there
		// may be ten to answer: half a second after the last answer each press counts.
		if (card === null || card.id !== last.card?.id) last.at = at;
	} else {
		last = { at, x, y, onCard: place !== null, card };
		changed = false;
	}
}

// From the start: the press before the first card counts too.
if (typeof document !== "undefined") document.addEventListener("click", onPress, { capture: true });

/** The card on the page that *target* is in. */
function cardOf(target: EventTarget | null): Place | null {
	return waiting.find((each) => target instanceof Node && each.card()?.contains(target)) ?? null;
}

/** The card that the focus was in last, and whether the last thing done was a
 *  key that answers. */
let focused: Place | null = null;
let answering = false;

function onFocus(event: FocusEvent): void {
	focused = cardOf(event.target);
}

function onKey(event: KeyboardEvent): void {
	answering = event.key === "Enter" || event.key === "Escape" || (event.key === " " && event.target instanceof HTMLButtonElement);
}

/** A phone's keyboard takes the lower half of the window after the field has the
 *  focus: the field one types in comes back over the answers (W-JO1). */
function onResize(): void {
	const { activeElement: field } = document;
	if (field?.matches("input, textarea") && cardOf(field) !== null) field.scrollIntoView?.({ block: "nearest" });
}

/** *place* went from the page. When a key answered it, the focus, which went with
 *  it, goes to the card that is open now, or with none left to the message box: a
 *  keyboard would start at the top of the page again. That key itself, held down or
 *  pressed twice, does nothing there: see `moveFocus`. */
function giveBackFocus(place: Place): void {
	const mine = focused === place && answering;
	if (focused === place) focused = null;
	const free = document.activeElement === null || document.activeElement === document.body;
	if (!mine || !free) return;
	const id = openId();
	const next = waiting.find((other) => other.id === id);
	if (next === undefined) focusComposer();
	else moveFocus(next.card);
}

/** Do what may open another card, and note when it did. */
function change(what: () => void): void {
	const before = openId();
	what();
	if (before !== null && openId() !== before) changed = true;
}

function openId(): string | null {
	const [first] = ORDER.flatMap((kind) => waiting.filter((place) => place.kind === kind));
	return picked ?? first?.id ?? null;
}

function personIsIn(id: string): boolean {
	return waiting.some(
		(place) => place.id === id && (place.touched() || place.card()?.contains(document.activeElement) === true),
	);
}

/** True when this card is only a line for now. */
export function isFolded(id: string): boolean {
	return look.current !== "classic" && waiting.some((place) => place.id === id) && openId() !== id;
}

/** Give a card its place, for as long as the component that calls it lives.
 *  *instead* names the proposal that a fresh diff replaces: it opens where the
 *  old one stood open. */
export function takePlace(place: Place, instead: string | null = null): void {
	document.addEventListener("focusin", onFocus, { capture: true });
	document.addEventListener("keydown", onKey, { capture: true });
	window.addEventListener("resize", onResize);
	change(() => {
		const open = openId();
		waiting = [...waiting, place];
		if (instead !== null && open === instead) picked = place.id;
		else if (open !== null && openId() !== open && personIsIn(open)) picked = open;
	});
	onDestroy(() => {
		change(() => {
			waiting = waiting.filter((other) => other !== place);
			if (picked === place.id && !waiting.some((other) => other.id === place.id)) picked = null;
		});
		if (last.card === place) changed = true;
		giveBackFocus(place);
	});
}

/** Open a folded card. Its line, which had the focus, is gone then, so the
 *  focus goes to the card. */
export async function unfold(id: string, card: HTMLElement | undefined): Promise<void> {
	change(() => (picked = id));
	await tick();
	card?.focus();
}
