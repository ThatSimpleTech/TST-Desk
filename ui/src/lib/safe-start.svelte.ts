// A safe start (CHAT-01, audit): open without reopening the last chat.
//
// A message that broke the window came back on every launch, because the
// newest chat is bound again at start. A safe start leaves the pane on New
// chat until the person picks a chat. It is asked for from the command
// palette (Ctrl/⌘+K still works over a broken window), which reloads with
// a one-shot flag, or with `?safe` in the window's address.

const FLAG = "tst-desk.safe-start";

export const safeStart = $state({ active: false });

interface Storage {
	getItem(key: string): string | null;
	setItem(key: string, value: string): void;
	removeItem(key: string): void;
}

function storage(): Storage | null {
	try {
		return typeof localStorage === "undefined" ? null : localStorage;
	} catch {
		return null;
	}
}

/** Read and use up the request. Call once, before the first session list. */
export function beginSafeStart(search = typeof location === "undefined" ? "" : location.search): boolean {
	const store = storage();
	const asked = store?.getItem(FLAG) === "1";
	if (asked) store?.removeItem(FLAG);
	safeStart.active = asked || new URLSearchParams(search).has("safe");
	return safeStart.active;
}

/** Reload now, into a safe start. */
export function restartSafely(reload: () => void = () => location.reload()): void {
	storage()?.setItem(FLAG, "1");
	reload();
}

/** True when the pane must not bind a chat by itself: a safe start, nothing bound yet. */
export function holdsAutoBind(currentId: string | null): boolean {
	return safeStart.active && currentId === null;
}
