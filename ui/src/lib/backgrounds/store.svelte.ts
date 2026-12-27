// The background preference for this window (TD-5202): which background,
// whether it moves, whether clicks ripple, whether it stays behind a chat and
// how strongly the veil quiets it, plus what the window adds to that: the OS
// reduced-motion answer, and whether a chat is on screen.
//
// It is read at import time, not on mount, so the first frame already
// paints the stored choice: someone who picked Off never sees the halo
// flash in while the app boots.
//
// Every look has its own choice (TD-5567): what is set here is kept for the
// look the window wears, and changing the look brings back that look's.

import { look, onLookChange } from "../looks/store.svelte.js";
import { type BackgroundId } from "./catalog";
import {
	BACKGROUND_KEY,
	BEHIND_CHATS_KEY,
	LAST_ON_KEY,
	MOTION_KEY,
	RIPPLES_KEY,
	STRENGTH_KEY,
	deviceStorage,
	flagValue,
	keyFor,
	readLastOn,
	readPrefs,
	writeItem,
	type BackgroundLive,
	type BackgroundStrength,
} from "./prefs";

const REDUCE_QUERY = "(prefers-reduced-motion: reduce)";

function reduceQuery(win: Window | undefined): MediaQueryList | null {
	try {
		return win !== undefined && typeof win.matchMedia === "function" ? win.matchMedia(REDUCE_QUERY) : null;
	} catch {
		return null;
	}
}

function hostWindow(): Window | undefined {
	return typeof window === "undefined" ? undefined : window;
}

export const background: BackgroundLive = $state({
	...readPrefs(deviceStorage(), look.current),
	reducedMotion: reduceQuery(hostWindow())?.matches ?? false,
	chatShown: false,
});

/** What the palette's toggle turns back on from Off. Kept here as well as
 *  stored, so the toggle works even where storage does not. */
let lastOn: BackgroundId = background.id !== "off" ? background.id : readLastOn(deviceStorage(), look.current);

/** Keep *value* for the look the window wears. */
function keep(key: string, value: string): void {
	writeItem(deviceStorage(), keyFor(key, look.current), value);
}

/** Re-read the stored choice (the look changed, another window changed it, or
 *  a test reset it). */
export function loadBackground(): void {
	const store = deviceStorage();
	const prefs = readPrefs(store, look.current);
	background.id = prefs.id;
	background.motion = prefs.motion;
	background.ripples = prefs.ripples;
	background.behindChats = prefs.behindChats;
	background.strength = prefs.strength;
	lastOn = prefs.id !== "off" ? prefs.id : readLastOn(store, look.current);
}
onLookChange(loadBackground);

export function setBackground(id: BackgroundId): void {
	background.id = id;
	keep(BACKGROUND_KEY, id);
	if (id !== "off") {
		lastOn = id;
		keep(LAST_ON_KEY, id);
	}
}

/** Off, or back on to the last background this device had (the palette's
 *  Toggle background). */
export function toggleBackground(): void {
	setBackground(background.id === "off" ? lastOn : "off");
}

export function setBackgroundMotion(on: boolean): void {
	background.motion = on;
	keep(MOTION_KEY, flagValue(on));
}

export function setBackgroundRipples(on: boolean): void {
	background.ripples = on;
	keep(RIPPLES_KEY, flagValue(on));
}

export function setBackgroundBehindChats(on: boolean): void {
	background.behindChats = on;
	keep(BEHIND_CHATS_KEY, flagValue(on));
}

/** The chat pane says whether it has messages on screen. */
export function setChatShown(shown: boolean): void {
	background.chatShown = shown;
}

/** Subtle or Vivid veil behind the panes; Off and Halo have none to change. */
export function setBackgroundStrength(strength: BackgroundStrength): void {
	background.strength = strength;
	keep(STRENGTH_KEY, strength);
}

let starts = 0;
let stop: (() => void) | null = null;

/** Follow the OS reduced-motion setting and choices made in other windows of
 *  this app. Counted, so the layout and a test can both start it; the
 *  listeners go when the last caller stops. */
export function startBackground(win: Window | undefined = hostWindow()): () => void {
	starts += 1;
	if (starts === 1 && win !== undefined) {
		const query = reduceQuery(win);
		const onReduce = (): void => {
			background.reducedMotion = query?.matches ?? false;
		};
		const onStorage = (event: StorageEvent): void => {
			// Every background key starts with this one: the choice, Motion,
			// Click ripples, Also behind chats, Strength and the last one on,
			// for every look.
			if (event.key === null || event.key.startsWith(BACKGROUND_KEY)) loadBackground();
		};
		onReduce();
		query?.addEventListener("change", onReduce);
		win.addEventListener("storage", onStorage);
		stop = () => {
			query?.removeEventListener("change", onReduce);
			win.removeEventListener("storage", onStorage);
		};
	}
	let stopped = false;
	return () => {
		if (stopped) return;
		stopped = true;
		starts -= 1;
		if (starts === 0) {
			stop?.();
			stop = null;
		}
	};
}
