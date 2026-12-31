// The three looks of the window (TD-5567): what a person can pick, in the
// order Settings → Appearance shows them, and how the choice is read, stored
// and stamped.
//
// A look and a theme are two choices. The theme (light, dark, or the
// system's) works inside every look. Classic is the plain tokens.css; Modern
// and Retro are modern.css and retro.css, which lay their own values and
// rules over it under `:root[data-look="…"]`.
//
// The choice is per device, like the theme: a phone and a computer attached
// to one daemon each keep their own. `static/look.js` stamps it before the
// first paint, from the same key by the same rules; looks.test.ts runs that
// file against this one.

import { deviceStorage, writeItem, type ReadStore, type WriteStore } from "../backgrounds/prefs";

export const LOOK_IDS = ["modern", "classic", "retro"] as const;

export type LookId = (typeof LOOK_IDS)[number];

/** What a window shows that has no choice stored, new or updated. */
export const DEFAULT_LOOK: LookId = "modern";

export const LOOK_KEY = "tst-desk:look";

export interface LookInfo {
	id: LookId;
	label: string;
	/** One line under the tiles, and beside the name in the palette. */
	blurb: string;
}

export const LOOKS: readonly LookInfo[] = [
	{ id: "modern", label: "Modern", blurb: "Clean and quiet: the chat comes first, everything else steps back." },
	{ id: "classic", label: "Classic", blurb: "The warm paper window TST Desk has always had." },
	{ id: "retro", label: "Retro", blurb: "A late-nineties desktop by day, an amber terminal by night." },
];

export function isLookId(value: unknown): value is LookId {
	return typeof value === "string" && (LOOK_IDS as readonly string[]).includes(value);
}

export function lookInfo(id: LookId): LookInfo {
	return LOOKS.find((look) => look.id === id) ?? LOOKS[0];
}

/** The stored look. Nothing stored, a value that is no look, and storage that
 *  throws all read as the default. */
export function readLook(store: ReadStore | null = deviceStorage()): LookId {
	try {
		const stored = store?.getItem(LOOK_KEY) ?? null;
		return isLookId(stored) ? stored : DEFAULT_LOOK;
	} catch {
		return DEFAULT_LOOK;
	}
}

/** False when it could not be kept; the look still applies to this window. */
export function writeLook(id: LookId, store: WriteStore | null = deviceStorage()): boolean {
	return writeItem(store, LOOK_KEY, id);
}

/** Put the look on <html>, where modern.css and retro.css look for it. */
export function stampLook(id: LookId, doc: Document | undefined = globalThis.document): void {
	doc?.documentElement.setAttribute("data-look", id);
}
