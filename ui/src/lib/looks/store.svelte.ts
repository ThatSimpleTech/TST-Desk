// The look this window wears (TD-5567): the current one, picking another,
// and following a pick made in the app's other windows.
//
// It is read at import time, like the background, so nothing ever renders in
// a look that is not the stored one. `static/look.js` has stamped <html> long
// before this file runs; stamping again here covers a page that loaded
// without it.

import { useSheetsOf } from "./active-sheets";
import { LOOK_KEY, readLook, stampLook, writeLook, type LookId } from "./looks";

export const look: { current: LookId } = $state({ current: readLook() });
stampLook(look.current);

const followers = new Set<() => void>();

/** Run after every change of look; the background keeps one choice per look
 *  and re-reads it here. Returns the unsubscribe. */
export function onLookChange(run: () => void): () => void {
	followers.add(run);
	return () => followers.delete(run);
}

function wear(id: LookId): void {
	useSheetsOf(id);
	stampLook(id);
	if (look.current === id) return;
	look.current = id;
	for (const run of followers) run();
}

/** Re-read the stored look (another window changed it, or a test reset it). */
export function loadLook(): void {
	wear(readLook());
}

export function setLook(id: LookId): void {
	writeLook(id);
	wear(id);
}

/** The page's styles are there now: leave only this look's. And follow a look
 *  picked in another window of this app. */
export function startLook(win: Window | undefined = globalThis.window): () => void {
	if (win === undefined) return () => {};
	useSheetsOf(look.current, win.document);
	const onStorage = (event: StorageEvent): void => {
		if (event.key === null || event.key === LOOK_KEY) loadLook();
	};
	win.addEventListener("storage", onStorage);
	return () => win.removeEventListener("storage", onStorage);
}
